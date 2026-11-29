import hashlib
import hmac
import json
from contextlib import contextmanager

import pytest

from app.integrations.n8n_webhook import build_minimized_envelope, create_n8n_webhook_handler, validate_webhook_url
from app.outbox_service import OutboxMessage


def message(**overrides):
    values = {
        "id": "event-123", "org_id": "org-1", "workspace_id": "workspace-1",
        "event_type": "revenue.website_lead_received", "schema_version": 1,
        "aggregate_type": "lead", "aggregate_id": "lead-1",
        "idempotency_key": "website-lead:submission_1234567890",
        "payload": {
            "lead_id": "lead-1", "source": "agency_website",
            "submission_id": "submission_1234567890",
            "email": "private@example.com", "enquiry": "must never be forwarded",
        }, "attempts": 1,
    }
    values.update(overrides)
    return OutboxMessage(**values)


def test_envelope_forwards_only_allowlisted_minimized_fields():
    envelope = build_minimized_envelope(message())
    assert envelope["payload"] == {
        "lead_id": "lead-1", "source": "agency_website",
        "submission_id": "submission_1234567890",
    }
    assert "email" not in json.dumps(envelope)
    assert "enquiry" not in json.dumps(envelope)


@pytest.mark.parametrize("changes", [
    {"event_type": "other.event"}, {"schema_version": 2},
    {"aggregate_type": "contact"}, {"workspace_id": None},
    {"aggregate_id": "different-lead"}, {"idempotency_key": "wrong-key"},
    {"payload": {"lead_id": "lead-1", "source": "other", "submission_id": "submission_1234567890"}},
])
def test_envelope_rejects_unsupported_or_mismatched_events(changes):
    with pytest.raises(ValueError):
        build_minimized_envelope(OutboxMessage(**(message().__dict__ | changes)))


@pytest.mark.parametrize("url", [
    "http://hooks.example.com/webhook", "https://localhost/webhook",
    "https://service.local/webhook", "https://127.0.0.1/webhook",
    "https://10.0.0.2/webhook", "https://user:pass@hooks.example.com/webhook",
    "https://hooks.example.com/webhook?token=x", "https://hooks.example.com:8443/webhook",
])
def test_webhook_destination_rejects_unsafe_urls(url):
    with pytest.raises(ValueError):
        validate_webhook_url(url)


def test_handler_signs_canonical_minimized_body_and_disables_redirects():
    captured = {}
    class Response:
        status_code = 202
    class Client:
        def __init__(self, **kwargs): captured["client"] = kwargs
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        @contextmanager
        def stream(self, method, url, *, content, headers):
            captured.update(method=method, url=url, body=content, headers=headers)
            yield Response()

    handler = create_n8n_webhook_handler(
        url="https://hooks.example.com/webhook/test", secret="s" * 40,
        key_id="agency-key-1", timeout_seconds=3,
        client_factory=Client, clock=lambda: 1700000000,
    )
    handler(message())
    expected = hmac.new(("s" * 40).encode(), b"1700000000." + captured["body"], hashlib.sha256).hexdigest()
    assert captured["method"] == "POST"
    assert captured["headers"]["X-AgencyOS-Signature"] == expected
    assert captured["headers"]["X-AgencyOS-Timestamp"] == "1700000000"
    assert captured["headers"]["Idempotency-Key"] == message().idempotency_key
    assert captured["client"] == {"timeout": 3, "follow_redirects": False, "trust_env": False}
    assert b"private@example.com" not in captured["body"]
    assert b"must never be forwarded" not in captured["body"]


def test_handler_fails_on_non_2xx_without_exposing_response_body():
    class Response:
        status_code = 503
        text = "secret response"
    class Client:
        def __init__(self, **_kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        @contextmanager
        def stream(self, *_args, **_kwargs): yield Response()
    handler = create_n8n_webhook_handler(
        url="https://hooks.example.com/webhook/test", secret="s" * 40,
        key_id="agency-key", client_factory=Client,
    )
    with pytest.raises(RuntimeError, match="HTTP 503") as error:
        handler(message())
    assert "secret response" not in str(error.value)


def test_handler_rejects_short_secret_and_invalid_key_id():
    with pytest.raises(ValueError):
        create_n8n_webhook_handler(url="https://hooks.example.com/webhook", secret="short", key_id="key")
    with pytest.raises(ValueError):
        create_n8n_webhook_handler(url="https://hooks.example.com/webhook", secret="s" * 40, key_id="invalid key")
