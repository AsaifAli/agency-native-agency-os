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


def test_orphan_inventory_page_records_candidates_through_workspace_rpc():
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
    db.execute = lambda statement, parameters=None: (
        db.calls.append((str(statement), parameters or {}))
        or _Scalar(True)
    )

    @contextmanager
    def scoped_factory():
        yield db

    result = record_orphan_inventory_page(
        scoped_session_factory=scoped_factory,
        org_id="00000000-0000-0000-0000-000000000001",
        workspace_id="00000000-0000-0000-0000-000000000002",
        versions=versions,
    )

    assert result == {"observed": 2, "recorded": 2}
    calls = [params for sql, params in db.calls if "record_red_team_evidence_orphan_candidate" in sql]
    assert calls == [
        {
            "artifact_id": versions[0].artifact_id,
            "object_version_token": versions[0].object_version,
            "is_delete_marker": False,
        },
        {
            "artifact_id": versions[1].artifact_id,
            "object_version_token": versions[1].object_version,
            "is_delete_marker": True,
        },
    ]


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
