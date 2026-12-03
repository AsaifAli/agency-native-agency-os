import httpx

from app.integrations.managed_agents import ManagedAgentsRuntime


def _config():
    return type("Config", (), {
        "anthropic_api_key": "test-key",
        "anthropic_api_version": "2026-10-21",
        "anthropic_managed_agents_beta": "managed-agents-2026-04-01",
        "anthropic_request_timeout_seconds": 5,
        "claude_managed_mcp_vault_id": "vlt_test",
    })()


def _runtime(handler):
    return ManagedAgentsRuntime(
        _config(),
        client_factory=lambda: httpx.Client(
            base_url="https://api.anthropic.com",
            transport=httpx.MockTransport(handler),
        ),
    )


def test_vault_cleanup_archives_exact_id_and_verifies_provider_state():
    state = {"archived_at": None}
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/v1/vaults/vlt_test/credentials":
            return httpx.Response(200, json={"data": [
                {"id": "cred_other", "archived_at": None},
                {"id": "cred_exact", "archived_at": state["archived_at"]},
            ]})
        if request.method == "POST" and request.url.path == "/v1/vaults/vlt_test/credentials/cred_exact/archive":
            state["archived_at"] = "2026-12-03T10:00:00Z"
            return httpx.Response(200, json={"id": "cred_exact"})
        return httpx.Response(404)

    _runtime(handler).archive_vault_credential("vlt_test", "cred_exact")

    assert calls == [
        ("GET", "/v1/vaults/vlt_test/credentials"),
        ("POST", "/v1/vaults/vlt_test/credentials/cred_exact/archive"),
        ("GET", "/v1/vaults/vlt_test/credentials"),
    ]


def test_vault_cleanup_is_idempotent_for_already_archived_credential():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/v1/vaults/vlt_test/credentials":
            return httpx.Response(200, json={"data": [
                {"id": "cred_exact", "archived_at": "2026-12-03T10:00:00Z"},
            ]})
        return httpx.Response(404)

    _runtime(handler).archive_vault_credential("vlt_test", "cred_exact")
    assert calls == [("GET", "/v1/vaults/vlt_test/credentials")]


def test_vault_cleanup_does_not_archive_when_exact_id_is_missing():
    from app.integrations.runtime import RuntimeManualReviewRequired
    import pytest

    def handler(request):
        if request.method == "GET" and request.url.path == "/v1/vaults/vlt_test/credentials":
            return httpx.Response(200, json={"data": [
                {"id": "cred_other", "archived_at": None},
            ]})
        return httpx.Response(404)

    with pytest.raises(RuntimeManualReviewRequired):
        _runtime(handler).archive_vault_credential("vlt_test", "cred_exact")
