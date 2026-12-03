import pytest
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import Principal, get_principal
from app.db import Base, get_db, set_rls_context
from app.domain_routes import router
from app.models import EvaluationRun, FounderAuthority, Membership, Organization, Role, User, Workspace, WorkspaceGrant
from app.domain_models import Client, Lead, Project
import app.domain_models  # noqa: F401


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    db = TestingSession()
    user = User(email="domain-owner@example.test", display_name="Owner")
    org = Organization(name="Domain Test Org")
    other_org = Organization(name="Other Org")
    db.add_all([user, org, other_org])
    db.flush()
    ws = Workspace(id="domain-ws", org_id=org.id, name="Workspace")
    other_ws = Workspace(id="other-ws", org_id=other_org.id, name="Other")
    db.add_all([ws, other_ws])
    db.add(Membership(org_id=org.id, user_id=user.id, role=Role.owner))
    db.flush()
    db.add(WorkspaceGrant(
        org_id=org.id, workspace_id=ws.id, user_id=user.id, granted_by=user.id,
    ))
    foreign_client = Client(
        org_id=other_org.id, workspace_id=other_ws.id,
        name="Foreign client", created_by=user.id,
    )
    db.add(foreign_client)
    db.commit()

    app = FastAPI()
    app.include_router(router)
    principal = {"user": user}

    def override_db():
        session = TestingSession()
        try:
            set_rls_context(session, user_id=principal["user"].id)
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_principal] = lambda: Principal(user=principal["user"])
    test_client = TestClient(app)
    test_client.testing_session_factory = TestingSession
    test_client.set_principal = lambda selected_user: principal.update(user=selected_user)
    test_client.org_id = org.id
    test_client.user_id = user.id
    test_client.ws_id = ws.id
    test_client.other_ws_id = other_ws.id
    test_client.foreign_client_id = foreign_client.id
    yield test_client
    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def auth():
    return {"Authorization": "Bearer test"}


def test_revenue_delivery_vertical_slice_and_audit(client):
    org, ws = client.org_id, client.ws_id
    r = client.post(f"/v1/orgs/{org}/clients", headers=auth(), json={
        "workspace_id": ws, "name": "Acme Industries", "external_key": "acme-01"
    })
    assert r.status_code == 201, r.text
    client_id = r.json()["id"]

    # Nullable external keys must not prevent multiple manually-created clients.
    r2 = client.post(f"/v1/orgs/{org}/clients", headers=auth(), json={
        "workspace_id": ws, "name": "Second Acme"
    })
    assert r2.status_code == 201, r2.text

    r = client.post(f"/v1/orgs/{org}/contacts", headers=auth(), json={
        "workspace_id": ws, "client_id": client_id,
        "first_name": "Asha", "email": "ASHA@example.test",
        "consent_status": "granted"
    })
    assert r.status_code == 201, r.text
    contact_id = r.json()["id"]
    assert r.json()["email"] == "asha@example.test"

    duplicate = client.post(f"/v1/orgs/{org}/contacts", headers=auth(), json={
        "workspace_id": ws, "client_id": client_id,
        "first_name": "Asha Duplicate", "email": "  asha@EXAMPLE.test ",
    })
    assert duplicate.status_code == 409

    r = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
        "workspace_id": ws, "client_id": client_id, "contact_id": contact_id,
        "company_name": "Acme Industries", "score": 82, "source": "referral"
    })
    assert r.status_code == 201, r.text
    lead_id = r.json()["id"]

    r = client.patch(f"/v1/orgs/{org}/leads/{lead_id}", headers=auth(), json={
        "stage": "qualified"
    })
    assert r.status_code == 200, r.text
    assert r.json()["stage"] == "qualified"

    r = client.post(f"/v1/orgs/{org}/opportunities", headers=auth(), json={
        "workspace_id": ws, "client_id": client_id, "lead_id": lead_id,
        "title": "AI workflow engagement", "amount_minor": 2500000,
        "currency": "INR", "probability": 60
    })
    assert r.status_code == 201, r.text
    opportunity_id = r.json()["id"]

    r = client.post(f"/v1/orgs/{org}/projects", headers=auth(), json={
        "workspace_id": ws, "client_id": client_id,
        "opportunity_id": opportunity_id, "name": "Discovery and implementation"
    })
    assert r.status_code == 201, r.text
    project_id = r.json()["id"]

    r = client.post(f"/v1/orgs/{org}/milestones", headers=auth(), json={
        "workspace_id": ws, "project_id": project_id, "title": "Discovery"
    })
    assert r.status_code == 201, r.text
    milestone_id = r.json()["id"]

    r = client.patch(f"/v1/orgs/{org}/milestones/{milestone_id}", headers=auth(), json={
        "status": "completed"
    })
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "completed"


def test_lead_creation_rejects_duplicate_email_but_allows_distinct_prospects(client):
    org, ws = client.org_id, client.ws_id
    first = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
        "workspace_id": ws, "company_name": "Northstar Systems",
        "email": "Sales@northstar.example", "source": "referral",
    })
    assert first.status_code == 201, first.text

    duplicate = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
        "workspace_id": ws, "company_name": "Northstar Systems",
        "email": "  SALES@NORTHSTAR.EXAMPLE ", "source": "website",
    })
    assert duplicate.status_code == 409
    assert "duplicate lead" in duplicate.json()["detail"].lower()

    distinct = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
        "workspace_id": ws, "company_name": "Northstar Systems",
        "email": "different-buyer@northstar.example", "source": "event",
    })
    assert distinct.status_code == 201, distinct.text


def test_lead_creation_rejects_reusing_same_contact(client):
    org, ws = client.org_id, client.ws_id
    contact = client.post(f"/v1/orgs/{org}/contacts", headers=auth(), json={
        "workspace_id": ws, "first_name": "Mira",
        "email": "mira-lead@example.test",
    })
    assert contact.status_code == 201, contact.text
    payload = {
        "workspace_id": ws, "company_name": "Contact-linked Prospect",
        "contact_id": contact.json()["id"], "email": "first-buyer@example.test",
        "source": "referral",
    }
    first = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json=payload)
    assert first.status_code == 201, first.text
    duplicate_payload = {**payload, "email": "different-buyer@example.test"}
    duplicate = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json=duplicate_payload)
    assert duplicate.status_code == 409
    assert "duplicate lead" in duplicate.json()["detail"].lower()


