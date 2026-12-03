import base64
import json

import pytest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.red_team_attestation import (
    sign_runner_attestation,
    trusted_runner_keys_from_json,
    verify_runner_attestation,
    validate_runner_attestation_envelope,
)


def _key_material():
    private = Ed25519PrivateKey.generate()
    private_b64 = base64.b64encode(
        private.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    ).decode("ascii")
    public_b64 = base64.b64encode(
        private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    ).decode("ascii")
    return private_b64, public_b64


def _payload():
    return {
        "schema_version": 1,
        "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
        "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
        "runner_id": "runner-a",
        "key_id": "key-a",
        "org_id": "org-a",
        "workspace_id": "workspace-a",
        "assessment_id": "assessment-a",
        "attempt_id": "attempt-a",
        "scenario_id": "scenario-a",
        "attempt_number": 1,
        "target_asset_ref": "asset:a",
        "commit_sha": "a" * 40,
        "environment": "staging",
        "data_class": "synthetic",
        "pack_version": "v1",
        "outcome": "passed",
        "passed": True,
        "evidence_references": ["evidence://attempt-a"],
        "execution_started_at": "2026-12-03T10:00:00+00:00",
        "execution_finished_at": "2026-12-03T10:00:01+00:00",
    }


def _context(payload):
    return {
        key: payload[key] for key in (
            "org_id", "workspace_id", "assessment_id", "attempt_id",
            "scenario_id", "attempt_number", "target_asset_ref", "commit_sha",
            "environment", "data_class", "pack_version", "outcome", "passed",
            "evidence_references",
        )
    }


def test_ed25519_runner_attestation_verifies_against_trusted_key_and_exact_context():
    private_b64, public_b64 = _key_material()
    payload = _payload()
    attestation = sign_runner_attestation(
        payload=payload, private_key_b64=private_b64,
    )
    trusted = {"key-a": {"runner_id": "runner-a", "public_key_b64": public_b64, "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222"}}
    from datetime import datetime, timezone
    assert verify_runner_attestation(
        attestation,
        expected_context=_context(payload),
        trusted_runner_keys=trusted,
        attempt_started_at=datetime(2026, 12, 3, 9, 59, 59, tzinfo=timezone.utc),
        attempt_finished_at=datetime(2026, 12, 3, 10, 0, 2, tzinfo=timezone.utc),
    )


def test_ed25519_runner_attestation_rejects_payload_tampering_and_wrong_commit():
    private_b64, public_b64 = _key_material()
    payload = _payload()
    attestation = sign_runner_attestation(payload=payload, private_key_b64=private_b64)
    trusted = {"key-a": {"runner_id": "runner-a", "public_key_b64": public_b64, "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222"}}
    from datetime import datetime, timezone
    expected = _context(payload)
    expected["commit_sha"] = "b" * 40
    assert not verify_runner_attestation(
        attestation, expected_context=expected, trusted_runner_keys=trusted,
        attempt_started_at=datetime(2026, 12, 3, 9, 59, 59, tzinfo=timezone.utc),
        attempt_finished_at=datetime(2026, 12, 3, 10, 0, 2, tzinfo=timezone.utc),
    )
    tampered = {**attestation, "payload": {**payload, "commit_sha": "b" * 40}}
    assert not verify_runner_attestation(
        tampered, expected_context=_context(payload), trusted_runner_keys=trusted,
        attempt_started_at=datetime(2026, 12, 3, 9, 59, 59, tzinfo=timezone.utc),
        attempt_finished_at=datetime(2026, 12, 3, 10, 0, 2, tzinfo=timezone.utc),
    )


