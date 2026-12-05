import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.config import settings
from app.tool_gateway import _persisted_tool_result
from app.tool_registry import (
    execute_tool, get_tool, managed_agent_custom_tool_definitions,
    validate_tool_input, validate_tool_output,
)


ARTIFACT_ID = "12345678-1234-1234-1234-123456789012"


class _Query:
    def __init__(self, artifact):
        self.artifact = artifact
        self.filters = {}

    def filter_by(self, **kwargs):
        self.filters.update(kwargs)
        return self

    def filter(self, *conditions):
        self.conditions = conditions
        return self

    def with_for_update(self):
        return self

    def one_or_none(self):
        if self.artifact is None:
            return None
        if any(getattr(self.artifact, key) != value for key, value in self.filters.items()):
            return None
        now = datetime.now(timezone.utc)
        if (
            self.artifact.content_inspected_at is None
            or self.artifact.content_inspected_at
            <= now - timedelta(days=settings.artifact_extracted_text_retention_days)
            or (
                self.artifact.retention_until is not None
                and self.artifact.retention_until <= now
            )
        ):
            return None
        return self.artifact


class _DB:
    def __init__(self, artifact):
        self.artifact = artifact
        self.query_model = None
        self.query_obj = None

    def query(self, model):
        self.query_model = model
        self.query_obj = _Query(self.artifact)
        return self.query_obj


def _artifact(**overrides):
    values = {
        "id": ARTIFACT_ID,
        "org_id": "org-1",
        "workspace_id": "workspace-1",
        "scope_type": "workspace",
        "scope_id": "workspace-1",
        "status": "available",
        "classification": "public",
        "content_inspection_status": "inspected",
        "extracted_text": "abcdefghij",
        "extracted_text_sha256": hashlib.sha256(b"abcdefghij").hexdigest(),
        "content_inspected_at": datetime.now(timezone.utc) - timedelta(days=2),
        "retention_until": None,
        "original_filename": "brief.txt",
        "media_type": "text/plain",
        "sha256": "a" * 64,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_workspace_artifact_read_returns_only_bounded_inspected_text_pages():
    spec = get_tool("workspace.artifact.read")
    assert spec is not None
    assert any(
        tool["name"] == "os_workspace_artifact_read"
        for tool in managed_agent_custom_tool_definitions()
    )
    assert spec.allowed_data_classes == ("synthetic", "public")
    assert spec.required_action == "artifact.read"
    payload = validate_tool_input(spec, {
        "artifact_id": ARTIFACT_ID,
        "offset": 2,
        "max_chars": 5,
    })
    db = _DB(_artifact())

    result = execute_tool(
        db,
        spec,
        payload,
        identity=SimpleNamespace(org_id="org-1", workspace_id="workspace-1"),
        session=SimpleNamespace(data_class="public"),
        idempotency_key="artifact-read-0001",
    )
    validated = validate_tool_output(spec, result)

    assert validated == {
        "artifact_id": ARTIFACT_ID,
        "filename": "brief.txt",
        "media_type": "text/plain",
        "source_sha256": "a" * 64,
        "content_sha256": hashlib.sha256(b"abcdefghij").hexdigest(),
        "content": "cdefg",
        "content_length": 10,
        "offset": 2,
        "next_offset": 7,
        "truncated": True,
    }
    assert db.query_obj.filters["scope_type"] == "workspace"
    assert db.query_obj.filters["scope_id"] == "workspace-1"
    assert db.query_obj.filters["classification"] == "public"
    assert len(db.query_obj.conditions) == 6


def test_workspace_artifact_read_fails_closed_for_unavailable_or_expired_content():
    spec = get_tool("workspace.artifact.read")
    payload = {"artifact_id": ARTIFACT_ID, "offset": 0, "max_chars": 12000}
    identity = SimpleNamespace(org_id="org-1", workspace_id="workspace-1")
    session = SimpleNamespace(data_class="public")

    with pytest.raises(LookupError):
        execute_tool(
            _DB(None), spec, payload, identity=identity, session=session,
            idempotency_key="artifact-read-0002",
        )
    expired = _artifact(
        content_inspected_at=datetime.now(timezone.utc) - timedelta(days=91),
    )
    with pytest.raises(LookupError):
        execute_tool(
            _DB(expired), spec, payload, identity=identity, session=session,
            idempotency_key="artifact-read-0003",
        )


def test_workspace_artifact_read_rejects_cross_workspace_and_ineligible_classification():
    spec = get_tool("workspace.artifact.read")
    payload = {"artifact_id": ARTIFACT_ID, "offset": 0, "max_chars": 12000}
    identity = SimpleNamespace(org_id="org-1", workspace_id="workspace-1")
    session = SimpleNamespace(data_class="public")

    for artifact in (
        _artifact(workspace_id="workspace-2", scope_id="workspace-2"),
        _artifact(classification="commercial"),
        _artifact(status="quarantined"),
        _artifact(content_inspection_status="unsupported"),
        _artifact(content_inspected_at=None),
        _artifact(retention_until=datetime.now(timezone.utc) - timedelta(days=1)),
    ):
        with pytest.raises(LookupError):
            execute_tool(
                _DB(artifact), spec, payload, identity=identity, session=session,
                idempotency_key="artifact-read-0004",
            )


def test_artifact_read_tool_rejects_noncanonical_ids_and_extra_fields():
    spec = get_tool("workspace.artifact.read")
    with pytest.raises(Exception):
        validate_tool_input(spec, {"artifact_id": "../other", "offset": 0})
    with pytest.raises(Exception):
        validate_tool_input(spec, {
            "artifact_id": ARTIFACT_ID,
            "offset": 0,
            "max_chars": 12000,
            "workspace_id": "workspace-2",
        })
    with pytest.raises(Exception):
        validate_tool_input(spec, {"artifact_id": ARTIFACT_ID, "offset": True})
    with pytest.raises(Exception):
        validate_tool_input(spec, {"artifact_id": ARTIFACT_ID, "max_chars": False})


def test_artifact_read_content_is_not_persisted_in_tool_invocation_result():
    spec = get_tool("workspace.artifact.read")
    safe_result = {
        "artifact_id": ARTIFACT_ID,
        "filename": "brief.txt",
        "media_type": "text/plain",
        "source_sha256": "a" * 64,
        "content_sha256": "b" * 64,
        "content": "sensitive extracted text",
        "content_length": 24,
        "offset": 0,
        "next_offset": None,
        "truncated": False,
    }

    persisted = _persisted_tool_result(spec, safe_result)

    assert "content" not in persisted
    assert "filename" not in persisted
    assert persisted["page_sha256"] == hashlib.sha256(
        b"sensitive extracted text"
    ).hexdigest()
    assert persisted["artifact_id"] == ARTIFACT_ID
    assert _persisted_tool_result(
        SimpleNamespace(key="workspace.knowledge.search"), {"items": []}
    ) == {"items": []}
