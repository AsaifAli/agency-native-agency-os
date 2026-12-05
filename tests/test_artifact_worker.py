from types import SimpleNamespace

import pytest

from app.artifact_worker import (
    ArtifactWorkerCapabilityError,
    load_artifact_operation_context,
)


class _Result:
    def __init__(self, row):
        self.row = row

    def mappings(self):
        return self

    def one_or_none(self):
        return self.row


class _FakeDB:
    def __init__(self, row=None, dialect="postgresql"):
        self.row = row
        self.executed = []

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def execute(self, statement, params):
        self.executed.append((str(statement), params))
        return _Result(self.row)


def _message(**overrides):
    values = {
        "id": "event-1",
        "org_id": "org-1",
        "workspace_id": "workspace-1",
        "event_type": "artifact.scan.requested",
        "schema_version": 1,
        "aggregate_type": "artifact",
        "aggregate_id": "artifact-1",
        "idempotency_key": "artifact-op-key",
        "payload": {
            "artifact_id": "artifact-1",
            "artifact_version": 2,
            "operation": "scan",
        },
        "attempts": 3,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _row(**overrides):
    values = {
        "org_id": "org-1",
        "workspace_id": "workspace-1",
        "artifact_id": "artifact-1",
        "operation": "scan",
        "artifact_version": 2,
        "storage_provider": "private-test",
        "object_key": "org-1/workspace-1/artifact-1",
        "object_version": "version-7",
        "sha256": "a" * 64,
        "byte_size": 128,
        "media_type": "text/plain",
        "classification": "synthetic",
        "legal_hold": False,
        "artifact_status": "scanning",
    }
    values.update(overrides)
    return values


def test_load_artifact_operation_context_uses_only_database_capability_rpc():
    db = _FakeDB(_row())
    result = load_artifact_operation_context(db, _message())

    assert result.artifact_id == "artifact-1"
    assert result.operation == "scan"
    assert result.object_version == "version-7"
    assert result.sha256 == "a" * 64
    assert len(db.executed) == 1
    sql, params = db.executed[0]
    assert "agency_os_private.read_artifact_operation_context" in sql
    assert params == {"event_id": "event-1", "attempt": 3}


@pytest.mark.parametrize("overrides", [
    {"event_type": "artifact.upload.requested"},
    {"schema_version": 2},
    {"aggregate_type": "workspace"},
    {"workspace_id": None},
    {"payload": {"artifact_id": "other", "artifact_version": 2, "operation": "scan"}},
    {"payload": {"artifact_id": "artifact-1", "artifact_version": 2, "operation": "delete"}},
])
def test_load_artifact_operation_context_rejects_malformed_messages_before_rpc(overrides):
    db = _FakeDB(_row())
    with pytest.raises(ArtifactWorkerCapabilityError):
        load_artifact_operation_context(db, _message(**overrides))
    assert db.executed == []


def test_load_artifact_operation_context_rejects_cross_scope_rpc_result():
    db = _FakeDB(_row(workspace_id="another-workspace"))
    with pytest.raises(ArtifactWorkerCapabilityError, match="scope"):
        load_artifact_operation_context(db, _message())
    assert len(db.executed) == 1


def test_load_artifact_operation_context_rejects_noncanonical_object_key():
    db = _FakeDB(_row(object_key="another-org/another-workspace/another-artifact"))
    with pytest.raises(ArtifactWorkerCapabilityError, match="non-canonical"):
        load_artifact_operation_context(db, _message())


def test_load_artifact_operation_context_rejects_missing_database_result():
    db = _FakeDB(None)
    with pytest.raises(ArtifactWorkerCapabilityError, match="did not return"):
        load_artifact_operation_context(db, _message())


def test_load_artifact_operation_context_requires_postgresql():
    db = _FakeDB(_row())
    db.get_bind = lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    with pytest.raises(RuntimeError, match="PostgreSQL"):
        load_artifact_operation_context(db, _message())
    assert db.executed == []


class _ScalarResult:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value


class _CompletionDB:
    def __init__(self, value=True):
        self.value = value
        self.executed = []
        self.commits = 0

    def execute(self, statement, params):
        self.executed.append((str(statement), params))
        return _ScalarResult(self.value)

    def commit(self):
        self.commits += 1

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_postgres_artifact_repository_uses_exact_event_attempt_for_scan_completion():
    from app.artifact_worker import PostgresArtifactLifecycleRepository

    db = _CompletionDB()
    context = SimpleNamespace(
        outbox_event_id="event-1", attempts=4,
        object_version="version-7", sha256="a" * 64, byte_size=128,
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
    )
    repository = PostgresArtifactLifecycleRepository(lambda: db)
    evidence = {
        "status": "clean", "scanner": "scanner", "version": "1.0",
        "object_version": "version-7", "sha256": "a" * 64, "byte_size": 128,
        "content_inspection_status": "inspected",
        "extracted_text": "sanitized synthetic report",
        "extracted_text_sha256": __import__("hashlib").sha256(b"sanitized synthetic report").hexdigest(),
        "redaction_counts": {"EMAIL": 1},
        "content_parser": "utf8-text", "content_parser_version": "1",
    }

    repository.mark_scan_result(context, evidence)

    sql, params = db.executed[0]
    assert "agency_os_private.complete_artifact_scan_with_inspection" in sql
    assert params == {
        "event_id": "event-1", "attempt": 4, "scan_status": "clean",
        "scanner_name": "scanner", "scanner_version": "1.0",
        "object_version": "version-7", "sha256": "a" * 64, "byte_size": 128,
        "content_status": "inspected",
        "extracted_text": "sanitized synthetic report",
        "extracted_sha256": __import__("hashlib").sha256(b"sanitized synthetic report").hexdigest(),
        "redaction_counts": '{"EMAIL":1}',
        "parser_name": "utf8-text", "parser_version": "1",
        "org_id": "org-1", "workspace_id": "workspace-1", "artifact_id": "artifact-1",
    }
    assert db.commits == 1


def test_postgres_artifact_repository_rejects_stale_scan_completion():
    from app.artifact_worker import (
        ArtifactWorkerCapabilityError, PostgresArtifactLifecycleRepository,
    )

    db = _CompletionDB(value=False)
    context = SimpleNamespace(
        outbox_event_id="event-1", attempts=4,
        object_version="version-7", sha256="a" * 64, byte_size=128,
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
    )
    repository = PostgresArtifactLifecycleRepository(lambda: db)
    evidence = {
        "status": "clean", "scanner": "scanner", "version": "1.0",
        "object_version": "version-7", "sha256": "a" * 64, "byte_size": 128,
        "content_inspection_status": "inspected",
        "extracted_text": "sanitized synthetic report",
        "extracted_text_sha256": __import__("hashlib").sha256(b"sanitized synthetic report").hexdigest(),
        "redaction_counts": {"EMAIL": 1},
        "content_parser": "utf8-text", "content_parser_version": "1",
    }

    with pytest.raises(ArtifactWorkerCapabilityError, match="lease"):
        repository.mark_scan_result(context, evidence)

    assert db.commits == 0


def test_postgres_artifact_repository_uses_exact_event_attempt_for_delete_completion():
    from app.artifact_worker import PostgresArtifactLifecycleRepository

    db = _CompletionDB()
    context = SimpleNamespace(
        outbox_event_id="event-1", attempts=5,
        object_version="version-7", sha256="b" * 64, byte_size=256,
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
    )
    repository = PostgresArtifactLifecycleRepository(lambda: db)

    repository.mark_deleted(context, "version-7")

    sql, params = db.executed[0]
    assert "agency_os_private.complete_artifact_delete_with_content_cleanup" in sql
    assert params == {
        "event_id": "event-1", "attempt": 5, "object_version": "version-7",
        "sha256": "b" * 64, "byte_size": 256,
        "org_id": "org-1", "workspace_id": "workspace-1", "artifact_id": "artifact-1",
    }
    assert db.commits == 1


def test_artifact_outbox_handler_uses_scoped_context_and_exact_completion_repository(monkeypatch):
    import app.artifact_worker as worker_module

    message = _message()
    context = object()
    db = _CompletionDB()
    processed = []
    storage = object()
    scanner = object()

    monkeypatch.setattr(
        worker_module, "load_artifact_operation_context",
        lambda supplied_db, supplied_message: context
        if supplied_db is db and supplied_message is message else None,
    )
    monkeypatch.setattr(
        worker_module, "process_artifact_operation",
        lambda supplied_context, **kwargs: processed.append(
            (supplied_context, kwargs["storage"], kwargs["scanner"],
             isinstance(kwargs["repository"], worker_module.PostgresArtifactLifecycleRepository))
        ),
    )

    handler = worker_module.create_artifact_operation_handler(
        session_factory=lambda: db, storage=storage, scanner=scanner,
    )
    handler(message)

    assert db.commits == 1
    assert processed == [(context, storage, scanner, True)]


def test_postgres_artifact_repository_rejects_unsanitized_or_mismatched_extracted_text():
    from app.artifact_worker import ArtifactWorkerCapabilityError, PostgresArtifactLifecycleRepository

    context = SimpleNamespace(
        outbox_event_id="event-1", attempts=4,
        object_version="version-7", sha256="a" * 64, byte_size=128,
        org_id="org-1", workspace_id="workspace-1", artifact_id="artifact-1",
    )
    base = {
        "status": "clean", "scanner": "scanner", "version": "1.0",
        "object_version": "version-7", "sha256": "a" * 64, "byte_size": 128,
        "content_inspection_status": "inspected",
        "extracted_text": "alice@example.test",
        "extracted_text_sha256": __import__("hashlib").sha256(b"alice@example.test").hexdigest(),
        "redaction_counts": {"EMAIL": 1},
        "content_parser": "utf8-text", "content_parser_version": "1",
    }
    repository = PostgresArtifactLifecycleRepository(lambda: _CompletionDB())
    with pytest.raises(ArtifactWorkerCapabilityError, match="leased context"):
        repository.mark_scan_result(context, base)

    sanitized = dict(base)
    sanitized["extracted_text"] = "[REDACTED_EMAIL]"
    sanitized["extracted_text_sha256"] = "0" * 64
    with pytest.raises(ArtifactWorkerCapabilityError, match="leased context"):
        repository.mark_scan_result(context, sanitized)
