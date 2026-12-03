from types import SimpleNamespace

import pytest

from app.red_team_evidence_reconciliation_worker import (
    reconcile_one_red_team_evidence_workspace,
)


class _Session:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def commit(self):
        return None


def test_reconciliation_worker_is_a_noop_when_no_workspace_lease_is_available(monkeypatch):
    import app.red_team_evidence_reconciliation_worker as worker

    monkeypatch.setattr(worker, "claim_worker_maintenance_scope", lambda *a, **k: None)

    result = reconcile_one_red_team_evidence_workspace(
        session_factory=_Session,
        worker_id="evidence-reconciler",
        storage=SimpleNamespace(),
    )

    assert result == {
        "claimed": False, "workspace_id": None,
        "checked": 0, "verified": 0, "missing": 0, "unverified": 0,
    }


@pytest.mark.parametrize("limit", [0, -1, 101, True, 1.5])
def test_reconciliation_worker_rejects_unbounded_or_invalid_batches(limit):
    with pytest.raises(ValueError):
        reconcile_one_red_team_evidence_workspace(
            session_factory=_Session,
            worker_id="evidence-reconciler",
            storage=SimpleNamespace(),
            limit=limit,
        )



class _Scalar:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows


class _ReconciliationDB(_Session):
    def __init__(self, rows, *, renew=True, record=True):
        self.rows = rows
        self.renew = renew
        self.record = record
        self.calls = []
        self.commit_count = 0

    def commit(self):
        self.commit_count += 1

    def execute(self, statement, parameters=None):
        sql = str(statement)
        params = parameters or {}
        self.calls.append((sql, params))
        if "list_red_team_evidence_reconciliation" in sql:
            return _Rows(self.rows)
        if "renew_worker_maintenance_scope" in sql:
            return _Scalar(self.renew)
        if "record_red_team_evidence_reconciliation" in sql:
            return _Scalar(self.record)
        raise AssertionError(f"unexpected reconciliation SQL: {sql}")


def test_scoped_reconciliation_records_verified_and_provider_unavailable_results(monkeypatch):
    from contextlib import contextmanager
    import app.red_team_evidence_reconciliation_worker as worker

    rows = [
        {"id": "evidence-row-000000000000000000000001", "reference": "evidence://artifact/version-a/digest/32"},
        {"id": "evidence-row-000000000000000000000002", "reference": "evidence://artifact/version-b/digest/64"},
    ]
    db = _ReconciliationDB(rows)

    @contextmanager
    def scoped_factory():
        yield db

    monkeypatch.setattr(
        worker, "inspect_red_team_evidence_index_record",
        lambda storage, row: (
            SimpleNamespace(status="verified", error_code=None)
            if row["id"] == rows[0]["id"]
            else SimpleNamespace(status="unverified", error_code="EVIDENCE_PROVIDER_UNAVAILABLE")
        ),
    )

    result = worker.reconcile_red_team_evidence_in_scoped_workspace(
        scoped_session_factory=scoped_factory,
        storage=SimpleNamespace(),
        limit=2,
    )

    assert result == {"checked": 2, "verified": 1, "missing": 0, "unverified": 1}
    record_calls = [
        params for sql, params in db.calls
        if "record_red_team_evidence_reconciliation" in sql
    ]
    assert record_calls == [
        {
            "evidence_id": rows[0]["id"], "reference": rows[0]["reference"],
            "status": "verified", "error_code": None,
        },
        {
            "evidence_id": rows[1]["id"], "reference": rows[1]["reference"],
            "status": "unverified", "error_code": "EVIDENCE_PROVIDER_UNAVAILABLE",
        },
    ]
    assert sum("renew_worker_maintenance_scope" in sql for sql, _ in db.calls) == 2


