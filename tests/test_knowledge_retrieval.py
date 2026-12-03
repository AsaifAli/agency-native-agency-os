from datetime import datetime, timedelta, timezone
import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models import DataClass
from app.private_ops_models import KnowledgeItem
from app.knowledge_retrieval import retrieve_runtime_knowledge


def _item(**overrides):
    now = datetime.now(timezone.utc)
    values = {
        "id": str(uuid.uuid4()), "org_id": "org-a", "workspace_id": "ws-a",
        "client_id": None, "key": "agency.policy", "version": 1,
        "title": "Public policy", "content": "Use approved evidence and record assumptions.",
        "source_type": "policy", "source_reference": "founder-policy-v1",
        "classification": "public", "owner_user_id": "user-a",
        "effective_from": now - timedelta(days=1), "effective_until": None,
        "retention_policy": "standard", "retention_until": None, "status": "approved",
        "supersedes_id": None, "approved_by": "user-a", "approved_at": now,
        "created_by": "user-a", "created_at": now,
    }
    values.update(overrides)
    return KnowledgeItem(**values)


def _session():
    engine = sa.create_engine("sqlite://")
    KnowledgeItem.__table__.create(engine)
    return engine, Session(engine)


def test_runtime_memory_returns_only_approved_public_workspace_wide_current_items():
    engine, db = _session()
    try:
        db.add_all([
            _item(),
            _item(id="internal", key="internal.note", classification="internal"),
            _item(id="client", key="client.note", client_id="client-a"),
            _item(id="draft", key="draft.note", status="draft"),
            _item(id="expired", key="expired.note", effective_from=datetime.now(timezone.utc)-timedelta(days=2), effective_until=datetime.now(timezone.utc)-timedelta(days=1)),
            _item(id="other", key="other.note", workspace_id="ws-b"),
        ])
        db.commit()
        result = retrieve_runtime_knowledge(db, org_id="org-a", workspace_id="ws-a", data_class=DataClass.public)
        assert [item["key"] for item in result] == ["agency.policy"]
    finally:
        db.close()
        engine.dispose()


def test_runtime_memory_is_disabled_for_non_public_synthetic_execution_classes():
    engine, db = _session()
    try:
        db.add(_item())
        db.commit()
        assert retrieve_runtime_knowledge(
            db, org_id="org-a", workspace_id="ws-a", data_class=DataClass.commercial,
        ) == []
    finally:
        db.close()
        engine.dispose()


def test_runtime_memory_enforces_context_bounds():
    engine, db = _session()
    try:
        db.add_all([
            _item(id=f"item-{i}", key=f"key.{i}", title=f"Title {i}", content="x" * 500)
            for i in range(4)
        ])
        db.commit()
        result = retrieve_runtime_knowledge(
            db, org_id="org-a", workspace_id="ws-a", data_class=DataClass.synthetic,
            max_items=2, max_chars=700,
        )
        assert len(result) <= 2
        assert sum(len(item["title"]) + len(item["content"]) for item in result) <= 700
    finally:
        db.close()
        engine.dispose()
