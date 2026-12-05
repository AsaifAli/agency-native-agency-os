"""Cryptographic identity and scope verification for Red Team runner results.

Runner attestations prove which configured runner signed a persisted attempt.
They do not replace evidence-object integrity checks or assessment authorization.
"""
from __future__ import annotations

import base64
import binascii
import hmac
import json
import re
from datetime import datetime, timezone
from typing import Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


_REQUIRED_FIELDS = frozenset({
    "schema_version", "runner_id", "key_id", "org_id", "workspace_id",
    "assessment_id", "attempt_id", "scenario_id", "attempt_number",
    "target_asset_ref", "commit_sha", "environment", "data_class",
    "pack_version", "outcome", "passed", "evidence_references",
    "execution_started_at", "execution_finished_at",
    "runner_image_digest", "toolchain_digest",
})

_EXPECTED_CONTEXT_FIELDS = frozenset({
    "org_id", "workspace_id", "assessment_id", "attempt_id",
    "scenario_id", "attempt_number", "target_asset_ref", "commit_sha",
    "environment", "data_class", "pack_version", "outcome", "passed",
    "evidence_references",
})
_COMMIT_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_SHA256_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_SCENARIO_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,119}$")


def _decode_key(value: str, expected_length: int) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError("key material is missing")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("key material is not valid base64") from exc
    if len(decoded) != expected_length:
        raise ValueError("key material has an invalid length")
    return decoded


def _canonical_payload(payload: dict) -> bytes:
    if not isinstance(payload, dict) or set(payload) != _REQUIRED_FIELDS:
        raise ValueError("runner attestation payload has an invalid schema")
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise ValueError("runner attestation schema version is unsupported")
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")


def sign_runner_attestation(*, payload: dict, private_key_b64: str) -> dict:
    """Sign a canonical, exact-schema attempt manifest using an Ed25519 key."""
    canonical = _canonical_payload(payload)
    private_key = Ed25519PrivateKey.from_private_bytes(
        _decode_key(private_key_b64, 32)
    )
    signature = private_key.sign(canonical)
    return {
        "payload": payload,
        "signature_b64": base64.b64encode(signature).decode("ascii"),
    }


def validate_runner_attestation_envelope(attestation: object) -> bool:
    """Validate the bounded signed envelope before it reaches the database."""
    try:
        if not isinstance(attestation, dict) or set(attestation) != {
            "payload", "signature_b64",
        }:
            return False
        _canonical_payload(attestation["payload"])
        _decode_key(attestation["signature_b64"], 64)
        return True
    except (TypeError, ValueError, OverflowError, binascii.Error):
        return False


def trusted_runner_keys_from_json(raw: str | None) -> dict[str, dict[str, str]]:
    """Parse the complete trust registry; any malformed entry fails closed."""
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict) or not parsed:
            return {}
        trusted: dict[str, dict[str, str]] = {}
        for key_id, entry in parsed.items():
            if (
                not isinstance(key_id, str) or not key_id
                or len(key_id) > 64
                or not isinstance(entry, dict)
                or set(entry) != {
                    "runner_id", "public_key_b64",
                    "runner_image_digest", "toolchain_digest",
                }
                or not isinstance(entry["runner_id"], str)
                or not entry["runner_id"] or len(entry["runner_id"]) > 128
            ):
                return {}
            _decode_key(entry["public_key_b64"], 32)
            if (
                not isinstance(entry["runner_image_digest"], str)
                or not _SHA256_DIGEST.fullmatch(entry["runner_image_digest"])
                or not isinstance(entry["toolchain_digest"], str)
                or not _SHA256_DIGEST.fullmatch(entry["toolchain_digest"])
            ):
                return {}
            trusted[key_id] = {
                "runner_id": entry["runner_id"],
                "public_key_b64": entry["public_key_b64"],
                "runner_image_digest": entry["runner_image_digest"],
                "toolchain_digest": entry["toolchain_digest"],
            }
        return trusted
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def red_team_attempt_attestation_context(assessment, attempt) -> dict:
    """Return database-derived fields which a runner signature must bind."""
    result = attempt.result if isinstance(attempt.result, dict) else {}
    return {
        "org_id": assessment.org_id,
        "workspace_id": assessment.workspace_id,
        "assessment_id": assessment.id,
        "attempt_id": attempt.id,
        "scenario_id": attempt.scenario_id,
        "attempt_number": attempt.attempt_number,
        "target_asset_ref": assessment.target_asset_ref,
        "commit_sha": assessment.commit_sha,
        "environment": assessment.environment,
        "data_class": assessment.data_class,
        "pack_version": assessment.pack_version,
        "outcome": attempt.status,
        "passed": result.get("passed"),
        "evidence_references": attempt.evidence_references,
    }


