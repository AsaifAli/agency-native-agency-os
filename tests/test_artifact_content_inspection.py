import hashlib

from app.artifact_content_inspection import inspect_artifact_content


def test_plain_text_is_extracted_and_pii_redacted_before_persistence():
    result = inspect_artifact_content(content=b"Contact alice@example.test at +1 415 555 0132", media_type="text/plain")
    assert result.status == "inspected"
    assert "alice@example.test" not in result.extracted_text
    assert "[REDACTED_EMAIL]" in result.extracted_text
    assert result.redaction_counts["EMAIL"] == 1
    assert result.extracted_text_sha256 == hashlib.sha256(result.extracted_text.encode("utf-8")).hexdigest()


def test_csv_content_uses_the_same_data_protection_gateway():
    result = inspect_artifact_content(content=b"name,email\nAlice,alice@example.test\n", media_type="text/csv")
    assert result.status == "inspected"
    assert "alice@example.test" not in result.extracted_text
    assert result.redaction_counts["EMAIL"] == 1


def test_pdf_and_image_content_are_explicitly_unsupported_for_model_ingestion():
    for media_type in ("application/pdf", "image/png", "image/jpeg"):
        result = inspect_artifact_content(content=b"opaque bytes", media_type=media_type)
        assert result.status == "unsupported"
        assert result.extracted_text is None
        assert result.extracted_text_sha256 is None


def test_secret_bearing_text_is_blocked_and_never_persisted():
    result = inspect_artifact_content(content=b"provider api_key=sk-ant-api03-abcdefghijklmnopqrstuvwxyz123456", media_type="text/plain")
    assert result.status == "blocked"
    assert result.extracted_text is None
    assert result.extracted_text_sha256 is None


def test_oversized_or_invalid_utf8_text_fails_closed():
    oversized = inspect_artifact_content(content=b"x" * 800_001, media_type="text/plain")
    invalid = inspect_artifact_content(content=b"\xff\xfe", media_type="text/plain")
    assert oversized.status == "failed"
    assert invalid.status == "failed"
    assert oversized.extracted_text is None
    assert invalid.extracted_text is None
