"""Bounded text extraction and Data Protection Gateway inspection.

Only UTF-8 plain text and CSV are extracted in this safe first pass. PDF and
image files remain downloadable after malware scanning but are explicitly
marked unsupported for model ingestion until isolated parsers/OCR are admitted.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from app.data_protection import DataProtectionBlocked, sanitize_text

MAX_EXTRACTED_TEXT_CHARS = 200_000
_SUPPORTED_TEXT_TYPES = frozenset({"text/plain", "text/csv"})


@dataclass(frozen=True)
class ArtifactContentInspection:
    status: str
    extracted_text: str | None
    extracted_text_sha256: str | None
    redaction_counts: dict[str, int]
    parser: str
    parser_version: str


def inspect_artifact_content(*, content: bytes, media_type: str) -> ArtifactContentInspection:
    """Extract and sanitize supported text without silently accepting partial data."""
    if not isinstance(content, bytes) or not content:
        return ArtifactContentInspection("failed", None, None, {}, "none", "none")
    if media_type not in _SUPPORTED_TEXT_TYPES:
        return ArtifactContentInspection("unsupported", None, None, {}, "none", "none")
    if len(content) > MAX_EXTRACTED_TEXT_CHARS * 4:
        return ArtifactContentInspection("failed", None, None, {}, "utf8-text", "1")
    try:
        raw_text = content.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        return ArtifactContentInspection("failed", None, None, {}, "utf8-text", "1")
    if "\x00" in raw_text or len(raw_text) > MAX_EXTRACTED_TEXT_CHARS:
        return ArtifactContentInspection("failed", None, None, {}, "utf8-text", "1")
    if not raw_text.strip():
        return ArtifactContentInspection("unsupported", None, None, {}, "utf8-text", "1")
    try:
        sanitized, redaction_counts = sanitize_text(raw_text)
    except DataProtectionBlocked:
        return ArtifactContentInspection("blocked", None, None, {}, "utf8-text", "1")
    if not sanitized.strip():
        return ArtifactContentInspection("unsupported", None, None, redaction_counts, "utf8-text", "1")
    return ArtifactContentInspection(
        status="inspected",
        extracted_text=sanitized,
        extracted_text_sha256=hashlib.sha256(sanitized.encode("utf-8")).hexdigest(),
        redaction_counts=redaction_counts,
        parser="utf8-text",
        parser_version="1",
    )
