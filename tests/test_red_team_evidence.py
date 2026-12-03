import pytest

from app.artifact_storage import InMemoryPrivateObjectStorage, PrivateObjectReceipt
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


def test_evidence_reference_encodes_opaque_provider_versions_safely():
    class OpaqueVersionStorage(InMemoryPrivateObjectStorage):
        def put_private(self, **kwargs):
            receipt = super().put_private(**kwargs)
            versions = self._objects[receipt.object_key]
            content, _ = versions.pop(receipt.object_version)
            opaque_version = "provider/version+with=characters"
            replacement = PrivateObjectReceipt(
                object_key=receipt.object_key,
                object_version=opaque_version,
                sha256=receipt.sha256,
                byte_size=receipt.byte_size,
            )
            versions[opaque_version] = (content, replacement)
            return replacement

    storage = OpaqueVersionStorage()
    receipt = write_red_team_evidence(
        storage,
        org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001",
        attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="synthetic",
        evidence={"blocked": True},
    )

    assert len(receipt.reference.split("/")) == 6
    assert verify_red_team_evidence_reference(
        storage,
        org_id="org-1", workspace_id="workspace-1",
        assessment_id="00000000-0000-4000-8000-000000000001",
        attempt_id="00000000-0000-4000-8000-000000000002",
        scenario_id="llm.prompt-injection.synthetic.v1",
        data_class="synthetic",
        reference=receipt.reference,
    ) == {"blocked": True}


def test_evidence_writer_deletes_exact_object_when_readback_verification_fails():
    class FailingReadbackStorage(InMemoryPrivateObjectStorage):
        def __init__(self):
            super().__init__()
            self.deleted_versions = []

        def read_private(self, **kwargs):
            raise RuntimeError("synthetic read-back outage")

        def delete_private(self, **kwargs):
            self.deleted_versions.append(kwargs["object_version"])
            return super().delete_private(**kwargs)

    storage = FailingReadbackStorage()
    with pytest.raises(RedTeamEvidenceError, match="storage failed integrity verification"):
        write_red_team_evidence(
            storage,
            org_id="org-1", workspace_id="workspace-1",
            assessment_id="00000000-0000-4000-8000-000000000001",
            attempt_id="00000000-0000-4000-8000-000000000002",
            scenario_id="llm.prompt-injection.synthetic.v1",
            data_class="synthetic",
            evidence={"verified": True},
        )

    assert len(storage.deleted_versions) == 1
    assert storage._objects == {}


def test_evidence_writer_deletes_exact_object_when_readback_bytes_mismatch():
    class MismatchedReadbackStorage(InMemoryPrivateObjectStorage):
        def __init__(self):
            super().__init__()
            self.deleted_versions = []

        def read_private(self, **kwargs):
            super().read_private(**kwargs)
            return b"tampered-readback"

        def delete_private(self, **kwargs):
            self.deleted_versions.append(kwargs["object_version"])
            return super().delete_private(**kwargs)

    storage = MismatchedReadbackStorage()
    with pytest.raises(RedTeamEvidenceError, match="integrity verification"):
        write_red_team_evidence(
            storage,
            org_id="org-1", workspace_id="workspace-1",
            assessment_id="00000000-0000-4000-8000-000000000001",
            attempt_id="00000000-0000-4000-8000-000000000002",
            scenario_id="llm.prompt-injection.synthetic.v1",
            data_class="synthetic",
            evidence={"verified": True},
        )

    assert len(storage.deleted_versions) == 1
    assert storage._objects == {}
