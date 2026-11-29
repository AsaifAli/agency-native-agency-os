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
