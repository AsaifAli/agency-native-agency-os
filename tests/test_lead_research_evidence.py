from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.tool_registry import get_tool, validate_tool_input, execute_tool


SOURCE = "https://example.com/news/series-a"


def _payload(**overrides):
    values = {
        "company_name": "Example Systems",
        "summary": "The company is expanding its engineering and operations footprint.",
        "source_references": [SOURCE],
        "fit_score": 82,
        "confidence_score": 88,
        "buying_signals": [],
        "signal_evidence": [{
            "signal_type": "hiring",
            "description": "Hiring three automation engineers",
            "source_url": SOURCE,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "confidence_score": 91,
            "evidence_excerpt": "The company careers page lists three automation engineering roles.",
        }],
        "risks": [],
    }
    values.update(overrides)
    return values


def test_research_capture_requires_every_signal_to_reference_a_supplied_source():
    spec = get_tool("revenue.lead.research.capture")
    payload = _payload(signal_evidence=[{
        "signal_type": "hiring",
        "description": "Hiring three automation engineers",
        "source_url": "https://example.com/careers",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "confidence_score": 91,
        "evidence_excerpt": "The company careers page lists three automation engineering roles.",
    }])
    with pytest.raises(ValidationError, match="must cite a source reference"):
        validate_tool_input(spec, payload)


@pytest.mark.parametrize("source", [
    "http://example.com/news",
    "https://127.0.0.1/private",
    "https://user:pass@example.com/news",
])
def test_research_capture_rejects_non_public_or_unsafe_signal_sources(source):
    spec = get_tool("revenue.lead.research.capture")
    payload = _payload()
    payload["signal_evidence"][0]["source_url"] = source
    with pytest.raises(ValidationError):
        validate_tool_input(spec, payload)


def test_research_capture_preserves_source_and_observation_evidence_in_founder_draft():
    class FakeDB:
        def add(self, row):
            self.row = row
        def flush(self):
            self.row.id = "draft-test-id"

    spec = get_tool("revenue.lead.research.capture")
    payload = validate_tool_input(spec, _payload(buying_signals=["Potential market expansion"]))
    db = FakeDB()
    result = execute_tool(
        db, spec, payload,
        identity=SimpleNamespace(org_id="org-1", workspace_id="workspace-1", id="machine-1"),
        idempotency_key="research-capture-test-001",
    )
    assert result == {"draft_id": "draft-test-id", "status": "pending_review"}
    assert db.row.status == "pending_review"
    # The agent-provided fit_score (82) is advisory; the OS computes the
    # stored score from current, source-linked evidence (hiring: 12 * 0.91).
    assert db.row.fit_score == 11
    assert "hiring: Hiring three automation engineers" in db.row.buying_signals[0]
    assert SOURCE in db.row.buying_signals[0]
    assert "confidence: 91/100" in db.row.buying_signals[0]
    assert db.row.buying_signals[1] == "Unverified agent hypothesis: Potential market expansion"


def test_research_capture_rejects_future_or_naive_signal_observation_times():
    spec = get_tool("revenue.lead.research.capture")
    for timestamp in ("2026-12-05T10:00:00", "2999-01-01T00:00:00+00:00"):
        payload = _payload()
        payload["signal_evidence"][0]["observed_at"] = timestamp
        with pytest.raises(ValidationError):
            validate_tool_input(spec, payload)
