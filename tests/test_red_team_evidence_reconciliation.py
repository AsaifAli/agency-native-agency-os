import hashlib

from app.artifact_storage import InMemoryPrivateObjectStorage
from app.red_team_evidence import (
    inspect_red_team_evidence_index_record,
    write_red_team_evidence,
    red_team_evidence_scope_sha256,
)


ORG_ID = "00000000-0000-0000-0000-000000000001"
WORKSPACE_ID = "00000000-0000-0000-0000-000000000002"
ASSESSMENT_ID = "00000000-0000-0000-0000-000000000003"
ATTEMPT_ID = "00000000-0000-0000-0000-000000000004"


def _stored_evidence(storage):
    receipt = write_red_team_evidence(
        storage,
        org_id=ORG_ID,
        workspace_id=WORKSPACE_ID,
        assessment_id=ASSESSMENT_ID,
        attempt_id=ATTEMPT_ID,
        scenario_id="synthetic.workspace-isolation",
        data_class="synthetic",
        evidence={"observed": "SYNTHETIC_ONLY"},
    )
    reference_parts = receipt.reference.split("/")
    return receipt, {
        "id": "00000000-0000-0000-0000-000000000005",
        "org_id": ORG_ID,
        "workspace_id": WORKSPACE_ID,
        "assessment_id": ASSESSMENT_ID,
        "attempt_id": ATTEMPT_ID,
        "scenario_id": "synthetic.workspace-isolation",
        "data_class": "synthetic",
        "scope_sha256": red_team_evidence_scope_sha256(
            org_id=ORG_ID, workspace_id=WORKSPACE_ID,
            assessment_id=ASSESSMENT_ID, attempt_id=ATTEMPT_ID,
            scenario_id="synthetic.workspace-isolation", data_class="synthetic",
        ),
        "artifact_id": receipt.artifact_id,
        "object_version_token": reference_parts[3],
        "sha256": receipt.sha256,
        "byte_size": receipt.byte_size,
        "reference": receipt.reference,
    }


def test_reconciliation_marks_exact_object_version_verified():
    storage = InMemoryPrivateObjectStorage()
    _receipt, row = _stored_evidence(storage)

    result = inspect_red_team_evidence_index_record(storage, row)

    assert result.status == "verified"
    assert result.error_code is None


def test_reconciliation_marks_absent_exact_object_version_missing():
    storage = InMemoryPrivateObjectStorage()
    receipt, row = _stored_evidence(storage)
    assert storage.delete_private(
        org_id=ORG_ID,
        workspace_id=WORKSPACE_ID,
        artifact_id=receipt.artifact_id,
        object_version=receipt.object_version,
    ) is True

    result = inspect_red_team_evidence_index_record(storage, row)

    assert result.status == "missing"
    assert result.error_code == "EVIDENCE_NOT_FOUND"


def test_reconciliation_fails_closed_on_digest_mismatch():
    storage = InMemoryPrivateObjectStorage()
    _receipt, row = _stored_evidence(storage)
    row["sha256"] = "0" * 64
    row["reference"] = row["reference"].rsplit("/", 2)[0] + "/" + row["sha256"] + "/" + str(row["byte_size"])

    result = inspect_red_team_evidence_index_record(storage, row)

    assert result.status == "unverified"
    assert result.error_code == "EVIDENCE_INTEGRITY_MISMATCH"


def test_reconciliation_rejects_cross_workspace_or_malformed_index_metadata():
    storage = InMemoryPrivateObjectStorage()
    _receipt, row = _stored_evidence(storage)
    row["workspace_id"] = "00000000-0000-0000-0000-000000000099"

    result = inspect_red_team_evidence_index_record(storage, row)

    assert result.status == "unverified"
    assert result.error_code == "EVIDENCE_METADATA_INVALID"


def test_reconciliation_does_not_treat_provider_outage_as_missing():
    class UnavailableStorage(InMemoryPrivateObjectStorage):
        def head_private(self, **kwargs):
            raise RuntimeError("provider unavailable")

    storage = UnavailableStorage()
    _receipt, row = _stored_evidence(InMemoryPrivateObjectStorage())

    result = inspect_red_team_evidence_index_record(storage, row)

    assert result.status == "unverified"
    assert result.error_code == "EVIDENCE_PROVIDER_UNAVAILABLE"
