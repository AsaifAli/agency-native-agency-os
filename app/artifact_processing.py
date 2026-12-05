"""Provider-neutral, exact-version artifact operation execution.

The worker registers these operations only when a private storage adapter is
explicitly injected. Production scan execution additionally requires a reviewed
malware-scanner adapter. No provider is constructed or enabled by this module.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Mapping, Protocol

from app.artifact_content_inspection import inspect_artifact_content, ArtifactContentInspection
from app.artifact_storage import (
    ObjectNotFound,
    PrivateObjectReceipt,
    PrivateObjectStorage,
    StorageIntegrityError,
    validate_private_object_receipt,
)


class ArtifactProcessingError(RuntimeError):
    """An artifact operation could not be completed safely."""


class ArtifactScanner(Protocol):
    def scan(
        self, *, content: bytes, object_version: str,
        sha256: str, byte_size: int,
    ) -> Mapping[str, object]: ...


class ArtifactLifecycleRepository(Protocol):
    """Database capability boundary for committing completed external effects."""

    def mark_scan_result(
        self, context, evidence: Mapping[str, object],
    ) -> None: ...

    def mark_deleted(self, context, object_version: str) -> None: ...


@dataclass(frozen=True)
class ArtifactProcessingResult:
    outcome: str
    object_version: str


def _expected_object_key(context) -> str:
    from app.artifact_gateway import build_object_key

    try:
        return build_object_key(
            org_id=context.org_id,
            workspace_id=context.workspace_id,
            artifact_id=context.artifact_id,
        )
    except (AttributeError, TypeError, ValueError):
        raise ArtifactProcessingError("artifact tenant scope is invalid") from None


def _validate_context(context, *, operation: str) -> tuple[str, str, int]:
    legal_hold = getattr(context, "legal_hold", None)
    if (
        getattr(context, "operation", None) != operation
        or getattr(context, "artifact_status", None)
        != {"scan": "scanning", "delete": "deleting"}[operation]
        or not isinstance(legal_hold, bool)
        or (operation == "delete" and legal_hold)
    ):
        if operation == "delete" and legal_hold is True:
            raise ArtifactProcessingError("artifact is protected by legal hold")
        raise ArtifactProcessingError("artifact operation context is stale or invalid")

    object_version = getattr(context, "object_version", None)
    digest = getattr(context, "sha256", None)
    byte_size = getattr(context, "byte_size", None)
    if (
        not isinstance(object_version, str)
        or not object_version
        or len(object_version) > 256
        or any(ord(char) < 32 or ord(char) == 127 for char in object_version)
        or not isinstance(digest, str)
        or re.fullmatch(r"[a-f0-9]{64}", digest) is None
        or isinstance(byte_size, bool)
        or not isinstance(byte_size, int)
        or byte_size <= 0
    ):
        raise ArtifactProcessingError("artifact operation lacks exact object integrity metadata")
    if getattr(context, "object_key", None) != _expected_object_key(context):
        raise ArtifactProcessingError("artifact object key is not tenant-canonical")
    return object_version, digest, byte_size


def _verified_head(
    storage: PrivateObjectStorage, context, *, object_version: str,
    digest: str, byte_size: int,
) -> PrivateObjectReceipt:
    receipt = storage.head_private(
        org_id=context.org_id,
        workspace_id=context.workspace_id,
        artifact_id=context.artifact_id,
        object_version=object_version,
    )
    try:
        return validate_private_object_receipt(
            receipt,
            expected_object_key=_expected_object_key(context),
            expected_sha256=digest,
            expected_byte_size=byte_size,
        )
    except (StorageIntegrityError, ValueError):
        raise ArtifactProcessingError(
            "private storage metadata does not match the exact artifact version"
        ) from None


def _validate_scanner_evidence(
    result: Mapping[str, object] | None, *,
    object_version: str, digest: str, byte_size: int,
) -> dict[str, object]:
    required = {
        "status", "scanner", "version", "object_version", "sha256", "byte_size",
    }
    if not isinstance(result, Mapping) or set(result) != required:
        raise ArtifactProcessingError("malware scanner returned an invalid evidence schema")
    status = result.get("status")
    scanner = result.get("scanner")
    scanner_version = result.get("version")
    if not isinstance(status, str) or status not in {"clean", "infected"}:
        raise ArtifactProcessingError("malware scanner is unavailable or returned an uncertain verdict")
    if (
        not isinstance(scanner, str) or not scanner.strip() or len(scanner) > 100
        or any(ord(char) < 32 or ord(char) == 127 for char in scanner)
        or not isinstance(scanner_version, str) or not scanner_version.strip()
        or len(scanner_version) > 100
        or any(ord(char) < 32 or ord(char) == 127 for char in scanner_version)
        or result.get("object_version") != object_version
        or result.get("sha256") != digest
        or isinstance(result.get("byte_size"), bool)
        or not isinstance(result.get("byte_size"), int)
        or result.get("byte_size") != byte_size
    ):
        raise ArtifactProcessingError(
            "malware scanner evidence does not match the exact stored object version, digest, and size"
        )
    return {
        "status": status,
        "scanner": scanner.strip(),
        "version": scanner_version.strip(),
        "object_version": object_version,
        "sha256": digest,
        "byte_size": byte_size,
    }


def _process_scan(context, *, storage, scanner, repository) -> ArtifactProcessingResult:
    if scanner is None:
        raise ArtifactProcessingError("malware scanner is not configured")
    object_version, digest, byte_size = _validate_context(context, operation="scan")
    max_scan_bytes = getattr(scanner, "max_bytes", None)
    if isinstance(max_scan_bytes, int) and not isinstance(max_scan_bytes, bool) and byte_size > max_scan_bytes:
        raise ArtifactProcessingError("artifact exceeds the configured malware scanner size limit")
    _verified_head(
        storage, context, object_version=object_version,
        digest=digest, byte_size=byte_size,
    )
    try:
        content = storage.read_private(
            org_id=context.org_id,
            workspace_id=context.workspace_id,
            artifact_id=context.artifact_id,
            object_version=object_version,
        )
    except Exception:
        raise ArtifactProcessingError("private artifact bytes could not be read") from None
    if (
        not isinstance(content, bytes)
        or len(content) != byte_size
        or hashlib.sha256(content).hexdigest() != digest
    ):
        raise ArtifactProcessingError("stored object bytes do not match the artifact digest and size")

    try:
        raw_evidence = scanner.scan(
            content=content,
            object_version=object_version,
            sha256=digest,
            byte_size=byte_size,
        )
    except Exception:
        raise ArtifactProcessingError("malware scanner execution failed") from None
    evidence = _validate_scanner_evidence(
        raw_evidence,
        object_version=object_version,
        digest=digest,
        byte_size=byte_size,
    )
    if evidence["status"] == "clean":
        inspection = inspect_artifact_content(content=content, media_type=context.media_type)
    else:
        inspection = ArtifactContentInspection(
            status="blocked", extracted_text=None, extracted_text_sha256=None,
            redaction_counts={}, parser="none", parser_version="none",
        )
    evidence.update({
        "content_inspection_status": inspection.status,
        "extracted_text": inspection.extracted_text,
        "extracted_text_sha256": inspection.extracted_text_sha256,
        "redaction_counts": inspection.redaction_counts,
        "content_parser": inspection.parser,
        "content_parser_version": inspection.parser_version,
    })
    repository.mark_scan_result(context, evidence)
    return ArtifactProcessingResult(
        outcome="available" if evidence["status"] == "clean" else "rejected",
        object_version=object_version,
    )


def _process_delete(context, *, storage, repository) -> ArtifactProcessingResult:
    object_version, digest, byte_size = _validate_context(context, operation="delete")
    try:
        _verified_head(
            storage, context, object_version=object_version,
            digest=digest, byte_size=byte_size,
        )
    except ObjectNotFound:
        # A prior attempt may have deleted the exact version and crashed before
        # committing the database receipt. Absence is the idempotent success case.
        repository.mark_deleted(context, object_version)
        return ArtifactProcessingResult("deleted", object_version)

    try:
        deleted = storage.delete_private(
            org_id=context.org_id,
            workspace_id=context.workspace_id,
            artifact_id=context.artifact_id,
            object_version=object_version,
        )
    except ObjectNotFound:
        deleted = True
    except Exception:
        raise ArtifactProcessingError("private artifact deletion could not be confirmed") from None
    if deleted is not True:
        raise ArtifactProcessingError("private storage did not confirm exact-version deletion")

    try:
        storage.head_private(
            org_id=context.org_id,
            workspace_id=context.workspace_id,
            artifact_id=context.artifact_id,
            object_version=object_version,
        )
    except ObjectNotFound:
        pass
    except Exception:
        raise ArtifactProcessingError("private artifact absence could not be verified") from None
    else:
        raise ArtifactProcessingError("private artifact version remains present after deletion")

    repository.mark_deleted(context, object_version)
    return ArtifactProcessingResult("deleted", object_version)


def process_artifact_operation(
    context, *, storage: PrivateObjectStorage,
    scanner: ArtifactScanner | None,
    repository: ArtifactLifecycleRepository,
) -> ArtifactProcessingResult:
    """Run one already lease-authorized operation outside its DB transaction.

    Store operations intentionally fail until a bounded streaming upload
    transport exists; accepting a buffered byte payload here would violate the
    quarantine contract.
    """
    operation = getattr(context, "operation", None)
    if operation == "scan":
        return _process_scan(
            context, storage=storage, scanner=scanner, repository=repository,
        )
    if operation == "delete":
        return _process_delete(context, storage=storage, repository=repository)
    if operation == "store":
        raise ArtifactProcessingError(
            "store operation requires the bounded streaming upload transport"
        )
    raise ArtifactProcessingError("unsupported artifact operation")