def test_runner_attestation_rejects_unknown_runner_and_invalid_execution_window():
    private_b64, public_b64 = _key_material()
    payload = _payload()
    attestation = sign_runner_attestation(payload=payload, private_key_b64=private_b64)
    from datetime import datetime, timezone
    bounds = {
        "attempt_started_at": datetime(2026, 12, 3, 10, 0, 0, tzinfo=timezone.utc),
        "attempt_finished_at": datetime(2026, 12, 3, 10, 0, 2, tzinfo=timezone.utc),
    }
    assert not verify_runner_attestation(
        attestation, expected_context=_context(payload),
        trusted_runner_keys={}, **bounds,
    )
    assert not verify_runner_attestation(
        attestation, expected_context=_context(payload),
        trusted_runner_keys={"key-a": {"runner_id": "other-runner", "public_key_b64": public_b64, "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222"}},
        **bounds,
    )


def test_trusted_runner_registry_rejects_malformed_entries_as_a_whole():
    _private_b64, public_b64 = _key_material()
    good = json.dumps({"key-a": {"runner_id": "runner-a", "public_key_b64": public_b64, "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222"}})
    assert set(trusted_runner_keys_from_json(good)) == {"key-a"}
    malformed = json.dumps({
        "key-a": {"runner_id": "runner-a", "public_key_b64": public_b64, "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222"},
        "key-b": {"runner_id": "runner-b", "public_key_b64": "not-base64"},
    })
    assert trusted_runner_keys_from_json(malformed) == {}


def test_runner_attestation_rejects_partial_expected_context():
    private_b64, public_b64 = _key_material()
    payload = _payload()
    attestation = sign_runner_attestation(payload=payload, private_key_b64=private_b64)
    from datetime import datetime, timezone
    assert not verify_runner_attestation(
        attestation,
        expected_context={"commit_sha": payload["commit_sha"]},
        trusted_runner_keys={"key-a": {"runner_id": "runner-a", "public_key_b64": public_b64, "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222"}},
        attempt_started_at=datetime(2026, 12, 3, 9, 59, 59, tzinfo=timezone.utc),
        attempt_finished_at=datetime(2026, 12, 3, 10, 0, 2, tzinfo=timezone.utc),
    )


def test_runner_attestation_rejects_boolean_attempt_number_and_invalid_manifest_values():
    private_b64, public_b64 = _key_material()
    from datetime import datetime, timezone
    bounds = {
        "attempt_started_at": datetime(2026, 12, 3, 9, 59, 59, tzinfo=timezone.utc),
        "attempt_finished_at": datetime(2026, 12, 3, 10, 0, 2, tzinfo=timezone.utc),
    }
    trusted = {"key-a": {"runner_id": "runner-a", "public_key_b64": public_b64, "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222"}}
    for changes in (
        {"attempt_number": True},
        {"runner_id": ""},
        {"commit_sha": "not-a-commit"},
        {"environment": "production"},
        {"data_class": "confidential"},
    ):
        payload = {**_payload(), **changes}
        attestation = sign_runner_attestation(payload=payload, private_key_b64=private_b64)
        assert not verify_runner_attestation(
            attestation, expected_context=_context(payload),
            trusted_runner_keys=trusted, **bounds,
        )



def test_worker_completion_validator_preserves_only_a_valid_signed_envelope():
    from app.worker_service import _validate_red_team_completion, WorkerServiceError

    private_b64, _public_b64 = _key_material()
    payload = _payload()
    attestation = sign_runner_attestation(
        payload=payload, private_key_b64=private_b64,
    )
    assert validate_runner_attestation_envelope(attestation)
    result = _validate_red_team_completion(
        {"outcome": "passed", "passed": True, "runner_attestation": attestation},
        ["evidence://attempt-a"],
        [],
    )
    assert result["result"]["runner_attestation"] == attestation

    malformed = {**attestation, "signature_b64": "invalid"}
    assert not validate_runner_attestation_envelope(malformed)
    with pytest.raises(WorkerServiceError, match="attestation envelope"):
        _validate_red_team_completion(
            {"outcome": "passed", "passed": True, "runner_attestation": malformed},
            ["evidence://attempt-a"],
            [],
        )



def test_runner_attestation_rejects_boolean_schema_version():
    private_b64, _public_b64 = _key_material()
    payload = _payload()
    payload["schema_version"] = True
    with pytest.raises(ValueError, match="schema version"):
        sign_runner_attestation(payload=payload, private_key_b64=private_b64)


