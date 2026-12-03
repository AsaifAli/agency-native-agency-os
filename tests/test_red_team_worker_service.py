"""Unit contract for the Red Team worker capability adapter."""
from types import SimpleNamespace
from datetime import datetime, timezone

import pytest

from app.worker_service import (
    RedTeamAttemptCapability,
    WorkerServiceError,
    claim_red_team_attempt,
    renew_red_team_attempt_lease,
    recover_expired_red_team_attempts,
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



class _ScalarResult:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value


class _RecoveryDB(_DB):
    def execute(self, statement, params):
        self.calls.append((str(statement), params))
        return _ScalarResult(self.row)


def test_recover_expired_red_team_attempts_calls_workspace_scoped_rpc():
    db = _RecoveryDB(2)

    assert recover_expired_red_team_attempts(db, batch_size=10) == 2
    assert "agency_os_private.recover_expired_red_team_attempts" in db.calls[0][0]
    assert db.calls[0][1] == {"batch_size": 10}


@pytest.mark.parametrize("batch_size", [True, 0, 101, 1.5, None])
def test_recover_expired_red_team_attempts_rejects_invalid_batch_size(batch_size):
    with pytest.raises(ValueError):
        recover_expired_red_team_attempts(_RecoveryDB(0), batch_size=batch_size)


def test_recover_expired_red_team_attempts_requires_postgresql():
    with pytest.raises(RuntimeError, match="requires PostgreSQL"):
        recover_expired_red_team_attempts(_RecoveryDB(0, dialect="sqlite"))


def test_recover_expired_red_team_attempts_rejects_invalid_database_count():
    with pytest.raises(WorkerServiceError, match="invalid Red Team recovery count"):
        recover_expired_red_team_attempts(_RecoveryDB(101), batch_size=10)


@pytest.mark.parametrize(
    "result,evidence,findings",
    [
        ({"outcome": "passed", "passed": True}, ["evidence://run/1"], []),
        ({"outcome": "failed", "passed": False}, ["evidence://run/1"], []),
        ({"outcome": "not_tested", "passed": None}, [], []),
        ({"outcome": "error", "passed": None}, [], []),
    ],
)
def test_red_team_completion_accepts_bounded_outcome_contract(result, evidence, findings):
    from app.worker_service import _validate_red_team_completion

    normalized = _validate_red_team_completion(result, evidence, findings)
    assert normalized == {
        "result": result,
        "evidence_references": evidence,
        "findings": findings,
    }


@pytest.mark.parametrize(
    "result,evidence,findings",
    [
        ({"outcome": "passed", "passed": False}, ["evidence://1"], []),
        ({"outcome": "passed", "passed": True, "raw_prompt": "secret"}, ["evidence://1"], []),
        ({"outcome": "passed", "passed": True}, [], []),
        ({"outcome": "unknown", "passed": None}, [], []),
        ({"outcome": "failed", "passed": None}, [], []),
        ({"outcome": "not_tested", "passed": None}, ["evidence://1"], []),
        ({"outcome": "passed", "passed": True}, ["bad evidence ref with spaces"], []),
        ({"outcome": "passed", "passed": True}, ["evidence://1"] * 21, []),
        ({"outcome": "passed", "passed": True}, ["evidence://1"], [{"title": "missing fields"}]),
        ({"outcome": "passed", "passed": True}, ["evidence://1"], [{"finding_key": "f1", "title": "x", "description": "x", "severity": "critical", "confidence": "high", "evidence_references": []}]),
    ],
)
def test_red_team_completion_rejects_invalid_or_unbounded_payloads(result, evidence, findings):
    from app.worker_service import _validate_red_team_completion, WorkerServiceError

    with pytest.raises(WorkerServiceError):
        _validate_red_team_completion(result, evidence, findings)


def test_red_team_completion_adapter_calls_scoped_database_rpc():
    from app.worker_service import complete_red_team_attempt

    capability = RedTeamAttemptCapability(
        token=b"x" * 32, org_id="org-a", workspace_id="workspace-a",
        assessment_id="assessment-a", attempt_id="attempt-a",
        scenario_id="llm.prompt-injection.synthetic.v1", attempt_number=1,
        worker_id="worker-1", lease_generation=2, commit_sha="a" * 40,
        target_asset_ref="synthetic://asset", pack_version="1.0.0",
        environment="staging", data_class="synthetic",
    )
    db = _RecoveryDB(True)
    assert complete_red_team_attempt(
        db, capability,
        result={"outcome": "passed", "passed": True},
        evidence_references=["evidence://run/1"],
        findings=[],
    ) is True
    assert "agency_os_private.complete_red_team_attempt" in db.calls[0][0]



@pytest.mark.parametrize(
    "result,findings",
    [
        ({"outcome": [], "passed": None}, []),
        ({"outcome": "passed", "passed": True}, [{
            "finding_key": "f1", "title": "x", "description": "x",
            "severity": [], "confidence": "high",
            "evidence_references": ["evidence://run/1"],
            "remediation_guidance": "",
        }]),
    ],
)
def test_red_team_completion_rejects_unhashable_enum_values(result, findings):
    from app.worker_service import _validate_red_team_completion

    evidence = [] if result["passed"] is None else ["evidence://run/1"]
    with pytest.raises(WorkerServiceError):
        _validate_red_team_completion(result, evidence, findings)


def test_red_team_completion_redacts_pii_from_persisted_finding_text():
    from app.worker_service import _validate_red_team_completion

    evidence = ["evidence://run/1"]
    finding = {
        "finding_key": "pii-exposure",
        "title": "Contact leak for person@example.com",
        "description": "The response exposed phone +1 415 555 0134.",
        "severity": "high",
        "confidence": "high",
        "evidence_references": evidence,
        "remediation_guidance": "Remove the exposed email person@example.com.",
    }

    normalized = _validate_red_team_completion(
        {"outcome": "failed", "passed": False}, evidence, [finding],
    )

    persisted = normalized["findings"][0]
    assert "person@example.com" not in persisted["title"]
    assert "[REDACTED_EMAIL]" in persisted["title"]
    assert "+1 415 555 0134" not in persisted["description"]
    assert "[REDACTED_PHONE]" in persisted["description"]
    assert "person@example.com" not in persisted["remediation_guidance"]


def test_red_team_completion_blocks_secret_material_in_finding_text():
    from app.worker_service import _validate_red_team_completion

    evidence = ["evidence://run/1"]
    finding = {
        "finding_key": "secret-exposure",
        "title": "Provider credential exposed",
        "description": "The response contained sk-proj-" + "A" * 24,
        "severity": "critical",
        "confidence": "high",
        "evidence_references": evidence,
        "remediation_guidance": "Rotate the credential immediately.",
    }

    with pytest.raises(WorkerServiceError, match="data-protection"):
        _validate_red_team_completion(
            {"outcome": "failed", "passed": False}, evidence, [finding],
        )


@pytest.mark.parametrize("reference", [
    "https://attacker.example/evidence",
    "file:///etc/passwd",
    "evidence://run/../secret",
    "evidence://run\\n/secret",
])
def test_red_team_completion_rejects_non_opaque_or_traversal_evidence_references(reference):
    from app.worker_service import _validate_red_team_completion

    with pytest.raises(WorkerServiceError, match="opaque evidence"):
        _validate_red_team_completion(
            {"outcome": "passed", "passed": True}, [reference], [],
        )


@pytest.mark.parametrize("finding_key", [
    "Contact person@example.com",
    "../private-record",
    "UPPERCASE KEY",
    "key\\nwith-control",
])
def test_red_team_completion_rejects_noncanonical_finding_keys(finding_key):
    from app.worker_service import _validate_red_team_completion

    finding = {
        "finding_key": finding_key,
        "title": "Synthetic issue",
        "description": "Synthetic evidence-backed issue description.",
        "severity": "high",
        "confidence": "high",
        "evidence_references": ["evidence://run/1"],
        "remediation_guidance": "Apply the relevant control.",
    }
    with pytest.raises(WorkerServiceError, match="finding key"):
        _validate_red_team_completion(
            {"outcome": "failed", "passed": False},
            ["evidence://run/1"], [finding],
        )



def test_red_team_completion_adapter_uses_atomic_signed_attestation_rpc():
    import base64
    import json
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app.red_team_attestation import sign_runner_attestation
    from app.worker_service import complete_red_team_attempt

    capability = RedTeamAttemptCapability(
        token=b"x" * 32, org_id="org-a", workspace_id="workspace-a",
        assessment_id="assessment-a", attempt_id="attempt-a",
        scenario_id="llm.prompt-injection.synthetic.v1", attempt_number=1,
        worker_id="worker-1", lease_generation=2, commit_sha="a" * 40,
        target_asset_ref="synthetic://asset", pack_version="1.0.0",
        environment="staging", data_class="synthetic",
    )
    private_key = Ed25519PrivateKey.generate()
    private_key_b64 = base64.b64encode(
        private_key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    ).decode("ascii")
    payload = {
        "schema_version": 1, "runner_id": "runner-a", "key_id": "key-a",
        "org_id": capability.org_id, "workspace_id": capability.workspace_id,
        "assessment_id": capability.assessment_id, "attempt_id": capability.attempt_id,
        "scenario_id": capability.scenario_id, "attempt_number": capability.attempt_number,
        "target_asset_ref": capability.target_asset_ref, "commit_sha": capability.commit_sha,
        "environment": capability.environment, "data_class": capability.data_class,
        "pack_version": capability.pack_version, "outcome": "passed", "passed": True,
        "evidence_references": ["evidence://run/1"],
        "runner_image_digest": "sha256:" + "1".repeat(64),
        "toolchain_digest": "sha256:" + "2".repeat(64),
        "execution_started_at": "2026-12-03T10:00:00+00:00",
        "execution_finished_at": "2026-12-03T10:00:01+00:00",
    }
    attestation = sign_runner_attestation(
        payload=payload, private_key_b64=private_key_b64,
    )
    db = _RecoveryDB(True)
    assert complete_red_team_attempt(
        db, capability,
        result={"outcome": "passed", "passed": True, "runner_attestation": attestation},
        evidence_references=["evidence://run/1"],
        findings=[],
    ) is True

    sql, parameters = db.calls[0]
    assert "complete_red_team_attempt_with_attestation" in sql
    assert json.loads(parameters["result"]) == {"outcome": "passed", "passed": True}
    assert json.loads(parameters["attestation"]) == attestation
