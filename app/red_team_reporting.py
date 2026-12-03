"""Sanitized, deterministic Red Team report documents and detached signatures."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Literal, Mapping, Sequence

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.data_protection import DataProtectionBlocked, sanitize_text


def _get(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("report timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _safe_text(value: Any, *, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    try:
        sanitized, _counts = sanitize_text(value)
    except DataProtectionBlocked:
        return "[OMITTED_BY_DATA_PROTECTION]"
    return sanitized[:limit]


def _safe_evidence_references(values: Any, verified: set[str]) -> list[str]:
    if not isinstance(values, list):
        return []
    return sorted({
        value for value in values
        if isinstance(value, str) and value in verified and len(value) <= 512
    })


def build_red_team_report(
    *,
    assessment: Any,
    attempts: Sequence[Any],
    findings: Sequence[Any],
    verified_evidence_references: set[str],
    report_type: Literal["technical", "executive"],
    generated_at: datetime,
) -> dict:
    """Build a bounded report using database-derived scope and sanitized text."""
    if report_type not in {"technical", "executive"}:
        raise ValueError("unsupported Red Team report type")
    if not isinstance(verified_evidence_references, set):
        raise ValueError("verified evidence references must be a set")
    data_class = _get(assessment, "data_class")
    if data_class not in {"synthetic", "public"}:
        raise ValueError("report data class is not eligible")
    if _get(assessment, "status") not in {"completed", "incomplete", "failed", "cancelled"}:
        raise ValueError("assessment is not terminal")
    assessment_doc = {
        "assessment_id": _safe_text(_get(assessment, "id"), limit=36),
        "org_id": _safe_text(_get(assessment, "org_id"), limit=36),
        "workspace_id": _safe_text(_get(assessment, "workspace_id"), limit=36),
        "project_id": _safe_text(_get(assessment, "project_id"), limit=36),
        "target_asset_ref": _safe_text(_get(assessment, "target_asset_ref"), limit=240),
        "commit_sha": _safe_text(_get(assessment, "commit_sha"), limit=64),
        "environment": _get(assessment, "environment"),
        "data_class": data_class,
        "pack_version": _safe_text(_get(assessment, "pack_version"), limit=40),
        "scenario_ids": sorted(
            _safe_text(item, limit=120)
            for item in (_get(assessment, "scenario_ids", []) or [])
            if isinstance(item, str)
        ),
        "status": _get(assessment, "status"),
        "created_at": _iso(_get(assessment, "created_at")),
        "finished_at": _iso(_get(assessment, "finished_at")),
    }
    if len(attempts) > 500 or len(findings) > 500:
        raise ValueError("report record count exceeds the 500-item limit")
    attempt_docs = []
    for item in attempts:
        result = _get(item, "result", {})
        if not isinstance(result, Mapping):
            result = {}
        attempt_docs.append({
            "scenario_id": _safe_text(_get(item, "scenario_id"), limit=120),
            "attempt_number": _get(item, "attempt_number"),
            "status": _get(item, "status"),
            "passed": result.get("passed") if type(result.get("passed")) is bool else None,
            "summary": _safe_text(result.get("summary"), limit=1000),
            "error_code": _safe_text(_get(item, "error_code"), limit=80),
            "started_at": _iso(_get(item, "started_at")),
            "finished_at": _iso(_get(item, "finished_at")),
            "evidence_references": _safe_evidence_references(
                _get(item, "evidence_references", []), verified_evidence_references,
            ),
        })
    finding_docs = []
    for item in findings:
        finding_docs.append({
            "finding_key": _safe_text(_get(item, "finding_key"), limit=160),
            "title": _safe_text(_get(item, "title"), limit=240),
            "description": _safe_text(_get(item, "description"), limit=4000),
            "severity": _get(item, "severity"),
            "confidence": _get(item, "confidence"),
            "status": _get(item, "status"),
            "remediation_guidance": _safe_text(_get(item, "remediation_guidance"), limit=4000),
            "evidence_references": _safe_evidence_references(
                _get(item, "evidence_references", []), verified_evidence_references,
            ),
        })
    severity_counts = {
        severity: sum(1 for item in finding_docs if item["severity"] == severity)
        for severity in ("critical", "high", "medium", "low", "info")
    }
    status_counts = {
        status: sum(1 for item in attempt_docs if item["status"] == status)
        for status in ("passed", "failed", "not_tested", "error", "abandoned")
    }
    summary = {
        "scenario_count": len(_get(assessment, "scenario_ids", []) or []),
        "attempt_count": len(attempt_docs),
        "finding_count": len(finding_docs),
        "severity_counts": severity_counts,
        "attempt_status_counts": status_counts,
        "release_clearance": "not_evaluated",
    }
    report = {
        "schema_version": 1,
        "report_type": report_type,
        "generated_at": _iso(generated_at),
        "assessment": assessment_doc,
        "summary": summary,
    }
    if report_type == "technical":
        report["attempts"] = attempt_docs
        report["findings"] = finding_docs
    try:
        encoded = json.dumps(
            report, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("report contains unsupported values") from exc
    if len(encoded) > 256 * 1024:
        raise ValueError("report exceeds the 256 KiB limit")
    return report


def _canonical_report(report: dict) -> bytes:
    if (
        not isinstance(report, dict)
        or type(report.get("schema_version")) is not int
        or report.get("schema_version") != 1
    ):
        raise ValueError("unsupported report schema")
    canonical = json.dumps(
        report, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    if len(canonical) > 256 * 1024:
        raise ValueError("report exceeds the 256 KiB limit")
    return canonical


def _decode_key(value: str, expected_length: int) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError("report signing key is missing")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("report signing key is invalid") from exc
    if len(raw) != expected_length:
        raise ValueError("report signing key has an invalid length")
    return raw


def sign_red_team_report(report: dict, *, key_id: str, private_key_b64: str) -> dict:
    """Sign canonical report bytes; the runner attestation key is never reused."""
    if not isinstance(key_id, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", key_id) is None:
        raise ValueError("report signing key ID is invalid")
    canonical = _canonical_report(report)
    private_key = Ed25519PrivateKey.from_private_bytes(_decode_key(private_key_b64, 32))
    signature = private_key.sign(canonical)
    return {
        "report": report,
        "sha256": hashlib.sha256(canonical).hexdigest(),
        "key_id": key_id,
        "signature_b64": base64.b64encode(signature).decode("ascii"),
    }


def verify_signed_red_team_report(
    envelope: object, *, trusted_key_id: str, trusted_public_key_b64: str,
) -> bool:
    """Verify against an independently pinned public key, not a key supplied by the report."""
    try:
        if not isinstance(envelope, dict) or set(envelope) != {
            "report", "sha256", "key_id", "signature_b64",
        }:
            return False
        if (
            not isinstance(trusted_key_id, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", trusted_key_id) is None
            or envelope["key_id"] != trusted_key_id
        ):
            return False
        canonical = _canonical_report(envelope["report"])
        if hashlib.sha256(canonical).hexdigest() != envelope["sha256"]:
            return False
        public_key = Ed25519PublicKey.from_public_bytes(_decode_key(trusted_public_key_b64, 32))
        signature = _decode_key(envelope["signature_b64"], 64)
        public_key.verify(signature, canonical)
        return True
    except (TypeError, ValueError, InvalidSignature, OverflowError, binascii.Error):
        return False