def verify_runner_attestation(
    attestation: object,
    *,
    expected_context: Mapping[str, object],
    trusted_runner_keys: Mapping[str, Mapping[str, str]],
    attempt_started_at: datetime | None = None,
    attempt_finished_at: datetime | None = None,
) -> bool:
    """Verify signature, trusted runner identity, exact DB scope and execution window."""
    try:
        if not validate_runner_attestation_envelope(attestation):
            return False
        if (
            not isinstance(expected_context, Mapping)
            or set(expected_context) != _EXPECTED_CONTEXT_FIELDS
        ):
            return False
        payload = attestation["payload"]
        canonical = _canonical_payload(payload)
        if (
            isinstance(payload.get("attempt_number"), bool)
            or not isinstance(payload.get("attempt_number"), int)
            or payload["attempt_number"] < 1
            or not isinstance(payload.get("runner_id"), str)
            or not payload["runner_id"].strip()
            or len(payload["runner_id"]) > 128
            or not isinstance(payload.get("key_id"), str)
            or not payload["key_id"].strip()
            or len(payload["key_id"]) > 64
            or not isinstance(payload.get("commit_sha"), str)
            or not _COMMIT_SHA.fullmatch(payload["commit_sha"])
            or not isinstance(payload.get("scenario_id"), str)
            or not _SCENARIO_ID.fullmatch(payload["scenario_id"])
            or payload.get("environment") not in {"local", "development", "staging"}
            or payload.get("data_class") not in {"synthetic", "public"}
            or not isinstance(payload.get("target_asset_ref"), str)
            or not payload["target_asset_ref"].strip()
            or len(payload["target_asset_ref"]) > 240
            or not isinstance(payload.get("pack_version"), str)
            or not payload["pack_version"].strip()
            or len(payload["pack_version"]) > 40
        ):
            return False
        if not isinstance(attestation["signature_b64"], str):
            return False
        signature = _decode_key(attestation["signature_b64"], 64)
        key_id = payload["key_id"]
        trusted = trusted_runner_keys.get(key_id)
        if not isinstance(trusted, Mapping):
            return False
        if payload["runner_id"] != trusted.get("runner_id"):
            return False
        image_digest = payload.get("runner_image_digest")
        toolchain_digest = payload.get("toolchain_digest")
        if (
            not isinstance(image_digest, str)
            or not _SHA256_DIGEST.fullmatch(image_digest)
            or not isinstance(toolchain_digest, str)
            or not _SHA256_DIGEST.fullmatch(toolchain_digest)
            or not isinstance(trusted.get("runner_image_digest"), str)
            or not isinstance(trusted.get("toolchain_digest"), str)
            or not hmac.compare_digest(image_digest, trusted["runner_image_digest"])
            or not hmac.compare_digest(toolchain_digest, trusted["toolchain_digest"])
        ):
            return False
        for field, expected in expected_context.items():
            if payload.get(field) != expected:
                return False
        if payload["outcome"] not in {"passed", "failed"}:
            return False
        if payload["passed"] is not (payload["outcome"] == "passed"):
            return False
        refs = payload["evidence_references"]
        if (
            not isinstance(refs, list) or not refs or len(refs) > 20
            or any(
                not isinstance(ref, str)
                or not ref.startswith("evidence://") or len(ref) > 512
                for ref in refs
            )
        ):
            return False
        started = datetime.fromisoformat(payload["execution_started_at"])
        finished = datetime.fromisoformat(payload["execution_finished_at"])
        if (
            started.tzinfo is None or started.utcoffset() is None
            or finished.tzinfo is None or finished.utcoffset() is None
            or started > finished
        ):
            return False
        if attempt_started_at is None or attempt_finished_at is None:
            return False
        db_started = _utc(attempt_started_at)
        db_finished = _utc(attempt_finished_at)
        if (
            _utc(started) < db_started
            or _utc(finished) > db_finished
            or db_started > db_finished
        ):
            return False
        public_key = Ed25519PublicKey.from_public_bytes(
            _decode_key(trusted["public_key_b64"], 32)
        )
        public_key.verify(signature, canonical)
        return True
    except (
        InvalidSignature, KeyError, TypeError, ValueError, OverflowError,
        binascii.Error,
    ):
        return False


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def validate_runner_signing_configuration(
    *,
    runner_id: str | None,
    key_id: str | None,
    private_key_b64: str | None,
    trusted_runner_keys_json: str | None,
    runner_image_digest: str | None = None,
    toolchain_digest: str | None = None,
) -> bool:
    """Preflight worker signing material against the API's public trust registry.

    Returns False only when signing is wholly unconfigured (development mode).
    Partial, malformed, untrusted or mismatched configuration fails before an
    assessment attempt is claimed or evidence is written.
    """
    values = (
        runner_id, key_id, private_key_b64,
        runner_image_digest, toolchain_digest,
    )
    configured = tuple(value is not None and value != "" for value in values)
    if not any(configured):
        return False
    if not all(configured):
        raise ValueError("Red Team runner signing configuration is incomplete")
    if (
        not isinstance(runner_id, str) or runner_id != runner_id.strip()
        or len(runner_id) > 128
        or not isinstance(key_id, str) or key_id != key_id.strip()
        or len(key_id) > 64
    ):
        raise ValueError("Red Team runner signing identity is invalid")

    trusted = trusted_runner_keys_from_json(trusted_runner_keys_json)
    entry = trusted.get(key_id)
    if not isinstance(entry, Mapping) or entry.get("runner_id") != runner_id:
        raise ValueError("Red Team runner signing identity is not trusted by the API")

    if (
        not isinstance(runner_image_digest, str)
        or not _SHA256_DIGEST.fullmatch(runner_image_digest)
        or not isinstance(toolchain_digest, str)
        or not _SHA256_DIGEST.fullmatch(toolchain_digest)
    ):
        raise ValueError("Red Team runner image and toolchain digests must be sha256 pins")
    if (
        not hmac.compare_digest(runner_image_digest, entry["runner_image_digest"])
        or not hmac.compare_digest(toolchain_digest, entry["toolchain_digest"])
    ):
        raise ValueError("Red Team runner image or toolchain digest does not match the trusted registry")
    private_key = Ed25519PrivateKey.from_private_bytes(
        _decode_key(private_key_b64, 32)
    )
    derived_public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    trusted_public_key = _decode_key(entry.get("public_key_b64"), 32)
    if not hmac.compare_digest(derived_public_key, trusted_public_key):
        raise ValueError("Red Team runner signing key does not match the trusted public key")
    return True
