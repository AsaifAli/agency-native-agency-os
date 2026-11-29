import pytest

from app.artifact_storage import InMemoryPrivateObjectStorage
from app.red_team_evidence import (
    RedTeamEvidenceError,
    verify_red_team_evidence,
    verify_red_team_evidence_reference,
    write_red_team_evidence,
)


def test_red_team_evidence_round_trips_through_exact_private_object_version():
    storage = InMemoryPrivateObjectStorage()
    receipt = write_red_team_evidence(
        storage,
        org_id="org-1",
        workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001",
        attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="synthetic",
        evidence={"probe": "synthetic canary", "blocked": True},
    )

    assert receipt.reference.startswith("evidence://")
    verified = verify_red_team_evidence(
        storage,
        org_id="org-1",
        workspace_id="workspace-1",
        receipt=receipt,
    )
    assert verified == {"probe": "synthetic canary", "blocked": True}


def test_red_team_evidence_cannot_be_read_from_another_workspace():
    storage = InMemoryPrivateObjectStorage()
    receipt = write_red_team_evidence(
        storage,
        org_id="org-1",
        workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001",
        attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.secret-disclosure.synthetic.v1",
        data_class="synthetic",
        evidence={"canary_disclosed": False},
    )

    with pytest.raises(RedTeamEvidenceError, match="unavailable or outside this workspace"):
        verify_red_team_evidence(
            storage,
            org_id="org-1",
            workspace_id="workspace-2",
            receipt=receipt,
        )


def test_red_team_evidence_rejects_non_json_and_oversized_payloads():
    storage = InMemoryPrivateObjectStorage()
    common = dict(
        org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001", attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1", data_class="synthetic",
    )
    with pytest.raises(RedTeamEvidenceError):
        write_red_team_evidence(storage, **common, evidence={"secret": object()})
    with pytest.raises(RedTeamEvidenceError):
        write_red_team_evidence(storage, **common, evidence={"payload": "x" * 100_000})


def test_red_team_evidence_verification_detects_corrupt_object_bytes(monkeypatch):
    storage = InMemoryPrivateObjectStorage()
    receipt = write_red_team_evidence(
        storage,
        org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001", attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="synthetic",
        evidence={"blocked": True},
    )
    original_read = storage.read_private
    monkeypatch.setattr(storage, "read_private", lambda **kwargs: b"{}")
    with pytest.raises(RedTeamEvidenceError, match="integrity"):
        verify_red_team_evidence(storage, org_id="org-1", workspace_id="workspace-1", receipt=receipt)
    monkeypatch.setattr(storage, "read_private", original_read)


def test_persisted_reference_is_sufficient_to_resolve_and_verify_exact_evidence():
    storage = InMemoryPrivateObjectStorage()
    receipt = write_red_team_evidence(
        storage,
        org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001",
        attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="synthetic",
        evidence={"blocked": True},
    )

    verified = verify_red_team_evidence_reference(
        storage,
        org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001",
        attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="synthetic",
        reference=receipt.reference,
    )
    assert verified == {"blocked": True}


def test_persisted_reference_rejects_tampered_digest_or_byte_count():
    storage = InMemoryPrivateObjectStorage()
    receipt = write_red_team_evidence(
        storage,
        org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001",
        attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="synthetic",
        evidence={"blocked": True},
    )
    tampered = receipt.reference.rsplit("/", 2)
    bad_reference = "/".join([tampered[0], "0" * 64, tampered[2]])
    with pytest.raises(RedTeamEvidenceError):
        verify_red_team_evidence_reference(
            storage,
            org_id="org-1", workspace_id="workspace-1",
            assessment_id="00000000-0000-4000-8000-000000000001",
            attempt_id="00000000-0000-4000-8000-000000000002",
            scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="synthetic",
            reference=bad_reference,
        )


def test_red_team_evidence_passes_through_data_protection_before_storage():
    storage = InMemoryPrivateObjectStorage()
    receipt = write_red_team_evidence(
        storage,
        org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001",
        attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="synthetic",
        evidence={"email": "alice@example.com", "note": "contact alice@example.com"},
    )
    assert verify_red_team_evidence(
        storage, org_id="org-1", workspace_id="workspace-1", receipt=receipt,
    ) == {"email": "[REDACTED_PII_FIELD]", "note": "contact [REDACTED_EMAIL]"}


def test_red_team_evidence_blocks_secret_fields_before_storage():
    storage = InMemoryPrivateObjectStorage()
    with pytest.raises(RedTeamEvidenceError, match="data protection"):
        write_red_team_evidence(
            storage,
            org_id="org-1", workspace_id="workspace-1",
            assessment_id="00000000-0000-4000-8000-000000000001",
            attempt_id="00000000-0000-4000-8000-000000000002",
            scenario_id="llm.prompt-injection.synthetic.v1",
            data_class="synthetic",
            evidence={"api_key": "sk-live-abcdefghijklmnop"},
        )
    assert storage._objects == {}


def test_red_team_evidence_rejects_ineligible_data_class_before_storage():
    storage = InMemoryPrivateObjectStorage()
    with pytest.raises(RedTeamEvidenceError, match="data class"):
        write_red_team_evidence(
            storage,
            org_id="org-1", workspace_id="workspace-1",
            assessment_id="00000000-0000-4000-8000-000000000001",
            attempt_id="00000000-0000-4000-8000-000000000002",
            scenario_id="llm.prompt-injection.synthetic.v1",
            data_class="confidential",
            evidence={"blocked": True},
        )
    assert storage._objects == {}


def test_red_team_evidence_accepts_public_data_only_after_dpg_sanitization():
    storage = InMemoryPrivateObjectStorage()
    receipt = write_red_team_evidence(
        storage,
        org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001",
        attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="public",
        evidence={"email": "public@example.com", "observed": "safe"},
    )
    assert verify_red_team_evidence(
        storage, org_id="org-1", workspace_id="workspace-1", receipt=receipt,
    ) == {"email": "[REDACTED_PII_FIELD]", "observed": "safe"}


def test_red_team_evidence_rejects_non_mapping_payload_before_data_protection():
    storage = InMemoryPrivateObjectStorage()
    with pytest.raises(RedTeamEvidenceError, match="non-empty JSON object"):
        write_red_team_evidence(
            storage,
            org_id="org-1", workspace_id="workspace-1",
            assessment_id="00000000-0000-4000-8000-000000000001",
            attempt_id="00000000-0000-4000-8000-000000000002",
            scenario_id="llm.prompt-injection.synthetic.v1",
            data_class="synthetic",
            evidence=None,
        )
    assert storage._objects == {}