def test_agent_research_and_outreach_drafts_are_source_backed_and_never_send(client):
    org, ws = client.org_id, client.ws_id
    lead = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
        "workspace_id": ws, "company_name": "Research Target Ltd",
        "contact_name": "Asha", "email": "asha@example.test",
        "source": "agent_research",
    })
    assert lead.status_code == 201, lead.text
    lead_id = lead.json()["id"]
    research = client.post(f"/v1/orgs/{org}/lead-research", headers=auth(), json={
        "workspace_id": ws, "lead_id": lead_id,
        "summary": "The company is expanding its data platform and has a relevant automation need.",
        "fit_score": 84, "confidence_score": 72,
        "buying_signals": ["Public hiring for data engineering"],
        "risks": ["Budget authority is not confirmed"],
        "source_references": [{
            "label": "Company careers page", "url": "https://example.test/careers",
            "accessed_at": "2026-11-25T10:00:00Z",
        }],
    })
    assert research.status_code == 201, research.text
    research_id = research.json()["id"]
    assert research.json()["source_references"][0]["url"] == "https://example.test/careers"
    cross_workspace_research = client.get(
        f"/v1/orgs/{org}/leads/{lead_id}/research?workspace_id={client.other_ws_id}",
        headers=auth(),
    )
    assert cross_workspace_research.status_code == 404
    other_workspace_drafts = client.get(
        f"/v1/orgs/{org}/outreach-drafts?workspace_id={client.other_ws_id}",
        headers=auth(),
    )
    # A workspace from another organization is not visible through this org route.
    assert other_workspace_drafts.status_code == 404
    future_research = client.post(f"/v1/orgs/{org}/lead-research", headers=auth(), json={
        "workspace_id": ws, "lead_id": lead_id,
        "summary": "Future-dated research evidence must be rejected by the API.",
        "fit_score": 50, "confidence_score": 50,
        "researched_at": "2027-01-01T00:00:00Z",
        "source_references": [{
            "label": "Company careers page", "url": "https://example.test/careers",
            "accessed_at": "2026-11-25T10:00:00Z",
        }],
    })
    assert future_research.status_code == 422

    invalid_source = client.post(f"/v1/orgs/{org}/lead-research", headers=auth(), json={
        "workspace_id": ws, "lead_id": lead_id,
        "summary": "This research uses an unsafe source reference and must be rejected.",
        "fit_score": 50, "confidence_score": 50,
        "source_references": [{
            "label": "Unsafe URL", "url": "http://example.test",
            "accessed_at": "2026-11-25T10:00:00Z",
        }],
    })
    assert invalid_source.status_code == 422

    draft = client.post(f"/v1/orgs/{org}/outreach-drafts", headers=auth(), json={
        "workspace_id": ws, "lead_id": lead_id, "channel": "email",
        "subject": "Thought on your data platform",
        "body": "I noticed your team is expanding its data platform and wanted to share a relevant idea.",
        "personalization_basis": "Company careers page; research record " + research_id,
        "source_research_ids": [research_id],
    })
    assert draft.status_code == 201, draft.text
    draft_id = draft.json()["id"]
    assert draft.json()["status"] == "draft"

    db = client.app.dependency_overrides
    from app.db import get_db
    session_generator = db[get_db]()
    session = next(session_generator)
    try:
        from app.models import FounderAuthority
        session.add(FounderAuthority(
            org_id=org, user_id=client_user_id(client),
            grant_source="test_outreach_review",
        ))
        session.commit()
    finally:
        session_generator.close()

    reviewed = client.post(f"/v1/orgs/{org}/outreach-drafts/{draft_id}/review", headers=auth(), json={
        "decision": "approve_draft", "note": "Draft reviewed; dispatch remains a separate gated action.",
    })
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["status"] == "approved_draft"
    assert "send" not in reviewed.json()


def client_user_id(client):
    from app.db import get_db
    generator = client.app.dependency_overrides[get_db]()
    session = next(generator)
    try:
        from app.models import User
        return session.query(User.id).filter_by(email="domain-owner@example.test").scalar()
    finally:
        generator.close()


def test_contact_activity_timeline_is_scoped_and_append_only(client):
    org, ws = client.org_id, client.ws_id
    created = client.post(f"/v1/orgs/{org}/contacts", headers=auth(), json={
        "workspace_id": ws, "first_name": "Asha", "email": "asha-activity@example.test",
    })
    assert created.status_code == 201, created.text
    contact_id = created.json()["id"]

    activity = client.post(f"/v1/orgs/{org}/contact-activities", headers=auth(), json={
        "workspace_id": ws, "contact_id": contact_id,
        "activity_type": "call", "direction": "inbound",
        "subject": "Discovery call", "body": "Prospect asked about workflow automation.",
        "outcome": "Founder follow-up requested",
    })
    assert activity.status_code == 201, activity.text
    activity_id = activity.json()["id"]

    timeline = client.get(
        f"/v1/orgs/{org}/contacts/{contact_id}/activities",
        headers=auth(), params={"workspace_id": ws},
    )
    assert timeline.status_code == 200, timeline.text
    assert [row["id"] for row in timeline.json()] == [activity_id]
    assert timeline.json()[0]["direction"] == "inbound"

    # A contact from this workspace cannot be read through another workspace scope.
    foreign_scope = client.get(
        f"/v1/orgs/{org}/contacts/{contact_id}/activities",
        headers=auth(), params={"workspace_id": client.other_ws_id},
    )
    assert foreign_scope.status_code == 404

    # There is deliberately no update/delete endpoint for historical interactions.
    changed = client.patch(
        f"/v1/orgs/{org}/contact-activities/{activity_id}",
        headers=auth(), json={"body": "rewritten history"},
    )
    assert changed.status_code == 404



