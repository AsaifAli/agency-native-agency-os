"""Fail-closed primitives for bounded artifact ingestion.

This module deliberately does not expose an upload API or choose a storage/scanner
provider. It validates bytes before any provider adapter is allowed to persist them.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Mapping


DEFAULT_MAX_ARTIFACT_BYTES = 20 * 1024 * 1024
_ALLOWED_TYPES = {
    "application/pdf": {".pdf"},
    "image/png": {".png"},
    "image/jpeg": {".jpg", ".jpeg"},
    "text/plain": {".txt"},
    "text/csv": {".csv"},
}
_SEGMENT = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class ArtifactValidationError(ValueError):
    """The artifact is unsafe, malformed, or cannot be verified."""


@dataclass(frozen=True)
class InspectedUpload:
    filename: str
    media_type: str
    byte_size: int
    sha256: str
    content: bytes


def _safe_filename(filename: str, media_type: str) -> str:
    if not isinstance(filename, str) or not filename or len(filename) > 255:
        raise ArtifactValidationError("filename is required and must be at most 255 characters")
    normalized = unicodedata.normalize("NFC", filename)
    if normalized in {".", ".."} or "/" in normalized or "\\" in normalized:
        raise ArtifactValidationError("filename must not contain path components")
    if any(unicodedata.category(char).startswith("C") for char in normalized):
        raise ArtifactValidationError("filename contains control or formatting characters")
    if normalized.startswith(".") or normalized.endswith(".") or normalized.strip() != normalized:
        raise ArtifactValidationError("filename is not a safe plain filename")
    suffix = "." + normalized.rsplit(".", 1)[-1].lower() if "." in normalized else ""
    if suffix not in _ALLOWED_TYPES[media_type]:
        raise ArtifactValidationError("filename extension does not match declared media type")
    return normalized


def _verify_signature(content: bytes, media_type: str) -> None:
    if media_type == "application/pdf":
        valid = content.startswith(b"%PDF-")
    elif media_type == "image/png":
        valid = content.startswith(b"\x89PNG\r\n\x1a\n") and len(content) >= 24 and content[12:16] == b"IHDR"
    elif media_type == "image/jpeg":
        valid = content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9")
    else:
        try:
            content.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ArtifactValidationError("text artifact must be valid UTF-8") from exc
        if b"\x00" in content:
            raise ArtifactValidationError("text artifact contains binary control bytes")
        valid = all(byte in (9, 10, 13) or byte >= 32 for byte in content)
    if not valid:
        raise ArtifactValidationError("file signature does not match declared media type")


def inspect_upload(
    *,
    chunks: Iterable[bytes],
    filename: str,
    declared_media_type: str,
    max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> InspectedUpload:
    """Read a bounded stream, validate its declared type against its bytes, and hash it."""
    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or max_bytes < 1
        or max_bytes > 100 * 1024 * 1024
    ):
        raise ValueError("max_bytes must be an integer between 1 byte and 100 MiB")
    if not isinstance(declared_media_type, str) or not declared_media_type.strip():
        raise ArtifactValidationError("declared media type is required")
    media_type = declared_media_type.split(";", 1)[0].strip().lower()
    if media_type not in _ALLOWED_TYPES:
        raise ArtifactValidationError("declared media type is not allowed")
    safe_name = _safe_filename(filename, media_type)
    buffer = bytearray()
    digest = hashlib.sha256()
    for chunk in chunks:
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise ArtifactValidationError("upload stream yielded a non-byte chunk")
        if not chunk:
            continue
        if len(buffer) + len(chunk) > max_bytes:
            raise ArtifactValidationError("artifact exceeds maximum size")
        buffer.extend(chunk)
        digest.update(chunk)
    if not buffer:
        raise ArtifactValidationError("artifact is empty")
    content = bytes(buffer)
    _verify_signature(content, media_type)
    return InspectedUpload(
        filename=safe_name,
        media_type=media_type,
        byte_size=len(content),
        sha256=digest.hexdigest(),
        content=content,
    )


def build_object_key(*, org_id: str, workspace_id: str, artifact_id: str) -> str:
    """Build a tenant-scoped opaque key; caller IDs must be server-generated identifiers."""
    for value in (org_id, workspace_id, artifact_id):
        if not isinstance(value, str) or not _SEGMENT.fullmatch(value):
            raise ValueError("object key identifiers must be safe opaque path segments")
    return f"{org_id}/{workspace_id}/{artifact_id}"


def require_clean_scan(result: Mapping[str, str] | None) -> tuple[str, str]:
    """Return scanner identity only for an explicit clean result; all other states fail closed."""
    if result is None:
        raise ArtifactValidationError("malware scanner is unavailable; upload remains quarantined")
    if not isinstance(result, Mapping) or set(result) != {"status", "scanner", "version"}:
        raise ArtifactValidationError("malware scanner returned an invalid result schema")
    if any(not isinstance(result[key], str) for key in ("status", "scanner", "version")):
        raise ArtifactValidationError("malware scanner returned invalid result fields")
    status = result["status"].strip().lower()
    scanner = result["scanner"].strip()
    version = result["version"].strip()
    if status != "clean" or not scanner or not version:
        raise ArtifactValidationError("artifact requires an explicit clean scan and scanner version")
    return scanner, version


def require_exact_clean_scan(
    result: Mapping[str, object] | None,
    *,
    expected_object_version: str,
    expected_sha256: str,
    expected_byte_size: int,
) -> tuple[str, str, str, str, int]:
    """Accept a clean verdict only for the exact stored object generation and bytes.

    This gate is intentionally stricter than require_clean_scan. A clean verdict
    without an object version, digest, and byte count cannot promote an artifact
    to available.
    """
    if (
        not isinstance(expected_object_version, str)
        or not expected_object_version.strip()
        or len(expected_object_version) > 256
    ):
        raise ValueError("expected_object_version must contain 1-256 characters")
    if (
        not isinstance(expected_sha256, str)
        or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256)
    ):
        raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")
    if (
        isinstance(expected_byte_size, bool)
        or not isinstance(expected_byte_size, int)
        or expected_byte_size <= 0
    ):
        raise ValueError("expected_byte_size must be a positive integer")
    required = {"status", "scanner", "version", "object_version", "sha256", "byte_size"}
    if not isinstance(result, Mapping) or set(result) != required:
        raise ArtifactValidationError("scanner returned an invalid exact-object evidence schema")
    scanner, scanner_version = require_clean_scan({
        "status": result["status"],
        "scanner": result["scanner"],
        "version": result["version"],
    })
    object_version = result["object_version"]
    digest = result["sha256"]
    byte_size = result["byte_size"]
    if (
        not isinstance(object_version, str)
        or object_version != expected_object_version
        or not isinstance(digest, str)
        or not re.fullmatch(r"[a-f0-9]{64}", digest)
        or digest != expected_sha256
        or isinstance(byte_size, bool)
        or not isinstance(byte_size, int)
        or byte_size != expected_byte_size
    ):
        raise ArtifactValidationError(
            "scanner evidence does not match the exact stored object version, digest, and size"
        )
    return scanner, scanner_version, object_version, digest, byte_size
