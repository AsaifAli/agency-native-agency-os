"""Bounded, workspace-scoped retrieval of founder-approved public knowledge."""
from datetime import datetime, timezone

from sqlalchemy import func

from app.data_protection import DataProtectionBlocked, sanitize_text
from app.models import DataClass
from app.private_ops_models import KnowledgeItem


def retrieve_runtime_knowledge(
    db, *, org_id: str, workspace_id: str, data_class: DataClass | str,
    max_items: int = 12, max_chars: int = 6000,
) -> list[dict[str, str | int]]:
    """Return only current, approved, public, workspace-wide knowledge."""
    class_value = getattr(data_class, "value", data_class)
    if class_value not in {"public", "synthetic"}:
        return []
    if not isinstance(org_id, str) or not org_id or not isinstance(workspace_id, str) or not workspace_id:
        return []
    if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= 20:
        raise ValueError("max_items must be between 1 and 20")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 256 <= max_chars <= 12000:
        raise ValueError("max_chars must be between 256 and 12000")

    now = datetime.now(timezone.utc)
    eligible = db.query(
        KnowledgeItem.key.label("key"),
        func.max(KnowledgeItem.version).label("version"),
    ).filter(
        KnowledgeItem.org_id == org_id,
        KnowledgeItem.workspace_id == workspace_id,
        KnowledgeItem.client_id.is_(None),
        KnowledgeItem.status == "approved",
        KnowledgeItem.classification == "public",
        KnowledgeItem.effective_from <= now,
        (KnowledgeItem.effective_until.is_(None) | (KnowledgeItem.effective_until >= now)),
        (KnowledgeItem.retention_until.is_(None) | (KnowledgeItem.retention_until >= now)),
    ).group_by(KnowledgeItem.key).subquery()

    rows = db.query(KnowledgeItem).join(
        eligible,
        (KnowledgeItem.key == eligible.c.key)
        & (KnowledgeItem.version == eligible.c.version),
    ).filter(
        KnowledgeItem.org_id == org_id,
        KnowledgeItem.workspace_id == workspace_id,
        KnowledgeItem.client_id.is_(None),
        KnowledgeItem.status == "approved",
        KnowledgeItem.classification == "public",
    ).order_by(KnowledgeItem.key.asc()).limit(max_items).all()

    results: list[dict[str, str | int]] = []
    used = 0
    for row in rows:
        try:
            content, _ = sanitize_text(row.content)
            title, _ = sanitize_text(row.title)
        except DataProtectionBlocked:
            continue
        if not content.strip() or not title.strip():
            continue
        rendered_size = len(title) + len(content)
        if rendered_size > max_chars - used:
            continue
        results.append({"key": row.key, "version": row.version, "title": title, "content": content})
        used += rendered_size
    return results