def test_opportunity_can_be_linked_to_workspace_client_only(client):
    org, ws = client.org_id, client.ws_id
    local_client = client.post(
        f"/v1/orgs/{org}/clients", headers=auth(),
        json={"workspace_id": ws, "name": "Contract-ready Client"},
    )
    assert local_client.status_code == 201, local_client.text
    opportunity = client.post(
        f"/v1/orgs/{org}/opportunities", headers=auth(), json={
            "workspace_id": ws, "title": "Contract-ready engagement",
            "amount_minor": 500000, "currency": "INR", "probability": 80,
        },
    )
    assert opportunity.status_code == 201, opportunity.text
    linked = client.patch(
        f"/v1/orgs/{org}/opportunities/{opportunity.json()['id']}",
        headers=auth(), json={"stage": "proposal", "client_id": local_client.json()["id"]},
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["client_id"] == local_client.json()["id"]

    unlinked = client.patch(
        f"/v1/orgs/{org}/opportunities/{opportunity.json()['id']}",
        headers=auth(), json={"stage": "proposal", "client_id": None},
    )
    assert unlinked.status_code == 200, unlinked.text
    assert unlinked.json()["client_id"] is None

    foreign = client.patch(
        f"/v1/orgs/{org}/opportunities/{opportunity.json()['id']}",
        headers=auth(), json={"stage": "proposal", "client_id": client.foreign_client_id},
    )
    assert foreign.status_code == 404



def test_founder_authority_viewer_can_link_opportunity_to_client(client):
    org, ws = client.org_id, client.ws_id
    client_record = client.post(
        f"/v1/orgs/{org}/clients", headers=auth(),
        json={"workspace_id": ws, "name": "Founder controlled client"},
    )
    assert client_record.status_code == 201
    opportunity = client.post(
        f"/v1/orgs/{org}/opportunities", headers=auth(), json={
            "workspace_id": ws, "title": "Founder controlled opportunity",
            "amount_minor": 100000, "currency": "INR", "probability": 40,
        },
    )
    assert opportunity.status_code == 201
    db = client.app.dependency_overrides[get_db]()
    session = next(db)
    try:
        founder_viewer = User(email="founder-domain-viewer@example.test", display_name="Founder Viewer", active=True)
        session.add(founder_viewer)
        session.flush()
        session.add(Membership(org_id=org, user_id=founder_viewer.id, role=Role.viewer))
        session.add(FounderAuthority(org_id=org, user_id=founder_viewer.id, active=True, grant_source="test"))
        session.add(WorkspaceGrant(
            org_id=org, workspace_id=ws, user_id=founder_viewer.id, granted_by=client.user_id,
        ))
        session.flush()
        from app.auth import has_founder_authority
        assert founder_viewer.active is True
        assert session.query(Membership).filter_by(
            org_id=org, user_id=founder_viewer.id
        ).one_or_none() is not None
        assert session.query(FounderAuthority).filter_by(
            org_id=org, user_id=founder_viewer.id, active=True
        ).one_or_none() is not None
        # Commit the grant fixture before opening a separate request session.
        session.commit()
        verify_session = client.testing_session_factory()
        try:
            persisted_user = verify_session.query(User).filter_by(
                id=founder_viewer.id, active=True
            ).one_or_none()
            assert persisted_user is not None, "Founder-viewer user row was not persisted"
            assert has_founder_authority(verify_session, org, founder_viewer.id), (
                "Founder authority must be effective only for a persisted active user "
                "with active membership and an active founder grant"
            )
        finally:
            verify_session.close()
        client.set_principal(founder_viewer)
    finally:
        try:
            next(db)
        except StopIteration:
            pass
    linked = client.patch(
        f"/v1/orgs/{org}/opportunities/{opportunity.json()['id']}",
        headers=auth(), json={"stage": "proposal", "client_id": client_record.json()["id"]},
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["client_id"] == client_record.json()["id"]


def test_cross_workspace_parent_reference_is_rejected(client):
    org, ws, other_ws = client.org_id, client.ws_id, client.other_ws_id
    # A real client in another organization/workspace must not be attachable.
    r = client.post(f"/v1/orgs/{org}/contacts", headers=auth(), json={
        "workspace_id": ws, "client_id": client.foreign_client_id,
        "first_name": "Nope"
    })
    assert r.status_code == 404


def test_project_outcomes_track_targets_measurements_and_founder_acceptance(client):
    org, ws = client.org_id, client.ws_id
    project = client.post(f"/v1/orgs/{org}/projects", headers=auth(), json={
        "workspace_id": ws, "name": "Invoice processing automation",
    })
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]

    outcome = client.post(f"/v1/orgs/{org}/projects/{project_id}/outcomes", headers=auth(), json={
        "workspace_id": ws,
        "title": "Reduce invoice processing time",
        "problem_statement": "Manual invoice processing takes too long.",
        "desired_outcome": "Reduce average processing time from 10 minutes to 4 minutes.",
        "metric_name": "Average invoice processing time",
        "metric_unit": "minutes",
        "direction": "decrease",
        "baseline_value": "10",
        "target_value": "4",
        "measurement_method": "Compare the average processing duration over a representative 30-day period.",
        "acceptance_criteria": [
            "The deployed workflow processes the agreed invoice types.",
            "The workflow meets the agreed QA and security checks.",
        ],
    })
    assert outcome.status_code == 201, outcome.text
    outcome_id = outcome.json()["id"]
    assert outcome.json()["impact_status"] == "not_measured"
    assert outcome.json()["delivery_acceptance_status"] == "pending"

    measurement = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome_id}/measurements",
        headers=auth(), json={
            "workspace_id": ws,
            "value": "3.5",
            "source_type": "client_reported",
            "source_reference": "Client operations report 2026-11",
            "evidence_summary": "Client reported the 30-day average after rollout.",
        },
    )
    assert measurement.status_code == 201, measurement.text
    assert measurement.json()["value"] == "3.500000" or float(measurement.json()["value"]) == 3.5
    project_measurements = client.get(
        f"/v1/orgs/{org}/projects/{project_id}/outcome-measurements",
        headers=auth(), params={"workspace_id": ws},
    )
    assert project_measurements.status_code == 200, project_measurements.text
    assert [row["id"] for row in project_measurements.json()] == [measurement.json()["id"]]

    listed = client.get(
        f"/v1/orgs/{org}/projects/{project_id}/outcomes",
        headers=auth(), params={"workspace_id": ws},
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()[0]["impact_status"] == "target_met"
    assert listed.json()[0]["latest_value"] == "3.500000" or float(listed.json()[0]["latest_value"]) == 3.5
    assert listed.json()[0]["measurement_count"] == 1

    denied = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome_id}/acceptance",
        headers=auth(), json={
            "workspace_id": ws, "decision": "accepted",
            "criteria_results": {
                "The deployed workflow processes the agreed invoice types.": True,
                "The workflow meets the agreed QA and security checks.": True,
            },
            "note": "All delivery acceptance checks were reviewed.",
        },
    )
    assert denied.status_code == 403

    from app.db import get_db
    from app.models import FounderAuthority
    generator = client.app.dependency_overrides[get_db]()
    session = next(generator)
    try:
        session.add(FounderAuthority(
            org_id=org, user_id=client.user_id, grant_source="test_outcome_acceptance",
        ))
        session.commit()
    finally:
        generator.close()

    accepted = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome_id}/acceptance",
        headers=auth(), json={
            "workspace_id": ws, "decision": "accepted",
            "criteria_results": {
                "The deployed workflow processes the agreed invoice types.": True,
                "The workflow meets the agreed QA and security checks.": True,
            },
            "note": "All delivery acceptance checks were reviewed.",
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["delivery_acceptance_status"] == "accepted"
    assert accepted.json()["impact_status"] == "target_met"

    # An accepted delivery can still miss its later business-impact target.
    later = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome_id}/measurements",
        headers=auth(), json={
            "workspace_id": ws, "value": "7",
            "source_type": "client_reported",
            "source_reference": "Client operations report 2026-12",
            "evidence_summary": "Follow-up measurement after process volume increased.",
        },
    )
    assert later.status_code == 201, later.text
    refreshed = client.get(
        f"/v1/orgs/{org}/projects/{project_id}/outcomes",
        headers=auth(), params={"workspace_id": ws},
    )
    assert refreshed.status_code == 200
    assert refreshed.json()[0]["delivery_acceptance_status"] == "accepted"
    assert refreshed.json()[0]["impact_status"] == "target_missed"



