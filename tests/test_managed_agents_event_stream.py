"""Contract tests for the optional Managed Agents SSE wake-up path."""
from types import SimpleNamespace

import httpx

from app.integrations.managed_agents import ManagedAgentsRuntime


def _runtime(*, enabled=True):
    sleeps = []
    config = SimpleNamespace(
        claude_managed_streaming_enabled=enabled,
        claude_managed_poll_interval_seconds=0.2,
    )
    runtime = ManagedAgentsRuntime(config=config, sleep=sleeps.append)
    return runtime, sleeps


def test_sse_complete_event_wakes_worker_without_persisting_provider_payload():
    body = b'data: {"id":"sevt_123","type":"session.status_running"}' + bytes((10, 10))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    runtime, sleeps = _runtime()

    with httpx.Client(transport=transport, base_url="https://api.anthropic.com") as client:
        assert runtime._wait_for_session_event(client, "sesn_123") is True

    assert sleeps == []


def test_sse_preview_delta_is_not_treated_as_durable_event():
    body = b'data: {"type":"event_delta","event":{"type":"agent.message"}}' + bytes((10, 10))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    runtime, sleeps = _runtime()

    with httpx.Client(transport=transport, base_url="https://api.anthropic.com") as client:
        assert runtime._wait_for_session_event(client, "sesn_123") is False

    assert sleeps == [0.2]


def test_sse_unavailable_endpoint_falls_back_to_polling():
    transport = httpx.MockTransport(lambda request: httpx.Response(404))
    runtime, sleeps = _runtime()

    with httpx.Client(transport=transport, base_url="https://api.anthropic.com") as client:
        assert runtime._wait_for_session_event(client, "sesn_123") is False

    assert sleeps == [0.2]


def test_sse_disabled_uses_existing_poll_interval_without_network_request():
    runtime, sleeps = _runtime(enabled=False)

    def reject_request(request):
        raise AssertionError("disabled SSE must not issue a provider request")

    transport = httpx.MockTransport(reject_request)
    with httpx.Client(transport=transport, base_url="https://api.anthropic.com") as client:
        assert runtime._wait_for_session_event(client, "sesn_123") is False

    assert sleeps == [0.2]
