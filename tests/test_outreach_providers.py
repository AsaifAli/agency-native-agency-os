import pytest

from app.outreach.providers import (
    EmailProviderNotConfigured,
    EmailSendRequest,
    EmailSendResult,
    UnconfiguredEmailProvider,
    validate_email_send_result,
)
from app.outreach.providers.base import MockEmailProvider


def _request():
    return EmailSendRequest(
        message_id="message-123",
        idempotency_key="agency-os-outreach-message-123",
        sender_name="Agency",
        sender_email="hello@example.test",
        recipient="prospect@example.test",
        subject="A relevant idea",
        text_body="A short, reviewed note.",
    )


def test_unconfigured_provider_fails_closed_without_claiming_success():
    with pytest.raises(EmailProviderNotConfigured, match="no message was sent"):
        UnconfiguredEmailProvider().send(_request())


def test_provider_result_requires_expected_adapter_and_stable_message_id():
    result = EmailSendResult(provider="example_mail", provider_message_id="msg_123")
    assert validate_email_send_result(result, expected_provider="example_mail") == result


@pytest.mark.parametrize("result,provider", [
    (EmailSendResult(provider="other", provider_message_id="msg_123"), "example_mail"),
    (EmailSendResult(provider="example_mail", provider_message_id="bad id"), "example_mail"),
    (EmailSendResult(provider="example_mail", provider_message_id="msg_123"), "Invalid Provider"),
    (None, "example_mail"),
])
def test_provider_result_rejects_mismatched_or_malformed_values(result, provider):
    with pytest.raises(ValueError, match="invalid result"):
        validate_email_send_result(result, expected_provider=provider)


def test_resend_adapter_uses_fixed_endpoint_and_stable_idempotency_key():
    import httpx
    import json
    from app.outreach.providers.resend import ResendEmailProvider
    seen = {}
    def respond(request):
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "re_message_123"})
    provider = ResendEmailProvider(api_key="re_" + "x" * 32, transport=httpx.MockTransport(respond))
    result = provider.send(_request())
    assert result == EmailSendResult(provider="resend", provider_message_id="re_message_123")
    assert seen["url"] == "https://api.resend.com/emails"
    assert seen["headers"]["idempotency-key"] == "agency-os-outreach-message-123"
    assert seen["payload"]["to"] == ["prospect@example.test"]


def test_resend_adapter_rejects_header_injection_and_bad_idempotency_key():
    from dataclasses import replace
    from app.outreach.providers.resend import ResendEmailProvider
    provider = ResendEmailProvider(api_key="re_" + "x" * 32)
    with pytest.raises(ValueError, match="header"):
        provider.send(replace(_request(), subject="subject\\r\\nBcc: attacker@example.test"))
    with pytest.raises(ValueError, match="idempotency"):
        provider.send(replace(_request(), idempotency_key="bad / key"))


def test_resend_adapter_distinguishes_permanent_and_transient_failures():
    import httpx
    from app.outreach.providers.resend import (
        EmailProviderRejected, EmailProviderTemporaryError, ResendEmailProvider,
    )
    permanent = ResendEmailProvider(api_key="re_" + "x" * 32, transport=httpx.MockTransport(lambda req: httpx.Response(422)))
    transient = ResendEmailProvider(api_key="re_" + "x" * 32, transport=httpx.MockTransport(lambda req: httpx.Response(503)))
    with pytest.raises(EmailProviderRejected):
        permanent.send(_request())
    with pytest.raises(EmailProviderTemporaryError):
        transient.send(_request())


def test_mock_email_provider_is_idempotent_and_never_claims_delivery():
    provider = MockEmailProvider()
    request = _request()
    first = provider.send(request)
    second = provider.send(request)

    assert first == second
    assert first.provider == "mock_email"
    assert first.provider_message_id.startswith("mock-email-")


def test_mock_email_provider_rejects_idempotency_key_reuse_with_different_payload():
    from dataclasses import replace

    provider = MockEmailProvider()
    provider.send(_request())
    with pytest.raises(ValueError, match="different message"):
        provider.send(replace(_request(), text_body="Changed content"))