def test_project_outcome_text_is_sanitized_and_measurements_are_append_only(client):
    org, ws = client.org_id, client.ws_id
    project = client.post(f"/v1/orgs/{org}/projects", headers=auth(), json={
        "workspace_id": ws, "name": "Outcome privacy project",
    })
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]

    unsafe_secret = client.post(
        f"/v1/orgs/{org}/projects/{project_id}/outcomes", headers=auth(), json={
            "workspace_id": ws, "title": "Secret-bearing outcome",
            "problem_statement": "The API key is sk-ant-abcdefghijklmnop and must be rejected.",
            "desired_outcome": "Keep credentials out of persisted outcome records.",
            "metric_name": "Credential exposure", "metric_unit": "count",
            "direction": "decrease", "target_value": "0",
            "measurement_method": "Count detected credential exposures.",
            "acceptance_criteria": ["No credentials are persisted."],
        },
    )
    assert unsafe_secret.status_code == 422

    created = client.post(
        f"/v1/orgs/{org}/projects/{project_id}/outcomes", headers=auth(), json={
            "workspace_id": ws, "title": "Reduce processing time",
            "problem_statement": "Client contact person is a.person@example.test.",
            "desired_outcome": "Reduce average processing time to four minutes.",
            "metric_name": "Processing time", "metric_unit": "minutes",
            "direction": "decrease", "target_value": "4",
            "measurement_method": "Measure the average over a representative month.",
            "acceptance_criteria": ["The agreed workflow passes QA."],
        },
    )
    assert created.status_code == 201, created.text
    assert "a.person@example.test" not in created.json()["problem_statement"]
    assert "[REDACTED_EMAIL]" in created.json()["problem_statement"]

    outcome_id = created.json()["id"]
    measurement = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome_id}/measurements", headers=auth(), json={
            "workspace_id": ws, "value": "3.8", "source_type": "client_reported",
            "source_reference": "Client report 2026-11",
            "evidence_summary": "The client reported the average processing time.",
        },
    )
    assert measurement.status_code == 201, measurement.text
    changed = client.patch(
        f"/v1/orgs/{org}/outcomes/{outcome_id}/measurements/{measurement.json()['id']}",
        headers=auth(), json={"value": "1"},
    )
    assert changed.status_code in {404, 405}



def test_project_outcome_rejects_cross_workspace_parent_and_mismatched_acceptance_criteria(client):
    org, ws = client.org_id, client.ws_id
    project = client.post(f"/v1/orgs/{org}/projects", headers=auth(), json={
        "workspace_id": ws, "name": "Scoped outcome project",
    })
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]

    cross_scope = client.post(
        f"/v1/orgs/{org}/projects/{project_id}/outcomes",
        headers=auth(), json={
            "workspace_id": client.other_ws_id,
            "title": "Cross-workspace outcome",
            "problem_statement": "Scope must be enforced.",
            "desired_outcome": "No cross-workspace records.",
            "metric_name": "Records",
            "metric_unit": "count",
            "direction": "increase",
            "target_value": "1",
            "measurement_method": "Count records.",
            "acceptance_criteria": ["Record is workspace scoped."],
        },
    )
    assert cross_scope.status_code == 404

    created = client.post(
        f"/v1/orgs/{org}/projects/{project_id}/outcomes",
        headers=auth(), json={
            "workspace_id": ws,
            "title": "Scoped outcome",
            "problem_statement": "Scope must be enforced.",
            "desired_outcome": "One verified result.",
            "metric_name": "Records",
            "metric_unit": "count",
            "direction": "increase",
            "target_value": "1",
            "measurement_method": "Count records.",
            "acceptance_criteria": ["Record is workspace scoped."],
        },
    )
    assert created.status_code == 201, created.text
    outcome_id = created.json()["id"]
    from app.db import get_db
    from app.models import FounderAuthority
    generator = client.app.dependency_overrides[get_db]()
    session = next(generator)
    try:
        session.add(FounderAuthority(
            org_id=org, user_id=client.user_id, grant_source="test_outcome_criteria",
        ))
        session.commit()
    finally:
        generator.close()
    cross_workspace_measurement = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome_id}/measurements",
        headers=auth(), json={
            "workspace_id": client.other_ws_id, "value": "1",
            "source_type": "client_reported", "source_reference": "Foreign report",
            "evidence_summary": "A cross-workspace measurement must be rejected.",
        },
    )
    assert cross_workspace_measurement.status_code == 404
    mismatch = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome_id}/acceptance",
        headers=auth(), json={
            "workspace_id": ws, "decision": "accepted",
            "criteria_results": {"A different criterion": True},
            "note": "This must not silently accept an unknown criterion.",
        },
    )
    assert mismatch.status_code == 422



