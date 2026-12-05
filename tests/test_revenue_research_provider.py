import httpx
import pytest
from pydantic import ValidationError

from app.revenue_research_provider import (
    ENDPOINT, ResearchSourceUnavailable, fetch_public_research_source,
)
from app.tool_registry import get_tool, validate_tool_input, execute_tool


URL = "https://example.com/company/news"


def _response(request):
    assert str(request.url) == ENDPOINT
    assert request.headers["Authorization"] == "Bearer fc-test-key-123456789012345"
    body = __import__("json").loads(request.content)
    assert body["url"] == URL
    assert body["formats"] == ["markdown"]
    assert body["onlyMainContent"] is True
    assert body["timeout"] == 20_000
    assert "parsePDF" not in body
    return httpx.Response(200, json={
        "success": True,
        "data": {
            "markdown": "# Example\nPublic company research content.",
            "metadata": {"title": "Example Company", "sourceURL": URL},
        },
    })


def test_source_fetch_tool_is_registered_as_public_read_only_workspace_tool():
    spec = get_tool("revenue.lead.research.source.fetch")
    assert spec is not None
    assert spec.risk_level == "read_only"
    assert spec.allowed_data_classes == ("public",)
    assert spec.required_action == "research.execute"
    assert spec.minimum_scope == "workspace"
    assert spec.requires_approval is False


@pytest.mark.parametrize("url", [
    "http://example.com",
    "https://127.0.0.1/private",
    "https://localhost/admin",
    "https://user:pass@example.com/private",
    "https://example.com:8443/private",
    "https://example.com/path#fragment",
    "https://[invalid-ipv6/",
])
def test_source_fetch_rejects_non_public_or_ambiguous_urls(url):
    spec = get_tool("revenue.lead.research.source.fetch")
    with pytest.raises(ValidationError):
        validate_tool_input(spec, {"url": url})


def test_source_fetch_uses_fixed_provider_and_returns_sanitized_text():
    result = fetch_public_research_source(
        URL,
        api_key="fc-test-key-123456789012345",
        transport=httpx.MockTransport(_response),
    )
    assert result["source_url"] == URL
    assert result["title"] == "Example Company"
    assert "Public company research content" in result["content"]
    assert result["content_truncated"] is False


def test_source_fetch_rejects_cross_host_redirect_result():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={
        "success": True,
        "data": {
            "markdown": "untrusted content",
            "metadata": {"title": "redirect", "sourceURL": "https://attacker.example/"},
        },
    }))
    with pytest.raises(ResearchSourceUnavailable):
        fetch_public_research_source(URL, api_key="fc-test-key-123456789012345", transport=transport)


def test_source_fetch_fails_closed_without_provider_key(monkeypatch):
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    with pytest.raises(ResearchSourceUnavailable):
        fetch_public_research_source(URL)


def test_source_fetch_fails_closed_on_provider_rate_limit():
    transport = httpx.MockTransport(lambda request: httpx.Response(429))
    with pytest.raises(ResearchSourceUnavailable):
        fetch_public_research_source(
            URL, api_key="fc-test-key-123456789012345", transport=transport,
        )


def test_tool_execution_dispatches_to_source_adapter(monkeypatch):
    from app import revenue_research_provider

    monkeypatch.setattr(
        revenue_research_provider,
        "fetch_public_research_source",
        lambda url: {"source_url": url, "title": "Example", "content": "Safe", "content_truncated": False},
    )
    spec = get_tool("revenue.lead.research.source.fetch")
    payload = validate_tool_input(spec, {"url": URL})
    result = execute_tool(
        None, spec, payload,
        identity=type("Identity", (), {"org_id": "org", "workspace_id": "workspace", "id": "machine"})(),
        idempotency_key="research-source-test",
    )
    assert result["source_url"] == URL
