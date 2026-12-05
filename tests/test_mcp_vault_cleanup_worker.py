from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.mcp_vault_cleanup import cleanup_pending_mcp_vault_credentials


class _Rows:
    def __init__(self, row):
        self.row = row

    def mappings(self):
        return self

    def first(self):
        return self.row


class _Scalar:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value


class _Database:
    def __init__(self, claim_rows, *, completion=True, failure=True, dialect="postgresql"):
        self.claim_rows = list(claim_rows)
        self.completion = completion
        self.failure = failure
        self.dialect = dialect
        self.calls = []
        self.commits = 0
        self.rollbacks = 0

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name=self.dialect))

    def execute(self, statement, params=None):
        sql = str(statement)
        params = params or {}
        self.calls.append((sql, params))
        if "claim_mcp_vault_cleanup" in sql:
            row = self.claim_rows.pop(0) if self.claim_rows else None
            return _Rows(row)
        if "complete_mcp_vault_cleanup" in sql:
            return _Scalar(self.completion)
        if "fail_mcp_vault_cleanup" in sql:
            return _Scalar(self.failure)
        raise AssertionError(f"unexpected cleanup SQL: {sql}")

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def _claim():
    return {
        "credential_id": "00000000-0000-0000-0000-000000000001",
        "vault_id": "vlt_exact",
        "provider_credential_id": "vcrd_exact",
    }


def _factory(db):
    @contextmanager
    def factory():
        yield db
    return factory


def test_cleanup_archives_exact_persisted_provider_id_and_commits_os_receipt():
    db = _Database([_claim(), None])
    archived = []
    runtime = SimpleNamespace(
        archive_vault_credential=lambda vault_id, credential_id: archived.append(
            (vault_id, credential_id)
        )
    )

    completed = cleanup_pending_mcp_vault_credentials(
        _factory(db), runtime=runtime, worker_id="worker-1", limit=2,
    )

    assert completed == 1
    assert archived == [("vlt_exact", "vcrd_exact")]
    complete = next(params for sql, params in db.calls if "complete_mcp_vault_cleanup" in sql)
    assert complete == {
        "credential_id": _claim()["credential_id"],
        "provider_id": "vcrd_exact",
        "worker_id": "worker-1",
    }
    assert db.commits == 3
    assert db.rollbacks == 0


def test_cleanup_provider_failure_records_fixed_retry_code_and_does_not_claim_success():
    db = _Database([_claim(), None])
    runtime = SimpleNamespace(
        archive_vault_credential=lambda *_args: (_ for _ in ()).throw(
            RuntimeError("provider response contained sensitive text")
        )
    )

    completed = cleanup_pending_mcp_vault_credentials(
        _factory(db), runtime=runtime, worker_id="worker-2", limit=2,
    )

    assert completed == 0
    failure = next(params for sql, params in db.calls if "fail_mcp_vault_cleanup" in sql)
    assert failure == {
        "credential_id": _claim()["credential_id"],
        "provider_id": "vcrd_exact",
        "worker_id": "worker-2",
    }
    assert "provider response contained sensitive text" not in repr(db.calls)
    assert not any("complete_mcp_vault_cleanup" in sql for sql, _ in db.calls)


def test_cleanup_fails_closed_when_database_rejects_completion_receipt():
    db = _Database([_claim()], completion=False)
    runtime = SimpleNamespace(archive_vault_credential=lambda *_args: None)

    with pytest.raises(RuntimeError, match="OS cleanup state could not be committed"):
        cleanup_pending_mcp_vault_credentials(
            _factory(db), runtime=runtime, worker_id="worker-3", limit=1,
        )

    assert db.rollbacks == 1
    assert db.commits == 1


def test_cleanup_fails_closed_when_database_rejects_retry_transition():
    db = _Database([_claim()], failure=False)
    runtime = SimpleNamespace(
        archive_vault_credential=lambda *_args: (_ for _ in ()).throw(RuntimeError("failure"))
    )

    with pytest.raises(RuntimeError, match="retry transition"):
        cleanup_pending_mcp_vault_credentials(
            _factory(db), runtime=runtime, worker_id="worker-4", limit=1,
        )

    assert db.rollbacks == 1
    assert not any("complete_mcp_vault_cleanup" in sql for sql, _ in db.calls)


def test_cleanup_is_noop_without_postgres_capability():
    db = _Database([_claim()], dialect="sqlite")
    runtime = SimpleNamespace(
        archive_vault_credential=lambda *_args: (_ for _ in ()).throw(
            AssertionError("provider must not be called without PostgreSQL capability")
        )
    )

    assert cleanup_pending_mcp_vault_credentials(
        _factory(db), runtime=runtime, worker_id="worker-5", limit=1,
    ) == 0
    assert db.calls == []


@pytest.mark.parametrize("worker_id,limit", [("", 1), ("x" * 161, 1), ("worker", 0), ("worker", 11), ("worker", True)])
def test_cleanup_rejects_invalid_worker_identity_or_unbounded_batch(worker_id, limit):
    with pytest.raises(ValueError):
        cleanup_pending_mcp_vault_credentials(
            _factory(_Database([])),
            runtime=SimpleNamespace(),
            worker_id=worker_id,
            limit=limit,
        )