def test_outcome_measurement_links_only_a_milestone_from_its_own_project(client):
    org, ws = client.org_id, client.ws_id
    projects = []
    for name in ("Primary delivery", "Unrelated delivery"):
        created = client.post(f"/v1/orgs/{org}/projects", headers=auth(), json={
            "workspace_id": ws, "name": name,
        })
        assert created.status_code == 201, created.text
        projects.append(created.json()["id"])

    outcome = client.post(
        f"/v1/orgs/{org}/projects/{projects[0]}/outcomes",
        headers=auth(), json={
            "workspace_id": ws, "title": "Improve workflow throughput",
            "problem_statement": "Manual processing is slow and inconsistent.",
            "desired_outcome": "Increase reliable workflow throughput.",
            "metric_name": "Processed items", "metric_unit": "items per day",
            "direction": "increase", "target_value": "100",
            "measurement_method": "Count completed items over a full operating day.",
            "acceptance_criteria": ["The workflow completes the agreed test cases."],
        },
    )
    assert outcome.status_code == 201, outcome.text
    milestones = []
    for project_id in projects:
        created = client.post(f"/v1/orgs/{org}/milestones", headers=auth(), json={
            "workspace_id": ws, "project_id": project_id, "title": "QA verification",
        })
        assert created.status_code == 201, created.text
        milestones.append(created.json()["id"])

    payload = {
        "workspace_id": ws, "value": "110", "source_type": "agency_measured",
        "source_reference": "QA run evidence bundle",
        "evidence_summary": "The measured throughput was recorded during the agreed QA window.",
        "milestone_id": milestones[0],
    }
    linked = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome.json()['id']}/measurements",
        headers=auth(), json=payload,
    )
    assert linked.status_code == 201, linked.text
    assert linked.json()["milestone_id"] == milestones[0]

    cross_project = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome.json()['id']}/measurements",
        headers=auth(), json={**payload, "milestone_id": milestones[1]},
    )
    assert cross_project.status_code == 404

def test_same_org_ungranted_workspace_objects_are_hidden_and_immutable(client):
    db = client.testing_session_factory()
    try:
        private_workspace = Workspace(
            org_id=client.org_id,
            name="Same organization, no grant",
        )
        db.add(private_workspace)
        db.flush()
        lead = Lead(
            org_id=client.org_id,
            workspace_id=private_workspace.id,
            company_name="Restricted prospect",
            created_by=client.user_id,
        )
        project = Project(
            org_id=client.org_id,
            workspace_id=private_workspace.id,
            name="Restricted project",
            owner_user_id=client.user_id,
        )
        db.add_all([lead, project])
        db.commit()
        lead_id, project_id, private_workspace_id = lead.id, project.id, private_workspace.id
    finally:
        db.close()

    # The caller is an organization owner, but has no grant to this second
    # workspace. Knowing same-organization object IDs must not bypass the grant.
    hidden_lead = client.patch(
        f"/v1/orgs/{client.org_id}/leads/{lead_id}",
        headers=auth(), json={"stage": "qualified"},
    )
    hidden_project = client.patch(
        f"/v1/orgs/{client.org_id}/projects/{project_id}",
        headers=auth(), json={"status": "completed"},
    )
    hidden_research = client.get(
        f"/v1/orgs/{client.org_id}/leads/{lead_id}/research",
        headers=auth(), params={"workspace_id": private_workspace_id},
    )
    hidden_milestones = client.get(
        f"/v1/orgs/{client.org_id}/projects/{project_id}/milestones",
        headers=auth(), params={"workspace_id": private_workspace_id},
    )

    assert hidden_lead.status_code == 404
    assert hidden_project.status_code == 404
    assert hidden_research.status_code == 404
    assert hidden_milestones.status_code == 404

    db = client.testing_session_factory()
    try:
        assert db.query(Lead).filter_by(id=lead_id).one().stage == "new"
        assert db.query(Project).filter_by(id=project_id).one().status == "planned"
    finally:
        db.close()