def test_scoped_reconciliation_fails_closed_if_workspace_lease_is_lost(monkeypatch):
    from contextlib import contextmanager
    import app.red_team_evidence_reconciliation_worker as worker

    db = _ReconciliationDB([
        {"id": "evidence-row-000000000000000000000003", "reference": "evidence://artifact/version/digest/32"},
    ], renew=False)

    @contextmanager
    def scoped_factory():
        yield db

    inspected = []
    monkeypatch.setattr(
        worker, "inspect_red_team_evidence_index_record",
        lambda storage, row: inspected.append(row),
    )

    with pytest.raises(RuntimeError, match="workspace lease expired"):
        worker.reconcile_red_team_evidence_in_scoped_workspace(
            scoped_session_factory=scoped_factory,
            storage=SimpleNamespace(),
            limit=1,
        )
    assert inspected == []
    assert not any("record_red_team_evidence_reconciliation" in sql for sql, _ in db.calls)


def test_orphan_inventory_page_commits_candidates_and_cursor_in_one_transaction():
    from contextlib import contextmanager
    from app.red_team_evidence_orphan_worker import record_orphan_inventory_page

    versions = [
        SimpleNamespace(
            artifact_id="00000000-0000-0000-0000-000000000011",
            object_version="provider-version-1",
            is_delete_marker=False,
        ),
        SimpleNamespace(
            artifact_id="00000000-0000-0000-0000-000000000012",
            object_version="provider-version-2",
            is_delete_marker=True,
        ),
    ]
    db = _ReconciliationDB([])
    db.commits = 0
    db.rollbacks = 0

    def execute(statement, parameters=None):
        sql = str(statement)
        params = parameters or {}
        db.calls.append((sql, params))
        if "load_red_team_evidence_inventory_scan" in sql:
            return _Rows([{
                "org_id": "00000000-0000-0000-0000-000000000001",
                "workspace_id": "00000000-0000-0000-0000-000000000002",
                "key_marker": None, "version_marker": None,
                "offset_value": 0, "status": "ready",
                "page_count": 0, "version_count": 0, "completed_at": None,
            }])
        if "record_red_team_evidence_orphan_candidate" in sql:
            return _Scalar(True)
        if "advance_red_team_evidence_inventory_scan" in sql:
            return _Scalar(True)
        raise AssertionError(f"unexpected inventory SQL: {sql}")

    db.execute = execute
    db.commit = lambda: setattr(db, "commits", db.commits + 1)
    db.rollback = lambda: setattr(db, "rollbacks", db.rollbacks + 1)

    @contextmanager
    def scoped_factory():
        yield db

    result = record_orphan_inventory_page(
        scoped_session_factory=scoped_factory,
        org_id="00000000-0000-0000-0000-000000000001",
        workspace_id="00000000-0000-0000-0000-000000000002",
        versions=versions,
        expected_cursor={"key_marker": None, "version_marker": None, "offset": 0},
        next_cursor={"key_marker": "key-2", "version_marker": "version-2", "offset": 0},
    )

    assert result == {"observed": 2, "recorded": 2}
    assert db.commits == 1
    assert db.rollbacks == 0
    assert sum("record_red_team_evidence_orphan_candidate" in sql for sql, _ in db.calls) == 2
    advance = next(params for sql, params in db.calls if "advance_red_team_evidence_inventory_scan" in sql)
    assert advance == {
        "expected_key_marker": None, "expected_version_marker": None,
        "expected_offset": 0, "next_key_marker": "key-2",
        "next_version_marker": "version-2", "next_offset": 0,
        "version_count": 2, "is_complete": False,
    }


def test_orphan_inventory_page_rejects_a_stale_cursor_before_recording_candidates():
    from contextlib import contextmanager
    from app.red_team_evidence_orphan_worker import record_orphan_inventory_page

    db = _ReconciliationDB([])
    db.commits = 0
    db.rollbacks = 0

    def execute(statement, parameters=None):
        sql = str(statement)
        db.calls.append((sql, parameters or {}))
        if "load_red_team_evidence_inventory_scan" in sql:
            return _Rows([{
                "org_id": "00000000-0000-0000-0000-000000000001",
                "workspace_id": "00000000-0000-0000-0000-000000000002",
                "key_marker": "already-advanced", "version_marker": None,
                "offset_value": 0, "status": "scanning",
                "page_count": 1, "version_count": 1, "completed_at": None,
            }])
        raise AssertionError(f"candidate writes must not run for a stale cursor: {sql}")

    db.execute = execute
    db.commit = lambda: setattr(db, "commits", db.commits + 1)
    db.rollback = lambda: setattr(db, "rollbacks", db.rollbacks + 1)

    @contextmanager
    def scoped_factory():
        yield db

    with pytest.raises(RuntimeError, match="inventory cursor changed"):
        record_orphan_inventory_page(
            scoped_session_factory=scoped_factory,
            org_id="00000000-0000-0000-0000-000000000001",
            workspace_id="00000000-0000-0000-0000-000000000002",
            versions=[SimpleNamespace(
                artifact_id="00000000-0000-0000-0000-000000000011",
                object_version="provider-version",
                is_delete_marker=False,
            )],
            expected_cursor={"key_marker": None, "version_marker": None, "offset": 0},
            next_cursor={"key_marker": "next", "version_marker": None, "offset": 0},
        )
    assert db.commits == 0
    assert db.rollbacks == 1
    assert not any("record_red_team_evidence_orphan_candidate" in sql for sql, _ in db.calls)


