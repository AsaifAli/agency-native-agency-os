"""License-isolated Sellbird CSV intake.

This module parses the documented Sellbird prospect export format only. It does
not import Sellbird code, call Sellbird, create CRM records, establish consent,
or authorize outreach. Parsed candidates must pass the OS's own founder review,
provenance, suppression and consent workflows before any downstream use.
"""
from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import re
from urllib.parse import urlsplit

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 5_000
_REQUIRED_COLUMNS = {
    "email", "first_name", "last_name", "company_name", "title", "website",
    "email_status", "score", "source", "status",
}
_EMAIL = re.compile(r"^[^\s@]{1,64}@[^\s@.]{1,253}(?:\.[^\s@.]{1,63})+$")


class SellbirdImportError(ValueError):
    """A malformed or unsafe Sellbird export; message contains no row PII."""


def _safe_public_https_url(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise SellbirdImportError("Sellbird export contains an invalid source URL") from exc
    if (
        parsed.scheme != "https" or not host or parsed.username or parsed.password
        or port not in (None, 443) or parsed.query or parsed.fragment
    ):
        raise SellbirdImportError("Sellbird export contains a non-public HTTPS source URL")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".test")):
        raise SellbirdImportError("Sellbird export contains a non-public HTTPS source URL")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise SellbirdImportError("Sellbird export contains a non-public HTTPS source URL")
    return value[:500]


def parse_sellbird_csv(content: str | bytes) -> list[dict]:
    """Parse Sellbird's documented CSV export into quarantined OS candidates.

    Source scores and email-verification labels are untrusted third-party claims.
    Every row remains review-only, with unknown consent and outreach disabled.
    An opted-out source status is preserved as a suppression signal.
    """
    if isinstance(content, bytes):
        if len(content) > MAX_IMPORT_BYTES:
            raise SellbirdImportError("Sellbird export exceeds the size limit")
        try:
            content = content.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise SellbirdImportError("Sellbird export must be UTF-8") from exc
    elif not isinstance(content, str):
        raise SellbirdImportError("Sellbird export must be UTF-8 text")
    if len(content.encode("utf-8")) > MAX_IMPORT_BYTES or "\x00" in content:
        raise SellbirdImportError("Sellbird export is invalid or exceeds the size limit")

    try:
        reader = csv.DictReader(io.StringIO(content, newline=""))
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)) or not _REQUIRED_COLUMNS.issubset(set(headers)):
            raise SellbirdImportError("Sellbird export is missing required or has duplicate columns")
        rows = []
        seen_keys = set()
        for index, raw in enumerate(reader, start=1):
            if index > MAX_IMPORT_ROWS:
                raise SellbirdImportError("Sellbird export exceeds the row limit")
            if None in raw:
                raise SellbirdImportError("Sellbird export contains malformed rows")
            company = (raw.get("company_name") or "").strip()[:200]
            first = (raw.get("first_name") or "").strip()[:120]
            last = (raw.get("last_name") or "").strip()[:120]
            title = (raw.get("title") or "").strip()[:160]
            raw_email = (raw.get("email") or "").strip().lower()
            email = raw_email if _EMAIL.fullmatch(raw_email) else ""
            email_status = (raw.get("email_status") or "").strip().lower()
            if email_status not in {"", "verified", "risky", "guess", "invalid"}:
                email_status = "unknown"
            source_status = (raw.get("status") or "").strip().lower()[:40]
            if not company:
                raise SellbirdImportError("Sellbird export contains a row without a company")
            website = _safe_public_https_url(raw.get("website") or "")
            score_text = (raw.get("score") or "").strip()
            try:
                score = int(score_text) if score_text else 0
            except ValueError:
                score = 0
            score = max(0, min(100, score))
            identity_material = "\x1f".join((email, company.casefold(), first.casefold(), last.casefold()))
            external_key = "sellbird:" + hashlib.sha256(identity_material.encode("utf-8")).hexdigest()
            if external_key in seen_keys:
                raise SellbirdImportError("Sellbird export contains duplicate prospect identities")
            seen_keys.add(external_key)
            warnings = []
            if not email:
                warnings.append("invalid_or_missing_email")
            if email_status in {"risky", "guess", "invalid", "unknown", ""}:
                warnings.append("email_quality_not_verified_by_agency_os")
            if not website:
                warnings.append("missing_source_website")
            suppressed = source_status in {"opted_out", "suppressed", "do_not_contact"}
            rows.append({
                "company_name": company,
                "contact_name": " ".join(part for part in (first, last) if part),
                "email": email,
                "title": title,
                "source_url": website,
                "source": "sellbird_import",
                "external_key": external_key,
                "source_email_status": email_status or "unknown",
                "source_score": score,
                "source_status": source_status or "unknown",
                "suppression_signal": suppressed,
                "consent_status": "unknown",
                "requires_founder_review": True,
                "outreach_eligible": False,
                "warnings": warnings,
            })
    except csv.Error as exc:
        raise SellbirdImportError("Sellbird export contains malformed CSV") from exc
    if not rows:
        raise SellbirdImportError("Sellbird export contains no prospect rows")
    return rows