def test_runner_signing_configuration_requires_complete_matching_trust_material():
    from app.red_team_attestation import validate_runner_signing_configuration

    private_b64, public_b64 = _key_material()
    trusted = json.dumps({
        "key-a": {"runner_id": "runner-a", "public_key_b64": public_b64, "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222"},
    })
    assert validate_runner_signing_configuration(
        runner_id="", key_id="", private_key_b64=None,
        trusted_runner_keys_json="{}",
    ) is False
    assert validate_runner_signing_configuration(
        runner_id="runner-a", key_id="key-a", private_key_b64=private_b64,
        trusted_runner_keys_json=trusted,
        runner_image_digest="sha256:1111111111111111111111111111111111111111111111111111111111111111", toolchain_digest="sha256:2222222222222222222222222222222222222222222222222222222222222222",
    ) is True
    with pytest.raises(ValueError, match="incomplete"):
        validate_runner_signing_configuration(
            runner_id="runner-a", key_id="", private_key_b64=None,
            trusted_runner_keys_json=trusted,
        )
    with pytest.raises(ValueError, match="not trusted"):
        validate_runner_signing_configuration(
            runner_id="runner-b", key_id="key-a", private_key_b64=private_b64,
            trusted_runner_keys_json=trusted,
            runner_image_digest="sha256:1111111111111111111111111111111111111111111111111111111111111111", toolchain_digest="sha256:2222222222222222222222222222222222222222222222222222222222222222",
        )
    other_private_b64, _other_public_b64 = _key_material()
    with pytest.raises(ValueError, match="does not match"):
        validate_runner_signing_configuration(
            runner_id="runner-a", key_id="key-a", private_key_b64=other_private_b64,
            trusted_runner_keys_json=trusted,
            runner_image_digest="sha256:1111111111111111111111111111111111111111111111111111111111111111", toolchain_digest="sha256:2222222222222222222222222222222222222222222222222222222222222222",
        )
    with pytest.raises(ValueError, match="digest does not match"):
        validate_runner_signing_configuration(
            runner_id="runner-a", key_id="key-a", private_key_b64=private_b64,
            trusted_runner_keys_json=trusted,
            runner_image_digest="sha256:" + "3" * 64,
            toolchain_digest="sha256:2222222222222222222222222222222222222222222222222222222222222222",
        )



def test_runner_attestation_rejects_unpinned_or_mismatched_runner_digests():
    private_b64, public_b64 = _key_material()
    payload = _payload()
    attestation = sign_runner_attestation(payload=payload, private_key_b64=private_b64)
    from datetime import datetime, timezone
    bounds = {
        "attempt_started_at": datetime(2026, 12, 3, 9, 59, 59, tzinfo=timezone.utc),
        "attempt_finished_at": datetime(2026, 12, 3, 10, 0, 2, tzinfo=timezone.utc),
    }
    trusted = {"key-a": {
        "runner_id": "runner-a", "public_key_b64": public_b64,
        "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
    }}
    assert verify_runner_attestation(
        attestation, expected_context=_context(payload),
        trusted_runner_keys=trusted, **bounds,
    )
    for field, value in (
        ("runner_image_digest", "sha256:" + "3" * 64),
        ("toolchain_digest", "sha256:" + "4" * 64),
        ("runner_image_digest", "invalid"),
    ):
        changed = {**payload, field: value}
        changed_attestation = sign_runner_attestation(
            payload=changed, private_key_b64=private_b64,
        )
        assert not verify_runner_attestation(
            changed_attestation, expected_context=_context(changed),
            trusted_runner_keys=trusted, **bounds,
        )


def test_trusted_runner_registry_requires_valid_image_and_toolchain_pins():
    _private_b64, public_b64 = _key_material()
    for entry in (
        {"runner_id": "runner-a", "public_key_b64": public_b64},
        {"runner_id": "runner-a", "public_key_b64": public_b64,
         "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "invalid"},
    ):
        assert trusted_runner_keys_from_json(json.dumps({"key-a": entry})) == {}
