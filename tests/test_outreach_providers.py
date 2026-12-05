import pytest

from app.outreach.providers import (
    EmailProviderNotConfigured,
    EmailSendRequest,
    EmailSendResult,
    UnconfiguredEmailProvider,
    validate_email_send_result,
)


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
