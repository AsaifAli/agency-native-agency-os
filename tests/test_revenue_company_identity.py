import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.domain_models import Lead
from app.revenue_company_identity import canonical_company_name, find_company_name_duplicate


@pytest.mark.parametrize(("raw", "expected"), [
    ("Acme, Inc.", "acme"),
    ("ACME Incorporated", "acme"),
    ("Acme Technologies Pvt. Ltd.", "acme technologies"),
    ("  Café & Co.  ", "cafe"),
    ("North-Star LLC", "north star"),
    ("株式会社 Example", "example"),
])
def test_company_identity_normalizes_case_unicode_punctuation_and_legal_suffixes(raw, expected):
    assert canonical_company_name(raw) == expected


def test_company_identity_does_not_remove_non_terminal_words_or_fuzzy_match():
    assert canonical_company_name("Limited Horizons") == "limited horizons"
    assert canonical_company_name("Acme Technologies") != canonical_company_name("Acme Technology")


def test_company_duplicate_lookup_is_workspace_and_organization_scoped():
    engine = create_engine("sqlite://")
    Lead.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    try:
        session.add_all([
            Lead(org_id="org-a", workspace_id="ws-a", company_name="Acme Technologies Pvt Ltd", source="website", created_by="user-a"),
            Lead(org_id="org-a", workspace_id="ws-b", company_name="Northstar Systems Inc", source="referral", created_by="user-a"),
            Lead(org_id="org-b", workspace_id="ws-c", company_name="Globex Corporation", source="website", created_by="user-b"),
        ])
        session.commit()
        found = find_company_name_duplicate(
            session, Lead, org_id="org-a", workspace_id="ws-a",
            company_name="ACME Technologies, Inc.",
        )
        assert found is not None
        assert found.company_name == "Acme Technologies Pvt Ltd"
        assert find_company_name_duplicate(
            session, Lead, org_id="org-a", workspace_id="ws-a",
            company_name="Northstar Systems",
        ) is None
        assert find_company_name_duplicate(
            session, Lead, org_id="org-a", workspace_id="ws-a",
            company_name="Globex Corporation",
        ) is None
    finally:
        session.close()
        engine.dispose()


def test_company_duplicate_lookup_ignores_very_short_names():
    engine = create_engine("sqlite://")
    Lead.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    try:
        session.add(Lead(
            org_id="org-a", workspace_id="ws-a", company_name="AI Ltd",
            source="website", created_by="user-a",
        ))
        session.commit()
        assert find_company_name_duplicate(
            session, Lead, org_id="org-a", workspace_id="ws-a", company_name="AI",
        ) is None
    finally:
        session.close()
        engine.dispose()
