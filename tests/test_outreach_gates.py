import pytest

from app.outreach.gates import (
    OutboundEmailGateError,
    inspect_outbound_email,
    require_outbound_email,
)


def test_accepts_plain_text_email_with_matching_recipient_and_one_link():
    result = inspect_outbound_email(
        recipient="Asha@example.test",
        contact_email="asha@example.test",
        subject="A practical idea",
        body="I noticed your team is expanding. This short note explains the opportunity: https://example.test/case-study",
    )
    assert result == ()


def test_rejects_recipient_snapshot_mismatch():
    assert "recipient_mismatch" in inspect_outbound_email(
        recipient="wrong@example.test",
        contact_email="asha@example.test",
        subject="A practical idea",
        body="A sufficiently long plain-text message for the recipient.",
    )


def test_rejects_unrendered_merge_fields():
    assert "unrendered_template_token" in inspect_outbound_email(
        recipient="asha@example.test",
        contact_email="asha@example.test",
        subject="Hello {{first_name}}",
        body="A sufficiently long plain-text message for {{company_name}}.",
    )


def test_rejects_html_content():
    assert "html_content_not_allowed" in inspect_outbound_email(
        recipient="asha@example.test",
        contact_email="asha@example.test",
        subject="A practical idea",
        body="<p>A sufficiently long plain-text message.</p>",
    )


def test_rejects_more_than_one_link():
    assert "too_many_links" in inspect_outbound_email(
        recipient="asha@example.test",
        contact_email="asha@example.test",
        subject="A practical idea",
        body="Read https://example.test/one and https://example.test/two for details.",
    )


def test_rejects_known_low_quality_outreach_phrases():
    assert "disallowed_phrase" in inspect_outbound_email(
        recipient="asha@example.test",
        contact_email="asha@example.test",
        subject="A practical idea",
        body="I hope this finds you well. I have a concise idea to share.",
    )


def test_rejects_messages_over_the_word_limit():
    body = " ".join(["useful"] * 221)
    assert "word_limit_exceeded" in inspect_outbound_email(
        recipient="asha@example.test",
        contact_email="asha@example.test",
        subject="A practical idea",
        body=body,
    )


def test_rejects_invalid_addresses_and_empty_content():
    reasons = inspect_outbound_email(
        recipient="not-an-email",
        contact_email="asha@example.test",
        subject=" ",
        body=" ",
    )
    assert {"invalid_recipient", "empty_subject", "empty_body"} <= set(reasons)


def test_require_outbound_email_raises_only_safe_reason_codes():
    with pytest.raises(OutboundEmailGateError) as error:
        require_outbound_email(
            recipient="wrong@example.test",
            contact_email="asha@example.test",
            subject="Hello {{name}}",
            body="<p>bad</p>",
        )
    assert set(error.value.reason_codes) == {
        "recipient_mismatch", "unrendered_template_token", "html_content_not_allowed"
    }
    assert "wrong@example.test" not in str(error.value)