def test_lead_attribution_touchpoints_are_append_only_idempotent_and_workspace_scoped(client):
    org, ws = client.org_id, client.ws_id
    created = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
        "workspace_id": ws, "company_name": "Attribution Prospect",
        "email": "attribution@example.test", "source": "partner_referral",
    })
    assert created.status_code == 201, created.text
    lead_id = created.json()["id"]

    first = client.post(
        f"/v1/orgs/{org}/leads/{lead_id}/attribution",
        headers=auth(), json={
            "workspace_id": ws, "idempotency_key": "touch-001",
            "source": "partner_referral", "medium": "partner",
            "campaign": "q4_partner_program",
            "occurred_at": "2026-11-20T10:00:00Z",
        },
    )
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]

    replay = client.post(
        f"/v1/orgs/{org}/leads/{lead_id}/attribution",
        headers=auth(), json={
            "workspace_id": ws, "idempotency_key": "touch-001",
            "source": "partner_referral", "medium": "partner",
            "campaign": "q4_partner_program",
            "occurred_at": "2026-11-20T10:00:00Z",
        },
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == first_id

    second = client.post(
        f"/v1/orgs/{org}/leads/{lead_id}/attribution",
        headers=auth(), json={
            "workspace_id": ws, "idempotency_key": "touch-002",
            "source": "website", "medium": "organic",
            "campaign": "founder_blog",
            "occurred_at": "2026-11-22T10:00:00Z",
        },
    )
    assert second.status_code == 201, second.text
    assert second.json()["id"] != first_id

    history = client.get(
        f"/v1/orgs/{org}/leads/{lead_id}/attribution",
        headers=auth(), params={"workspace_id": ws},
    )
    assert history.status_code == 200, history.text
    assert [item["id"] for item in history.json()] == [second.json()["id"], first_id]

    # Later marketing touches never rewrite the lead's original acquisition source.
    lead_after = client.get(
        f"/v1/orgs/{org}/leads?workspace_id={ws}", headers=auth(),
    )
    assert lead_after.status_code == 200
    assert next(item for item in lead_after.json() if item["id"] == lead_id)["source"] == "partner_referral"

    foreign_scope = client.get(
        f"/v1/orgs/{org}/leads/{lead_id}/attribution",
        headers=auth(), params={"workspace_id": client.other_ws_id},
    )
    assert foreign_scope.status_code == 404

    changed = client.patch(
        f"/v1/orgs/{org}/lead-attribution/{first_id}",
        headers=auth(), json={"campaign": "rewritten"},
    )
    assert changed.status_code == 404


def test_lead_attribution_conflicting_replay_is_rejected_and_urls_are_minimized(client):
    org, ws = client.org_id, client.ws_id
    created = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
        "workspace_id": ws, "company_name": "Attribution Replay Prospect",
        "email": "replay@example.test", "source": "website",
    })
    assert created.status_code == 201, created.text
    lead_id = created.json()["id"]

    payload = {
        "workspace_id": ws,
        "idempotency_key": "touch-conflict-001",
        "source": "website",
        "medium": "organic",
        "campaign": "launch",
        "referrer_url": "https://example.test/ref?email=person@example.test&token=secret#private",
        "landing_page_url": "https://example.test/pricing?utm_source=private#section",
        "occurred_at": "2026-11-20T10:00:00Z",
    }
    first = client.post(
        f"/v1/orgs/{org}/leads/{lead_id}/attribution",
        headers=auth(), json=payload,
    )
    assert first.status_code == 201, first.text
    assert first.json()["referrer_url"] == "https://example.test/ref"
    assert first.json()["landing_page_url"] == "https://example.test/pricing"

    conflicting = {**payload, "campaign": "different-campaign"}
    replay = client.post(
        f"/v1/orgs/{org}/leads/{lead_id}/attribution",
        headers=auth(), json=conflicting,
    )
    assert replay.status_code == 409, replay.text

    unsafe = {**payload, "idempotency_key": "touch-unsafe-001", "referrer_url": "http://example.test/ref"}
    rejected = client.post(
        f"/v1/orgs/{org}/leads/{lead_id}/attribution",
        headers=auth(), json=unsafe,
    )
    assert rejected.status_code == 422, rejected.text

    credentialed = {
        **payload, "idempotency_key": "touch-credentialed-001",
        "referrer_url": "https://user:password@example.test/ref",
    }
    rejected_credentials = client.post(
        f"/v1/orgs/{org}/leads/{lead_id}/attribution",
        headers=auth(), json=credentialed,
    )
    assert rejected_credentials.status_code == 422, rejected_credentials.text


def test_lead_qualification_assessment_is_explainable_and_decisions_require_founder(client):
    org, ws = client.org_id, client.ws_id
    lead_response = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
        "workspace_id": ws, "company_name": "Qualification Evidence Ltd",
        "source": "website", "score": 11, "qualification_notes": "Original notes",
    })
    assert lead_response.status_code == 201, lead_response.text
    lead = lead_response.json()

    research_response = client.post(f"/v1/orgs/{org}/lead-research", headers=auth(), json={
        "workspace_id": ws, "lead_id": lead["id"],
        "summary": "The company has a funded automation initiative and a named operations sponsor.",
        "fit_score": 80, "confidence_score": 60,
        "buying_signals": ["funded initiative", "named sponsor"],
        "risks": ["procurement timing"],
        "source_references": [{
            "label": "Company announcement",
            "url": "https://example.test/announcement",
            "accessed_at": datetime.now(timezone.utc).isoformat(),
        }],
    })
    assert research_response.status_code == 201, research_response.text
    research_id = research_response.json()["id"]

    assessment_response = client.post(
        f"/v1/orgs/{org}/leads/{lead['id']}/qualification-assessments",
        headers=auth(), json={"workspace_id": ws, "research_record_ids": [research_id]},
    )
    assert assessment_response.status_code == 201, assessment_response.text
    assessment = assessment_response.json()
    assert assessment["score"] == 74
    assert assessment["confidence_score"] == 60
    assert assessment["recommendation"] == "review_required"
    assert assessment["score_components"] == {
        "fit_score": {"value": 80, "weight": 70},
        "confidence_score": {"value": 60, "weight": 30},
    }
    assert assessment["research_record_ids"] == [research_id]

    history = client.get(
        f"/v1/orgs/{org}/leads/{lead['id']}/qualification-assessments",
        headers=auth(), params={"workspace_id": ws},
    )
    assert history.status_code == 200
    assert [row["id"] for row in history.json()] == [assessment["id"]]

    denied = client.post(
        f"/v1/orgs/{org}/qualification-assessments/{assessment['id']}/decision",
        headers=auth(), json={"workspace_id": ws, "decision": "accepted", "rationale": "Looks good"},
    )
    assert denied.status_code == 403

    session = client.testing_session_factory()
    try:
        session.add(FounderAuthority(
            org_id=org, user_id=client.user_id, active=True, grant_source="test",
        ))
        session.commit()
    finally:
        session.close()

    accepted = client.post(
        f"/v1/orgs/{org}/qualification-assessments/{assessment['id']}/decision",
        headers=auth(), json={"workspace_id": ws, "decision": "accepted", "rationale": "Founder reviewed the evidence"},
    )
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["decision"] == "accepted"
    assert accepted.json()["rationale"] == "Founder reviewed the evidence"

    lead_after = client.get(
        f"/v1/orgs/{org}/leads", headers=auth(), params={"workspace_id": ws},
    )
    assert lead_after.status_code == 200
    persisted_lead = next(row for row in lead_after.json() if row["id"] == lead["id"])
    assert persisted_lead["stage"] == "new"
    assert persisted_lead["score"] == 11
    assert persisted_lead["source"] == "website"


