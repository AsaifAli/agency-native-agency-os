"""Immutable, tenant-scoped evidence objects for governed Red Team attempts.

This module writes only bounded synthetic/public evidence through the existing
private object-storage protocol. It never selects a production provider and
never falls back to local or in-memory storage. The in-memory implementation
is test-only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from app.artifact_gateway import build_object_key
from app.data_protection import DataProtectionBlocked, protect_untrusted_payload
from app.artifact_storage import (
    ObjectNotFound, PrivateObjectStorage, StorageIntegrityError,
    validate_private_object_receipt,
)


_MAX_EVIDENCE_BYTES = 64 * 1024
_SCENARIO_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,119}$")
_REFERENCE = re.compile(r"^evidence://([a-f0-9-]{36})/([A-Za-z0-9_-]{1,342})/([a-f0-9]{64})/([1-9][0-9]{0,9})$")


class RedTeamEvidenceError(RuntimeError):
    """Evidence could not be stored or verified without weakening its guarantees."""


@dataclass(frozen=True)
class EvidenceIndexInspection:
    status: str
    error_code: str | None = None


def red_team_evidence_scope_sha256(
    *, org_id: str, workspace_id: str, assessment_id: str,
    attempt_id: str, scenario_id: str, data_class: str,
) -> str:
    """Hash the immutable tenant and attempt scope recorded in the evidence index."""
    values = (org_id, workspace_id, assessment_id, attempt_id, scenario_id, data_class)
    if any(not isinstance(value, str) or not value for value in values):
        raise RedTeamEvidenceError("evidence index scope is incomplete")
    if not _SCENARIO_ID.fullmatch(scenario_id) or data_class not in {"synthetic", "public"}:
        raise RedTeamEvidenceError("evidence index scope is invalid")
    try:
        for value in (org_id, workspace_id, assessment_id, attempt_id):
            if str(uuid.UUID(value)) != value:
                raise ValueError("non-canonical UUID")
    except (TypeError, ValueError) as exc:
        raise RedTeamEvidenceError("evidence index scope identifiers are invalid") from exc
    canonical = "\x1f".join(values).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def inspect_red_team_evidence_index_record(
    storage: PrivateObjectStorage,
    record: Mapping[str, Any],
) -> EvidenceIndexInspection:
    """Reconcile one durable index row against its exact private object version.

    Provider outages remain distinct from missing objects and integrity failures.
    The function returns only a status/error code and never returns evidence bytes.
    """
    required = {
        "org_id", "workspace_id", "assessment_id", "attempt_id", "scenario_id",
        "data_class", "artifact_id", "object_version_token", "sha256",
        "byte_size", "reference", "scope_sha256",
    }
    if not isinstance(record, Mapping) or not required.issubset(record.keys()):
        return EvidenceIndexInspection("unverified", "EVIDENCE_METADATA_INVALID")
    try:
        org_id = record["org_id"]
        workspace_id = record["workspace_id"]
        assessment_id = record["assessment_id"]
        attempt_id = record["attempt_id"]
        scenario_id = record["scenario_id"]
        data_class = record["data_class"]
        artifact_id = record["artifact_id"]
        version_token = record["object_version_token"]
        digest = record["sha256"]
        byte_size = record["byte_size"]
        reference = record["reference"]
        scope_digest = record["scope_sha256"]

        expected_scope_digest = red_team_evidence_scope_sha256(
            org_id=org_id, workspace_id=workspace_id,
            assessment_id=assessment_id, attempt_id=attempt_id,
            scenario_id=scenario_id, data_class=data_class,
        )
        if scope_digest != expected_scope_digest:
            raise ValueError("evidence scope digest mismatch")
        if not isinstance(artifact_id, str) or str(uuid.UUID(artifact_id)) != artifact_id:
            raise ValueError("artifact identifier is not canonical")
        object_version = _decode_object_version(version_token)
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("evidence digest is invalid")
        if (
            isinstance(byte_size, bool) or not isinstance(byte_size, int)
            or not 1 <= byte_size <= _MAX_EVIDENCE_BYTES
        ):
            raise ValueError("evidence byte size is invalid")
        if not isinstance(reference, str) or reference != (
            f"evidence://{artifact_id}/{version_token}/{digest}/{byte_size}"
        ):
            raise ValueError("evidence reference does not match index metadata")
        _validate_scope_ids(
            org_id=org_id, workspace_id=workspace_id,
            assessment_id=assessment_id, attempt_id=attempt_id,
        )
        expected_key = build_object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
        )
    except (TypeError, ValueError, RedTeamEvidenceError):
        return EvidenceIndexInspection("unverified", "EVIDENCE_METADATA_INVALID")

    try:
        head = storage.head_private(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id=artifact_id, object_version=object_version,
        )
        validate_private_object_receipt(
            head,
            expected_object_key=expected_key,
            expected_sha256=digest,
            expected_byte_size=byte_size,
        )
        content = storage.read_private(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id=artifact_id, object_version=object_version,
        )
    except ObjectNotFound:
        return EvidenceIndexInspection("missing", "EVIDENCE_NOT_FOUND")
    except StorageIntegrityError:
        return EvidenceIndexInspection("unverified", "EVIDENCE_INTEGRITY_MISMATCH")
    except Exception:
        return EvidenceIndexInspection("unverified", "EVIDENCE_PROVIDER_UNAVAILABLE")

    if (
        not isinstance(content, bytes)
        or len(content) != byte_size
        or hashlib.sha256(content).hexdigest() != digest
    ):
        return EvidenceIndexInspection("unverified", "EVIDENCE_INTEGRITY_MISMATCH")
    try:
        document = json.loads(content.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return EvidenceIndexInspection("unverified", "EVIDENCE_INTEGRITY_MISMATCH")
    if (
        not isinstance(document, dict)
        or set(document) != {
            "schema_version", "assessment_id", "attempt_id",
            "scenario_id", "data_class", "evidence",
        }
        or type(document.get("schema_version")) is not int
        or document["schema_version"] != 1
        or document["assessment_id"] != assessment_id
        or document["attempt_id"] != attempt_id
        or document["scenario_id"] != scenario_id
        or document["data_class"] != data_class
        or not isinstance(document["evidence"], dict)
    ):
        return EvidenceIndexInspection("unverified", "EVIDENCE_INTEGRITY_MISMATCH")
    return EvidenceIndexInspection("verified")


@dataclass(frozen=True)
class RedTeamEvidenceReceipt:
    artifact_id: str
    object_version: str
    sha256: str
    byte_size: int
    assessment_id: str
    attempt_id: str
    scenario_id: str
    data_class: str = "synthetic"

    @property
    def reference(self) -> str:
        return f"evidence://{self.artifact_id}/{_encode_object_version(self.object_version)}/{self.sha256}/{self.byte_size}"



def _encode_object_version(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise RedTeamEvidenceError("provider object version is invalid")
    try:
        encoded = base64.urlsafe_b64encode(value.encode("utf-8")).rstrip(b"=").decode("ascii")
    except (UnicodeError, ValueError) as exc:
        raise RedTeamEvidenceError("provider object version is invalid") from exc
    if not encoded or len(encoded) > 342:
        raise RedTeamEvidenceError("provider object version exceeds the reference limit")
    return encoded


def _decode_object_version(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,342}", value):
        raise RedTeamEvidenceError("encoded provider object version is invalid")
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (UnicodeError, ValueError) as exc:
        raise RedTeamEvidenceError("encoded provider object version is invalid") from exc
    if _encode_object_version(decoded) != value:
        raise RedTeamEvidenceError("encoded provider object version is not canonical")
    return decoded


def _validate_scope_ids(*, org_id: str, workspace_id: str, assessment_id: str, attempt_id: str) -> None:
    try:
        build_object_key(
            org_id=org_id,
            workspace_id=workspace_id,
            artifact_id=str(uuid.UUID(assessment_id)),
        )
        str(uuid.UUID(attempt_id))
    except (TypeError, ValueError) as exc:
        raise RedTeamEvidenceError("evidence scope identifiers are invalid") from exc


def _canonical_evidence_document(
    *, assessment_id: str, attempt_id: str, scenario_id: str,
    evidence: Mapping[str, Any],
    data_class: str,
) -> bytes:
    if not isinstance(scenario_id, str) or not _SCENARIO_ID.fullmatch(scenario_id):
        raise RedTeamEvidenceError("scenario identifier is invalid")
    if data_class not in {"synthetic", "public"}:
        raise RedTeamEvidenceError("evidence data class is not eligible")
    if not isinstance(evidence, Mapping) or not evidence:
        raise RedTeamEvidenceError("evidence must be a non-empty JSON object")
    try:
        document = json.dumps(
            {
                "schema_version": 1,
                "assessment_id": assessment_id,
                "attempt_id": attempt_id,
                "scenario_id": scenario_id,
                "data_class": data_class,
                "evidence": dict(evidence),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise RedTeamEvidenceError("evidence must contain only finite JSON values") from exc
    if not document or len(document) > _MAX_EVIDENCE_BYTES:
        raise RedTeamEvidenceError("evidence exceeds the 64 KiB storage limit")
    return document


def write_red_team_evidence(
    storage: PrivateObjectStorage,
    *,
    org_id: str,
    workspace_id: str,
    assessment_id: str,
    attempt_id: str,
    scenario_id: str,
    data_class: str,
    evidence: Mapping[str, Any],
) -> RedTeamEvidenceReceipt:
    """Persist one immutable evidence version and verify the exact bytes by read-back."""
    _validate_scope_ids(
        org_id=org_id, workspace_id=workspace_id,
        assessment_id=assessment_id, attempt_id=attempt_id,
    )
    if not isinstance(data_class, str) or data_class not in {"synthetic", "public"}:
        raise RedTeamEvidenceError("evidence data class is not eligible")
    if not isinstance(evidence, Mapping) or not evidence:
        raise RedTeamEvidenceError("evidence must be a non-empty JSON object")
    try:
        protected_evidence, _report = protect_untrusted_payload(dict(evidence))
    except DataProtectionBlocked:
        raise RedTeamEvidenceError("evidence was blocked by data protection") from None
    if not isinstance(protected_evidence, dict):
        raise RedTeamEvidenceError("data protection returned an invalid evidence document")
    content = _canonical_evidence_document(
        assessment_id=assessment_id,
        attempt_id=attempt_id,
        scenario_id=scenario_id,
        evidence=protected_evidence,
        data_class=data_class,
    )
    artifact_id = str(uuid.uuid4())
    digest = hashlib.sha256(content).hexdigest()
    expected_key = build_object_key(
        org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
    )
    provider_receipt = None
    try:
        provider_receipt = storage.put_private(
            org_id=org_id,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
            content=content,
            sha256=digest,
            byte_size=len(content),
        )
        validate_private_object_receipt(
            provider_receipt,
            expected_object_key=expected_key,
            expected_sha256=digest,
            expected_byte_size=len(content),
        )
        head = storage.head_private(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id=artifact_id,
            object_version=provider_receipt.object_version,
        )
        validate_private_object_receipt(
            head,
            expected_object_key=expected_key,
            expected_sha256=digest,
            expected_byte_size=len(content),
        )
        read_back = storage.read_private(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id=artifact_id,
            object_version=provider_receipt.object_version,
        )
        if (
            not isinstance(read_back, bytes)
            or len(read_back) != len(content)
            or hashlib.sha256(read_back).hexdigest() != digest
            or read_back != content
        ):
            raise RuntimeError("private evidence read-back failed integrity verification")
    except Exception as exc:
        object_version = getattr(provider_receipt, "object_version", None)
        if isinstance(object_version, str) and object_version:
            try:
                deleted = storage.delete_private(
                    org_id=org_id,
                    workspace_id=workspace_id,
                    artifact_id=artifact_id,
                    object_version=object_version,
                )
                if deleted is not True:
                    raise RuntimeError("provider did not confirm exact-version deletion")
            except Exception:
                # Never log provider response bodies or credentials. Durable
                # orphan reconciliation is still required for failed cleanup.
                logging.getLogger(__name__).warning(
                    "Uncommitted Red Team evidence requires orphan reconciliation: artifact_id=%s",
                    artifact_id,
                )
        raise RedTeamEvidenceError("private evidence storage failed integrity verification") from exc

    return RedTeamEvidenceReceipt(
        artifact_id=artifact_id,
        object_version=provider_receipt.object_version,
        sha256=digest,
        byte_size=len(content),
        assessment_id=assessment_id,
        attempt_id=attempt_id,
        scenario_id=scenario_id,
        data_class=data_class,
    )


def verify_red_team_evidence(
    storage: PrivateObjectStorage,
    *,
    org_id: str,
    workspace_id: str,
    receipt: RedTeamEvidenceReceipt,
) -> dict[str, Any]:
    """Verify tenant-bound exact-version evidence before returning its payload."""
    if not isinstance(receipt, RedTeamEvidenceReceipt):
        raise RedTeamEvidenceError("evidence receipt is invalid")
    _validate_scope_ids(
        org_id=org_id,
        workspace_id=workspace_id,
        assessment_id=receipt.assessment_id,
        attempt_id=receipt.attempt_id,
    )
    match = _REFERENCE.fullmatch(receipt.reference)
    if (
        match is None
        or match.group(1) != receipt.artifact_id
        or match.group(2) != _encode_object_version(receipt.object_version)
        or match.group(3) != receipt.sha256
        or match.group(4) != str(receipt.byte_size)
    ):
        raise RedTeamEvidenceError("evidence reference is invalid")
    expected_key = build_object_key(
        org_id=org_id, workspace_id=workspace_id, artifact_id=receipt.artifact_id,
    )
    try:
        head = storage.head_private(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id=receipt.artifact_id,
            object_version=receipt.object_version,
        )
        validate_private_object_receipt(
            head,
            expected_object_key=expected_key,
            expected_sha256=receipt.sha256,
            expected_byte_size=receipt.byte_size,
        )
        content = storage.read_private(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id=receipt.artifact_id,
            object_version=receipt.object_version,
        )
    except Exception as exc:
        raise RedTeamEvidenceError("evidence object is unavailable or outside this workspace") from exc

    if (
        not isinstance(content, bytes)
        or len(content) != receipt.byte_size
        or hashlib.sha256(content).hexdigest() != receipt.sha256
    ):
        raise RedTeamEvidenceError("evidence object failed integrity verification")
    try:
        document = json.loads(content.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RedTeamEvidenceError("evidence document is malformed") from exc
    if (
        not isinstance(document, dict)
        or set(document) != {"schema_version", "assessment_id", "attempt_id", "scenario_id", "data_class", "evidence"}
        or document["schema_version"] != 1
        or document["assessment_id"] != receipt.assessment_id
        or document["attempt_id"] != receipt.attempt_id
        or document["scenario_id"] != receipt.scenario_id
        or document["data_class"] != receipt.data_class
        or receipt.data_class not in {"synthetic", "public"}
        or not isinstance(document["evidence"], dict)
    ):
        raise RedTeamEvidenceError("evidence document scope does not match its receipt")
    return document["evidence"]


def verify_red_team_evidence_reference(
    storage: PrivateObjectStorage,
    *,
    org_id: str,
    workspace_id: str,
    assessment_id: str,
    attempt_id: str,
    scenario_id: str,
    data_class: str,
    reference: str,
) -> dict[str, Any]:
    """Resolve a persisted opaque handle and verify its exact version and digest."""
    match = _REFERENCE.fullmatch(reference) if isinstance(reference, str) else None
    if match is None:
        raise RedTeamEvidenceError("persisted evidence reference is malformed")
    if not isinstance(data_class, str) or data_class not in {"synthetic", "public"}:
        raise RedTeamEvidenceError("evidence data class is not eligible")
    artifact_id, encoded_version, digest, size_text = match.groups()
    object_version = _decode_object_version(encoded_version)
    _validate_scope_ids(
        org_id=org_id, workspace_id=workspace_id,
        assessment_id=assessment_id, attempt_id=attempt_id,
    )
    try:
        head = storage.head_private(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id=artifact_id, object_version=object_version,
        )
        expected_key = build_object_key(
            org_id=org_id, workspace_id=workspace_id, artifact_id=artifact_id,
        )
        validate_private_object_receipt(
            head,
            expected_object_key=expected_key,
            expected_sha256=digest,
            expected_byte_size=int(size_text),
        )
    except Exception as exc:
        raise RedTeamEvidenceError("persisted evidence reference is unavailable or unverified") from exc
    receipt = RedTeamEvidenceReceipt(
        artifact_id=artifact_id,
        object_version=object_version,
        sha256=digest,
        byte_size=int(size_text),
        assessment_id=assessment_id,
        attempt_id=attempt_id,
        scenario_id=scenario_id,
        data_class=data_class,
    )
    return verify_red_team_evidence(
        storage, org_id=org_id, workspace_id=workspace_id, receipt=receipt,
    )
