"""Conservative workspace-scoped company identity matching for CRM deduplication."""
from __future__ import annotations

import re
import unicodedata

from sqlalchemy.orm import Session


_LEGAL_SUFFIXES = {
    "ag", "bv", "co", "company", "corp", "corporation", "gmbh", "inc",
    "incorporated", "limited", "llc", "llp", "ltd", "plc", "private", "pvt",
    "sarl", "sa",
}


def canonical_company_name(value: str) -> str:
    """Normalize spelling/punctuation and discard terminal legal-form suffixes.

    This deliberately does not use fuzzy matching: ambiguous names must reach a
    human rather than silently merge unrelated organizations.
    """
    if not isinstance(value, str):
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    normalized = "".join(
        char for char in unicodedata.normalize("NFKD", normalized)
        if not unicodedata.combining(char)
    )
    tokens = re.findall(r"[a-z0-9]+", normalized)
    while tokens and tokens[-1] in _LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def find_company_name_duplicate(
    db: Session,
    lead_model,
    *,
    org_id: str,
    workspace_id: str,
    company_name: str,
    exclude_id: str | None = None,
):
    """Return the earliest same-workspace canonical company match, if any.

    Callers must first lock the workspace row so concurrent writes serialize.
    Organization/workspace predicates are mandatory and are never inferred from
    the candidate record. Names shorter than three canonical characters are
    intentionally not matched to avoid high-collision false positives.
    """
    candidate = canonical_company_name(company_name)
    if len(candidate.replace(" ", "")) < 3:
        return None
    query = db.query(lead_model).filter(
        lead_model.org_id == org_id,
        lead_model.workspace_id == workspace_id,
    )
    if exclude_id:
        query = query.filter(lead_model.id != exclude_id)
    for lead in query.order_by(lead_model.created_at.asc(), lead_model.id.asc()).all():
        if canonical_company_name(lead.company_name) == candidate:
            return lead
    return None
