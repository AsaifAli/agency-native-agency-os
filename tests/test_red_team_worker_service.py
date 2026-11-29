"""Unit contract for the Red Team worker capability adapter."""
from types import SimpleNamespace
from datetime import datetime, timezone

import pytest

from app.worker_service import (
    RedTeamAttemptCapability,
    WorkerServiceError,
    claim_red_team_attempt,
    renew_red_team_attempt_lease,
)


class _Result:
    def __init__(self, row):
        self.row = row

    def mappings(self):
        return self

    def one_or_none(self):
        return self.row


class _DB:
    def __init__(self, row=None, dialect="postgresql"):
        self.row = row
        self.calls = []
        self.dialect = dialect

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name=self.dialect))

    def execute(self, statement, params):
        self.calls.append((str(statement), params))
        return _Result(self.row)


def _row(**overrides):
    row = {
        "token": b"x" * 32,
        "org_id": "org-a",
        "workspace_id": "workspace-a",
        "assessment_id": "assessment-a",
        "attempt_id": "attempt-a",
        "scenario_id": "llm.prompt-injection.synthetic.v1",
        "attempt_number": 1,
        "lease_generation": 1,
        "commit_sha": "a" * 40,
        "target_asset_ref": "synthetic://asset",
        "pack_version": "1.0.0",
        "environment": "staging",
        "data_class": "synthetic",
    }
    row.update(overrides)
    return row


def test_claim_red_team_attempt_returns_scoped_process_local_capability():
    db = _DB(_row())

    capability = claim_red_team_attempt(db, worker_id="worker-1", lease_seconds=90)

    assert isinstance(capability, RedTeamAttemptCapability)
    assert capability.token == b"x" * 32
    assert capability.org_id == "org-a"
    assert capability.workspace_id == "workspace-a"
    assert capability.attempt_id == "attempt-a"
    assert capability.worker_id == "worker-1"
    assert capability.lease_generation == 1
    assert "agency_os_private.claim_red_team_attempt" in db.calls[0][0]
    assert db.calls[0][1] == {"worker_id": "worker-1", "lease_seconds": 90}
    assert "token" not in repr(capability)


def test_claim_red_team_attempt_returns_none_when_workspace_has_no_queued_attempt():
    assert claim_red_team_attempt(_DB(), worker_id="worker-1") is None


@pytest.mark.parametrize("worker_id", ["", " ", None, "x" * 161])
def test_claim_red_team_attempt_rejects_invalid_worker_identity(worker_id):
    with pytest.raises(ValueError):
        claim_red_team_attempt(_DB(), worker_id=worker_id)


@pytest.mark.parametrize("lease_seconds", [True, 14, 301, 1.5, None])
def test_claim_red_team_attempt_rejects_invalid_lease(lease_seconds):
    with pytest.raises(ValueError):
        claim_red_team_attempt(_DB(), worker_id="worker-1", lease_seconds=lease_seconds)


def test_claim_red_team_attempt_requires_postgresql():
    with pytest.raises(RuntimeError, match="require PostgreSQL"):
        claim_red_team_attempt(_DB(dialect="sqlite"), worker_id="worker-1")


@pytest.mark.parametrize(
    "overrides",
    [
        {"token": b"short"},
        {"environment": "production"},
        {"data_class": "confidential"},
    ],
)
def test_claim_red_team_attempt_rejects_untrusted_database_manifest(overrides):
    with pytest.raises(WorkerServiceError):
        claim_red_team_attempt(_DB(_row(**overrides)), worker_id="worker-1")



def test_renew_red_team_attempt_lease_returns_database_fenced_expiry():
    capability = RedTeamAttemptCapability(
        token=b"x" * 32,
        org_id="org-a",
        workspace_id="workspace-a",
        assessment_id="assessment-a",
        attempt_id="attempt-a",
        scenario_id="llm.prompt-injection.synthetic.v1",
        attempt_number=1,
        worker_id="worker-1",
        lease_generation=3,
        commit_sha="a" * 40,
        target_asset_ref="synthetic://asset",
        pack_version="1.0.0",
        environment="staging",
        data_class="synthetic",
    )
    expiry = datetime(2026, 11, 29, 20, 0, tzinfo=timezone.utc)
    db = _DB({"lease_expires_at": expiry})

    result = renew_red_team_attempt_lease(db, capability, lease_seconds=75)

    assert result == expiry
    assert "agency_os_private.renew_red_team_attempt_lease" in db.calls[0][0]
    assert db.calls[0][1] == {"token": b"x" * 32, "lease_seconds": 75}


def test_renew_red_team_attempt_lease_rejects_stale_generation_or_expired_token():
    capability = RedTeamAttemptCapability(
        token=b"x" * 32,
        org_id="org-a",
        workspace_id="workspace-a",
        assessment_id="assessment-a",
        attempt_id="attempt-a",
        scenario_id="llm.prompt-injection.synthetic.v1",
        attempt_number=1,
        worker_id="worker-1",
        lease_generation=3,
        commit_sha="a" * 40,
        target_asset_ref="synthetic://asset",
        pack_version="1.0.0",
        environment="staging",
        data_class="synthetic",
    )
    with pytest.raises(WorkerServiceError, match="expired, stale"):
        renew_red_team_attempt_lease(_DB(), capability)


def test_renew_red_team_attempt_lease_rejects_naive_database_expiry():
    capability = RedTeamAttemptCapability(
        token=b"x" * 32,
        org_id="org-a",
        workspace_id="workspace-a",
        assessment_id="assessment-a",
        attempt_id="attempt-a",
        scenario_id="llm.prompt-injection.synthetic.v1",
        attempt_number=1,
        worker_id="worker-1",
        lease_generation=3,
        commit_sha="a" * 40,
        target_asset_ref="synthetic://asset",
        pack_version="1.0.0",
        environment="staging",
        data_class="synthetic",
    )
    with pytest.raises(WorkerServiceError, match="invalid Red Team lease expiry"):
        renew_red_team_attempt_lease(
            _DB({"lease_expires_at": datetime(2026, 11, 29, 20, 0)}),
            capability,
        )
