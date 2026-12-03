import httpx
import pytest

from app.integrations.managed_agents import ManagedAgentsRuntime
from app.integrations.runtime import RuntimeManualReviewRequired


def _runtime(handler):
    return ManagedAgentsRuntime(
        type("Config", (), {
            "anthropic_api_key": "test-key",
            "anthropic_api_version": "2026-10-21",
            "anthropic_managed_agents_beta": "managed-agents-2026-04-01",
            "anthropic_request_timeout_seconds": 5,
        })(),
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
        exact = "/v1/vaults/vlt_test/credentials/vcrd_exact"
        if request.method == "GET" and request.url.path == exact:
            return httpx.Response(200, json={
                "id": "vcrd_exact", "archived_at": state["archived_at"],
            })
        if request.method == "POST" and request.url.path == exact + "/archive":
            state["archived_at"] = "2026-12-03T10:00:00Z"
            return httpx.Response(200, json={
                "id": "vcrd_exact", "archived_at": state["archived_at"],
            })
        return httpx.Response(404)

    _runtime(handler).archive_vault_credential("vlt_test", "vcrd_exact")

    assert calls == [
        ("GET", "/v1/vaults/vlt_test/credentials/vcrd_exact"),
        ("POST", "/v1/vaults/vlt_test/credentials/vcrd_exact/archive"),
        ("GET", "/v1/vaults/vlt_test/credentials/vcrd_exact"),
    ]


def test_vault_cleanup_is_idempotent_for_already_archived_credential():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/v1/vaults/vlt_test/credentials/vcrd_exact":
            return httpx.Response(200, json={
                "id": "vcrd_exact", "archived_at": "2026-12-03T10:00:00Z",
            })
        return httpx.Response(404)

    _runtime(handler).archive_vault_credential("vlt_test", "vcrd_exact")
    assert calls == [("GET", "/v1/vaults/vlt_test/credentials/vcrd_exact")]


def test_vault_cleanup_rejects_provider_id_mismatch():
    def handler(request):
        return httpx.Response(200, json={
            "id": "vcrd_other", "archived_at": None,
        })

    with pytest.raises(RuntimeManualReviewRequired):
        _runtime(handler).archive_vault_credential("vlt_test", "vcrd_exact")


def test_vault_cleanup_rejects_unverified_archive_state():
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={
                "id": "vcrd_exact", "archived_at": None,
            })
        if request.method == "POST":
            return httpx.Response(200, json={"id": "vcrd_exact"})
        return httpx.Response(404)

    with pytest.raises(RuntimeManualReviewRequired, match="confirm archival"):
        _runtime(handler).archive_vault_credential("vlt_test", "vcrd_exact")