def test_lead_qualification_rejects_research_evidence_from_another_workspace(client):
    org, ws = client.org_id, client.ws_id
    lead_response = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
        "workspace_id": ws, "company_name": "Scoped Qualification Ltd",
    })
    assert lead_response.status_code == 201, lead_response.text
    response = client.post(
        f"/v1/orgs/{org}/leads/{lead_response.json()['id']}/qualification-assessments",
        headers=auth(), json={"workspace_id": ws, "research_record_ids": ["foreign-research-record"]},
    )
    assert response.status_code == 404


def test_revenue_pipeline_summary_is_workspace_scoped_and_currency_safe(client):
    org, ws = client.org_id, client.ws_id
    for company, source, stage in [
        ("Northstar Analytics", "website", "converted"),
        ("Bluebird Systems", "referral", "new"),
        ("Cedar Labs", "website", "qualified"),
    ]:
        created = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
            "workspace_id": ws, "company_name": company, "source": source,
        })
        assert created.status_code == 201, created.text
        if stage != "new":
            changed = client.patch(
                f"/v1/orgs/{org}/leads/{created.json()['id']}",
                headers=auth(), json={"stage": stage},
            )
            assert changed.status_code == 200, changed.text

    created_opportunities = []
    for title, amount, currency, probability in [
        ("Open INR deal", 1_000_000, "INR", 50),
        ("Won INR deal", 2_000_000, "INR", 50),
        ("Lost INR deal", 3_000_000, "INR", 20),
        ("Open USD deal", 1_000, "USD", 20),
    ]:
        created = client.post(f"/v1/orgs/{org}/opportunities", headers=auth(), json={
            "workspace_id": ws, "title": title, "amount_minor": amount,
            "currency": currency, "probability": probability,
        })
        assert created.status_code == 201, created.text
        created_opportunities.append((created.json()["id"], title))

    for opportunity_id, title in created_opportunities:
        if title.startswith("Won"):
            stage = "won"
        elif title.startswith("Lost"):
            stage = "lost"
        else:
            continue
        changed = client.patch(
            f"/v1/orgs/{org}/opportunities/{opportunity_id}",
            headers=auth(), json={"stage": stage},
        )
        assert changed.status_code == 200, changed.text

    summary = client.get(
        f"/v1/orgs/{org}/revenue/pipeline-summary?workspace_id={ws}",
        headers=auth(),
    )
    assert summary.status_code == 200, summary.text
    payload = summary.json()
    assert payload["leads"] == {
        "total": 3,
        "converted": 1,
        "conversion_rate_percent": 33.33,
        "by_stage": {"converted": 1, "new": 1, "qualified": 1},
        "by_source": {"website": 2, "referral": 1},
    }
    assert payload["opportunities"]["total"] == 4
    assert payload["opportunities"]["by_stage"] == {"qualification": 2, "won": 1, "lost": 1}
    assert payload["opportunities"]["won"] == 1
    assert payload["opportunities"]["lost"] == 1
    assert payload["opportunities"]["closed_win_rate_percent"] == 50.0
    assert payload["opportunities"]["by_currency"]["INR"] == {
        "open_pipeline_minor": 1_000_000,
        "weighted_open_pipeline_minor": 500_000,
        "won_amount_minor": 2_000_000,
        "lost_amount_minor": 3_000_000,
    }
    assert payload["opportunities"]["by_currency"]["USD"] == {
        "open_pipeline_minor": 1_000,
        "weighted_open_pipeline_minor": 200,
        "won_amount_minor": 0,
        "lost_amount_minor": 0,
    }

    foreign_workspace = client.get(
        f"/v1/orgs/{org}/revenue/pipeline-summary?workspace_id={client.other_ws_id}",
        headers=auth(),
    )
    assert foreign_workspace.status_code == 404