def test_orphan_inventory_page_rejects_provider_versions_outside_workspace_contract():
    from contextlib import contextmanager
    from app.red_team_evidence_orphan_worker import record_orphan_inventory_page

    db = _ReconciliationDB([])

    @contextmanager
    def scoped_factory():
        yield db

    with pytest.raises(ValueError, match="invalid provider inventory version"):
        record_orphan_inventory_page(
            scoped_session_factory=scoped_factory,
            org_id="00000000-0000-0000-0000-000000000001",
            workspace_id="00000000-0000-0000-0000-000000000002",
            versions=[SimpleNamespace(
                artifact_id="../other-workspace",
                object_version="provider-version",
                is_delete_marker=False,
            )],
        )

def test_inventory_scanner_resumes_provider_page_from_durable_workspace_cursor():
    from contextlib import contextmanager
    from app.red_team_evidence_orphan_worker import (
        scan_red_team_evidence_inventory_in_scoped_workspace,
    )

    db = _ReconciliationDB([])
    db.execute = lambda statement, parameters=None: (
        db.calls.append((str(statement), parameters or {}))
        or (
            _Rows([{
                "org_id": "00000000-0000-0000-0000-000000000001",
                "workspace_id": "00000000-0000-0000-0000-000000000002",
                "key_marker": "private/red-team/org/workspace/first",
                "version_marker": "opaque-version-marker",
                "offset_value": 0,
                "status": "scanning",
                "page_count": 3,
                "version_count": 8,
                "completed_at": None,
            }])
            if "load_red_team_evidence_inventory_scan" in str(statement)
            else _Scalar(True)
        )
    )

    @contextmanager
    def scoped_factory():
        yield db

    version = SimpleNamespace(
        artifact_id="00000000-0000-0000-0000-000000000021",
        object_version="provider-version-21",
        is_delete_marker=False,
    )

    class Storage:
        def __init__(self):
            self.calls = []

        def list_private_versions_page(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(
                versions=(version,),
                is_complete=True,
                next_key_marker=None,
                next_version_marker=None,
                next_offset=None,
            )

    storage = Storage()
    result = scan_red_team_evidence_inventory_in_scoped_workspace(
        scoped_session_factory=scoped_factory,
        storage=storage,
        org_id="00000000-0000-0000-0000-000000000001",
        workspace_id="00000000-0000-0000-0000-000000000002",
        limit=10,
    )

    assert storage.calls == [{
        "org_id": "00000000-0000-0000-0000-000000000001",
        "workspace_id": "00000000-0000-0000-0000-000000000002",
        "limit": 10,
        "key_marker": "private/red-team/org/workspace/first",
        "version_marker": "opaque-version-marker",
        "offset": 0,
    }]
    assert result == {"pages": 1, "observed": 1, "recorded": 1, "complete": True}
    assert db.commit_count == 3
    assert sum("renew_worker_maintenance_scope" in sql for sql, _ in db.calls) == 1


def test_orphan_inventory_reconciliation_resumes_provider_cursor_and_commits_page(monkeypatch):
    from app.artifact_storage import PrivateObjectInventoryPage
    import app.red_team_evidence_orphan_worker as worker

    cursor = {
        "org_id": "00000000-0000-0000-0000-000000000001",
        "workspace_id": "00000000-0000-0000-0000-000000000002",
        "key_marker": "private/key-1", "version_marker": "version-1",
        "offset": 0, "status": "scanning",
    }
    page = PrivateObjectInventoryPage(
        versions=(), is_complete=False,
        next_key_marker="private/key-2", next_version_marker="version-2",
    )
    storage = SimpleNamespace(list_private_versions_page=pytest.Mock() if hasattr(pytest, "Mock") else None)
    from unittest.mock import Mock
    storage.list_private_versions_page = Mock(return_value=page)
    load = Mock(return_value=cursor)
    record = Mock(return_value={"observed": 0, "recorded": 0})
    renew = Mock()
    monkeypatch.setattr(worker, "load_orphan_inventory_cursor", load)
    monkeypatch.setattr(worker, "_renew_orphan_inventory_lease", renew)
    monkeypatch.setattr(worker, "record_orphan_inventory_page", record)

    result = worker.reconcile_orphan_inventory_page(
        scoped_session_factory=_Session,
        storage=storage,
        org_id="00000000-0000-0000-0000-000000000001",
        workspace_id="00000000-0000-0000-0000-000000000002",
        limit=50,
    )

    assert result == {
        "observed": 0, "recorded": 0, "complete": False, "status": "scanning",
    }
    storage.list_private_versions_page.assert_called_once_with(
        org_id="00000000-0000-0000-0000-000000000001",
        workspace_id="00000000-0000-0000-0000-000000000002",
        limit=50, key_marker="private/key-1",
        version_marker="version-1", offset=0,
    )
    renew.assert_called_once_with(_Session)
    record.assert_called_once_with(
        scoped_session_factory=_Session,
        org_id="00000000-0000-0000-0000-000000000001",
        workspace_id="00000000-0000-0000-0000-000000000002",
        versions=(),
        expected_cursor={
            "key_marker": "private/key-1", "version_marker": "version-1", "offset": 0,
        },
        next_cursor={
            "key_marker": "private/key-2", "version_marker": "version-2", "offset": 0,
        },
        is_complete=False,
    )


def test_orphan_inventory_reconciliation_skips_provider_when_scan_is_complete(monkeypatch):
    import app.red_team_evidence_orphan_worker as worker
    from unittest.mock import Mock

    storage = SimpleNamespace(list_private_versions_page=Mock(
        side_effect=AssertionError("completed scans must not list provider objects")
    ))
    monkeypatch.setattr(worker, "load_orphan_inventory_cursor", lambda **_kwargs: {
        "org_id": "00000000-0000-0000-0000-000000000001",
        "workspace_id": "00000000-0000-0000-0000-000000000002",
        "key_marker": None, "version_marker": None, "offset": 0,
        "status": "complete", "page_count": 3, "version_count": 12,
        "completed_at": None,
    })

    result = worker.reconcile_orphan_inventory_page(
        scoped_session_factory=_Session,
        storage=storage,
        org_id="00000000-0000-0000-0000-000000000001",
        workspace_id="00000000-0000-0000-0000-000000000002",
    )

    assert result == {
        "observed": 0, "recorded": 0, "complete": True, "status": "complete",
    }
    storage.list_private_versions_page.assert_not_called()

def test_orphan_inventory_reconciliation_rejects_cursor_for_another_workspace(monkeypatch):
    import app.red_team_evidence_orphan_worker as worker
    from unittest.mock import Mock

    monkeypatch.setattr(worker, "load_orphan_inventory_cursor", lambda **_kwargs: {
        "org_id": "00000000-0000-0000-0000-000000000099",
        "workspace_id": "00000000-0000-0000-0000-000000000098",
        "key_marker": None, "version_marker": None, "offset": 0,
        "status": "ready", "page_count": 0, "version_count": 0,
        "completed_at": None,
    })
    storage = SimpleNamespace(list_private_versions_page=Mock())

    with pytest.raises(RuntimeError, match="workspace capability mismatch"):
        worker.reconcile_orphan_inventory_page(
            scoped_session_factory=_Session,
            storage=storage,
            org_id="00000000-0000-0000-0000-000000000001",
            workspace_id="00000000-0000-0000-0000-000000000002",
        )
    storage.list_private_versions_page.assert_not_called()
