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
