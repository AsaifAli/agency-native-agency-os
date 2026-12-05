import pytest

from app.integrations.sellbird_csv import (
    MAX_IMPORT_BYTES,
    SellbirdImportError,
    parse_sellbird_csv,
)


HEADER = (
    "email,first_name,last_name,company_name,title,website,linkedin_url,industry,"
    "personalization,email_status,score,seniority,source,status,created_at\n"
)


def row(**overrides):
    values = {
        "email": "Asha@Example.com",
        "first_name": "Asha",
        "last_name": "Rao",
        "company_name": "Example Systems",
        "title": "Operations Director",
        "website": "https://example.com/about",
        "linkedin_url": "",
        "industry": "Technology",
        "personalization": "Public company signal",
        "email_status": "verified",
        "score": "91",
        "seniority": "director",
        "source": "website",
        "status": "new",
        "created_at": "2026-12-01T00:00:00",
    }
    values.update(overrides)
    import csv
    import io
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=HEADER.strip().split(","))
    writer.writerow(values)
    return buffer.getvalue()


def test_sellbird_import_is_review_only_and_does_not_trust_email_verification():
    candidate = parse_sellbird_csv(HEADER + row())[0]
    assert candidate["email"] == "asha@example.com"
    assert candidate["source_email_status"] == "verified"
    assert candidate["consent_status"] == "unknown"
    assert candidate["requires_founder_review"] is True
    assert candidate["outreach_eligible"] is False
    assert candidate["source"] == "sellbird_import"


def test_sellbird_opt_out_is_preserved_as_suppression_signal():
    candidate = parse_sellbird_csv(HEADER + row(status="opted_out"))[0]
    assert candidate["suppression_signal"] is True
    assert candidate["outreach_eligible"] is False


def test_sellbird_import_rejects_missing_columns_and_duplicate_identities():
    with pytest.raises(SellbirdImportError):
        parse_sellbird_csv("email,company_name\na@example.com,Example\n")
    with pytest.raises(SellbirdImportError, match="duplicate"):
        parse_sellbird_csv(HEADER + row() + row())


@pytest.mark.parametrize("website", [
    "http://example.com", "https://127.0.0.1/private",
    "https://localhost/admin", "https://user:pass@example.com",
    "https://example.com:8443", "https://example.com/path?token=x",
])
def test_sellbird_import_rejects_non_public_or_ambiguous_source_urls(website):
    with pytest.raises(SellbirdImportError):
        parse_sellbird_csv(HEADER + row(website=website))


def test_sellbird_import_does_not_treat_bad_email_or_score_as_authoritative():
    candidate = parse_sellbird_csv(HEADER + row(email="not-an-email", score="9999"))[0]
    assert candidate["email"] == ""
    assert candidate["source_score"] == 100
    assert "invalid_or_missing_email" in candidate["warnings"]
    assert candidate["outreach_eligible"] is False


def test_sellbird_import_enforces_byte_limit_and_utf8():
    with pytest.raises(SellbirdImportError, match="size"):
        parse_sellbird_csv(b"x" * (MAX_IMPORT_BYTES + 1))
    with pytest.raises(SellbirdImportError, match="UTF-8"):
        parse_sellbird_csv(b"\xff\xfe")