def test_revenue_research_freshness_reports_old_fresh_and_missing_evidence(client):
    org, ws = client.org_id, client.ws_id
    leads = {}
    for name in ["Stale Research Co", "Fresh Research Co", "Unresearched Co"]:
        response = client.post(f"/v1/orgs/{org}/leads", headers=auth(), json={
            "workspace_id": ws, "company_name": name, "source": "website",
        })
        assert response.status_code == 201, response.text
        leads[name] = response.json()["id"]

    now = datetime.now(timezone.utc)
    for name, age in [("Stale Research Co", 120), ("Fresh Research Co", 10)]:
        researched_at = now - timedelta(days=age)
        recorded = client.post(f"/v1/orgs/{org}/lead-research", headers=auth(), json={
            "workspace_id": ws, "lead_id": leads[name],
            "summary": f"Research evidence for {name} with a documented source and current business context.",
            "fit_score": 70, "confidence_score": 80,
            "researched_at": researched_at.isoformat(),
            "source_references": [{
                "label": "Company website",
                "url": "https://example.test/company",
                "accessed_at": researched_at.isoformat(),
            }],
        })
        assert recorded.status_code == 201, recorded.text

    response = client.get(
        f"/v1/orgs/{org}/revenue/research-freshness",
        headers=auth(),
        params={"workspace_id": ws, "stale_after_days": 90},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["total_leads"] == 3
    assert payload["never_researched"] == 1
    assert payload["stale_researched"] == 1
    assert payload["fresh_researched"] == 1
    by_name = {item["company_name"]: item for item in payload["items"]}
    assert by_name["Stale Research Co"]["stale"] is True
    assert by_name["Stale Research Co"]["research_age_days"] >= 119
    assert by_name["Fresh Research Co"]["stale"] is False
    assert by_name["Unresearched Co"]["stale"] is True
    assert by_name["Unresearched Co"]["last_researched_at"] is None

    foreign_scope = client.get(
        f"/v1/orgs/{org}/revenue/research-freshness",
        headers=auth(),
        params={"workspace_id": client.other_ws_id},
    )
    assert foreign_scope.status_code == 404

    invalid_threshold = client.get(
        f"/v1/orgs/{org}/revenue/research-freshness",
        headers=auth(),
        params={"workspace_id": ws, "stale_after_days": 0},
    )
    assert invalid_threshold.status_code == 422


def test_outcome_measurement_links_workspace_scoped_evaluation_run(client):
    org, ws = client.org_id, client.ws_id
    project = client.post(f"/v1/orgs/{org}/projects", headers=auth(), json={
        "workspace_id": ws, "name": "Evaluation evidence delivery",
    })
    assert project.status_code == 201, project.text
    outcome = client.post(
        f"/v1/orgs/{org}/projects/{project.json()['id']}/outcomes",
        headers=auth(), json={
            "workspace_id": ws, "title": "Improve agent workflow reliability",
            "problem_statement": "Workflow completion is not consistently verified.",
            "desired_outcome": "Verify the workflow against an agreed evaluation pack.",
            "metric_name": "Workflow evaluation score", "metric_unit": "score",
            "direction": "increase", "target_value": "1",
            "measurement_method": "Run the agent workflow evaluation pack against synthetic evidence.",
            "acceptance_criteria": ["The agreed workflow evaluation is reviewed."],
        },
    )
    assert outcome.status_code == 201, outcome.text

    # Seed a workspace-scoped evaluation record. This test exercises the
    # outcome API's FK/scope enforcement; the evaluation creation endpoint is
    # covered separately by the main API test suite.
    with client.testing_session_factory() as db:
        evaluation = EvaluationRun(
            org_id=org,
            workspace_id=ws,
            pack_name="agent_workflow",
            score=1.0,
            passed=True,
            metrics={"workflow_score": 1.0},
            gate_results={"required_steps": True},
            evidence_trust="self_reported",
            created_by=client.user_id,
        )
        db.add(evaluation)
        db.commit()
        evaluation_id = evaluation.id
    assert evaluation.evidence_trust == "self_reported"

    measurement = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome.json()['id']}/measurements",
        headers=auth(), json={
            "workspace_id": ws, "value": "1", "source_type": "agency_measured",
            "source_reference": "Evaluation run " + evaluation_id,
            "evidence_summary": "Evaluation result attached for review; not independent release verification.",
            "supporting_evaluation_run_id": evaluation_id,
        },
    )
    assert measurement.status_code == 201, measurement.text
    assert measurement.json()["supporting_evaluation_run_id"] == evaluation_id

    wrong_scope = client.post(
        f"/v1/orgs/{org}/outcomes/{outcome.json()['id']}/measurements",
        headers=auth(), json={
            "workspace_id": ws, "value": "1", "source_type": "agency_measured",
            "source_reference": "Foreign evaluation reference",
            "evidence_summary": "This evaluation identifier must not cross workspace boundaries.",
            "supporting_evaluation_run_id": "not-a-run-in-this-workspace",
        },
    )
    assert wrong_scope.status_code == 404


def test_opportunity_stage_history_records_only_real_workspace_scoped_transitions(client):
    org, ws = client.org_id, client.ws_id
    local_client = client.post(
        f"/v1/orgs/{org}/clients", headers=auth(),
        json={"workspace_id": ws, "name": "Stage history client"},
    )
    assert local_client.status_code == 201, local_client.text

    created = client.post(
        f"/v1/orgs/{org}/opportunities", headers=auth(), json={
            "workspace_id": ws, "title": "Stage history engagement",
            "amount_minor": 125000, "currency": "INR", "probability": 30,
        },
    )
    assert created.status_code == 201, created.text
    opportunity_id = created.json()["id"]

    def get_history(workspace_id=ws):
        return client.get(
            f"/v1/orgs/{org}/opportunities/{opportunity_id}/stage-history",
            headers=auth(), params={"workspace_id": workspace_id},
        )

    initial = get_history()
    assert initial.status_code == 200, initial.text
    assert len(initial.json()) == 1
    assert initial.json()[0]["transition_type"] == "created"
    assert initial.json()[0]["from_stage"] is None
    assert initial.json()[0]["to_stage"] == "qualification"

    moved = client.patch(
        f"/v1/orgs/{org}/opportunities/{opportunity_id}",
        headers=auth(), json={"stage": "proposal"},
    )
    assert moved.status_code == 200, moved.text

    linked = client.patch(
        f"/v1/orgs/{org}/opportunities/{opportunity_id}",
        headers=auth(), json={
            "stage": "proposal", "client_id": local_client.json()["id"],
        },
    )
    assert linked.status_code == 200, linked.text

    repeated = client.patch(
        f"/v1/orgs/{org}/opportunities/{opportunity_id}",
        headers=auth(), json={"stage": "proposal"},
    )
    assert repeated.status_code == 200, repeated.text

    reopened = client.patch(
        f"/v1/orgs/{org}/opportunities/{opportunity_id}",
        headers=auth(), json={"stage": "discovery"},
    )
    assert reopened.status_code == 200, reopened.text

    final_history = get_history()
    assert final_history.status_code == 200, final_history.text
    rows = final_history.json()
    assert [row["transition_type"] for row in rows] == ["created", "changed", "changed"]
    assert [(row["from_stage"], row["to_stage"]) for row in rows[1:]] == [
        ("qualification", "proposal"), ("proposal", "discovery"),
    ]
    assert all(row["actor_user_id"] == client.user_id for row in rows)
    assert get_history(client.other_ws_id).status_code == 404
