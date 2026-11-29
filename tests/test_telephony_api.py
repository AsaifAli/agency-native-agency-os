import pytest
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Query, sessionmaker
from sqlalchemy.pool import StaticPool
from app.auth import Principal, get_principal
from app.db import Base, get_db, set_rls_context
from app.models import Membership, Organization, Role, User, Workspace, WorkspaceGrant, FounderAuthority, Approval, ApprovalStatus, AuditEvent
from app.domain_models import Lead, Contact
from app.telephony.models import CallSession, CallTranscript, OutboxEvent
from app.telephony.routes import router
import app.domain_models  # noqa: F401
import app.telephony.models  # noqa: F401


@pytest.fixture()
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    db = TestingSession()
    user = User(email="voice-owner@example.test", display_name="Owner")
    org = Organization(name="Voice Test Org")
    other_org = Organization(name="Other Org")
    db.add_all([user, org, other_org]); db.flush()
    ws = Workspace(id="voice-ws", org_id=org.id, name="Workspace")
    other_ws = Workspace(id="voice-other-ws", org_id=other_org.id, name="Other")
    db.add_all([ws, other_ws])
    db.add(Membership(org_id=org.id, user_id=user.id, role=Role.owner))
    db.add(FounderAuthority(org_id=org.id, user_id=user.id, grant_source="telephony_test_fixture"))
    db.add(WorkspaceGrant(
        org_id=org.id, workspace_id=ws.id, user_id=user.id, granted_by=user.id,
    ))
    db.flush()
    lead = Lead(org_id=org.id, workspace_id=ws.id, company_name="Acme", created_by=user.id)
    foreign_lead = Lead(org_id=other_org.id, workspace_id=other_ws.id, company_name="Foreign", created_by=user.id)
    contact = Contact(org_id=org.id, workspace_id=ws.id, first_name="Consented", email="consented@example.test", phone="+919999999999", consent_status="granted", phone_call_consent_status="granted", phone_call_consent_source="caller_requested_callback", phone_call_consent_recorded_at=datetime.now(timezone.utc), created_by=user.id)
    unconsented = Contact(org_id=org.id, workspace_id=ws.id, first_name="Unconsented", email="unconsented@example.test", phone="+918888888888", consent_status="granted", phone_call_consent_status="unknown", created_by=user.id)
    db.add_all([lead, foreign_lead, contact, unconsented]); db.commit()
    app = FastAPI(); app.include_router(router)
    def override_db():
        session = TestingSession()
        try:
            set_rls_context(session, user_id=user.id)
            yield session
        finally:
            session.close()
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_principal] = lambda: Principal(user=user)
    tc = TestClient(app); tc.org_id = org.id; tc.ws_id = ws.id
    tc.lead_id = lead.id; tc.foreign_lead_id = foreign_lead.id
    tc.contact_id = contact.id; tc.unconsented_contact_id = unconsented.id
    def approve_call(call, decided_at=None):
        session = TestingSession()
        payload = {
            "call_id": call["id"],
            "phone_number": call["phone_number"],
            "contact_id": call["contact_id"],
            "lead_id": call["lead_id"],
            "purpose": call["purpose"],
        }
        approval = Approval(
            org_id=org.id, workspace_id=ws.id,
            action_type="telephony.outbound_call",
            idempotency_key=f"telephony-test-{call['id']}",
            resource_id=call["id"], request_payload=payload,
            status=ApprovalStatus.approved,
            requested_by=user.id, decided_by=user.id,
            decided_at=decided_at or datetime.now(timezone.utc),
        )
        session.add(approval)
        session.commit()
        approval_id = approval.id
        session.close()
        return approval_id
    tc.approve_call = approve_call
    def approval_evidence(approval_id):
        session = TestingSession()
        approval = session.query(Approval).filter_by(id=approval_id).one()
        consumed = approval.consumed_at is not None and approval.consumed_by == user.id
        audit_count = session.query(AuditEvent).filter_by(
            org_id=org.id, workspace_id=ws.id,
            event_type="approval.consumed", resource_id=approval_id,
        ).count()
        outbox_count = session.query(OutboxEvent).filter_by(
            org_id=org.id, workspace_id=ws.id,
            event_type="telephony.call_status_changed",
            aggregate_id=approval.resource_id,
        ).count()
        session.close()
        return consumed, audit_count, outbox_count
    tc.approval_evidence = approval_evidence
    yield tc
    db.close(); Base.metadata.drop_all(engine); engine.dispose()


def headers(): return {"Authorization": "Bearer test"}


def test_outbound_call_transcript_and_transactional_events(client):
    r = client.post(f"/v1/orgs/{client.org_id}/telephony/calls", headers=headers(), json={
        "workspace_id": client.ws_id, "direction": "outbound", "phone_number": "+919999999999",
        "lead_id": client.lead_id, "contact_id": client.contact_id, "purpose": "Requested discovery callback"
    })
    assert r.status_code == 201, r.text
    call = r.json(); assert call["status"] == "planned"
    call_id = call["id"]
    approval_id = client.approve_call(call)
    r = client.patch(f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}", headers=headers(), json={"status": "queued", "approval_id": approval_id})
    assert r.status_code == 200, r.text
    assert client.approval_evidence(approval_id) == (True, 1, 1)
    r = client.patch(f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}", headers=headers(), json={"status": "ringing", "provider": "test-provider", "provider_call_id": "call-123"})
    assert r.status_code == 200, r.text
    r = client.patch(f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}", headers=headers(), json={"status": "in_progress"})
    assert r.status_code == 200, r.text
    r = client.patch(f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}", headers=headers(), json={
        "status": "completed", "outcome": "qualified", "summary": "Interested in workflow automation", "duration_seconds": 240
    })
    assert r.status_code == 200, r.text
    consent = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}/recording-consent",
        headers=headers(),
        json={
            "status": "granted",
            "source": "verbal",
            "evidence_reference": "consent-evidence:happy-call",
        },
    )
    assert consent.status_code == 200, consent.text
    r = client.post(f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}/transcripts", headers=headers(), json={
        "transcript_text": "Client: We need to automate reporting.", "language": "en", "source": "manual"
    })
    assert r.status_code == 201, r.text
    assert r.json()["call_id"] == call_id
    r = client.get(f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}/transcripts", headers=headers())
    assert r.status_code == 200 and len(r.json()) == 1


def test_outbound_call_requires_explicit_contact_consent(client):
    r = client.post(f"/v1/orgs/{client.org_id}/telephony/calls", headers=headers(), json={
        "workspace_id": client.ws_id, "direction": "outbound",
        "phone_number": "+918888888888", "contact_id": client.unconsented_contact_id,
    })
    assert r.status_code == 201
    blocked = client.patch(f"/v1/orgs/{client.org_id}/telephony/calls/{r.json()['id']}", headers=headers(), json={"status": "queued"})
    assert blocked.status_code == 403


def test_outbound_call_without_contact_is_blocked(client):
    r = client.post(f"/v1/orgs/{client.org_id}/telephony/calls", headers=headers(), json={
        "workspace_id": client.ws_id, "direction": "outbound", "phone_number": "+919999999999",
    })
    assert r.status_code == 201
    blocked = client.patch(f"/v1/orgs/{client.org_id}/telephony/calls/{r.json()['id']}", headers=headers(), json={"status": "queued"})
    assert blocked.status_code == 403



def test_outbound_call_requires_founder_approval_bound_to_exact_call(client):
    created = []
    for _ in range(2):
        response = client.post(f"/v1/orgs/{client.org_id}/telephony/calls", headers=headers(), json={
            "workspace_id": client.ws_id, "direction": "outbound",
            "phone_number": "+919999999999", "lead_id": client.lead_id,
            "contact_id": client.contact_id, "purpose": "Requested discovery callback",
        })
        assert response.status_code == 201, response.text
        created.append(response.json())

    missing = client.patch(
        f"/v1/orgs/{client.org_id}/telephony/calls/{created[0]['id']}",
        headers=headers(), json={"status": "queued"},
    )
    assert missing.status_code == 403

    approval_id = client.approve_call(created[0])
    mismatched = client.patch(
        f"/v1/orgs/{client.org_id}/telephony/calls/{created[1]['id']}",
        headers=headers(), json={"status": "queued", "approval_id": approval_id},
    )
    assert mismatched.status_code == 403

    accepted = client.patch(
        f"/v1/orgs/{client.org_id}/telephony/calls/{created[0]['id']}",
        headers=headers(), json={"status": "queued", "approval_id": approval_id},
    )
    assert accepted.status_code == 200, accepted.text



def test_outbound_call_rejects_stale_founder_approval(client):
    response = client.post(f"/v1/orgs/{client.org_id}/telephony/calls", headers=headers(), json={
        "workspace_id": client.ws_id, "direction": "outbound",
        "phone_number": "+919999999999", "contact_id": client.contact_id,
    })
    assert response.status_code == 201, response.text
    approval_id = client.approve_call(
        response.json(),
        decided_at=datetime.now(timezone.utc) - timedelta(minutes=16),
    )
    blocked = client.patch(
        f"/v1/orgs/{client.org_id}/telephony/calls/{response.json()['id']}",
        headers=headers(), json={"status": "queued", "approval_id": approval_id},
    )
    assert blocked.status_code == 409
    assert client.approval_evidence(approval_id) == (False, 0, 0)


def test_outbound_call_destination_must_match_consented_contact(client):
    response = client.post(f"/v1/orgs/{client.org_id}/telephony/calls", headers=headers(), json={
        "workspace_id": client.ws_id, "direction": "outbound",
        "phone_number": "+918888888888", "contact_id": client.contact_id,
    })
    assert response.status_code == 201, response.text
    approval_id = client.approve_call(response.json())
    blocked = client.patch(
        f"/v1/orgs/{client.org_id}/telephony/calls/{response.json()['id']}",
        headers=headers(), json={"status": "queued", "approval_id": approval_id},
    )
    assert blocked.status_code == 403


def test_cross_workspace_lead_reference_rejected(client):
    r = client.post(f"/v1/orgs/{client.org_id}/telephony/calls", headers=headers(), json={
        "workspace_id": client.ws_id, "direction": "inbound", "phone_number": "+919999999999",
        "lead_id": client.foreign_lead_id
    })
    assert r.status_code == 404


def test_terminal_call_cannot_be_mutated(client):
    r = client.post(f"/v1/orgs/{client.org_id}/telephony/calls", headers=headers(), json={
        "workspace_id": client.ws_id, "direction": "inbound", "phone_number": "+919999999999"
    })
    call_id = r.json()["id"]
    r = client.patch(f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}", headers=headers(), json={"status": "in_progress"})
    assert r.status_code == 200
    r = client.patch(f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}", headers=headers(), json={"status": "completed"})
    assert r.status_code == 200
    r = client.patch(f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}", headers=headers(), json={"status": "failed"})
    assert r.status_code == 409


def test_outbound_queue_locks_consent_and_suppression_records(client, monkeypatch):
    locked_models = set()
    original = Query.with_for_update

    def track_lock(query, *args, **kwargs):
        entity = query.column_descriptions[0].get("entity")
        if entity is not None:
            locked_models.add(entity)
        return original(query, *args, **kwargs)

    monkeypatch.setattr(Query, "with_for_update", track_lock)
    created = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls",
        headers=headers(),
        json={
            "workspace_id": client.ws_id,
            "direction": "outbound",
            "phone_number": "+919999999999",
            "lead_id": client.lead_id,
            "contact_id": client.contact_id,
            "purpose": "Requested discovery callback",
        },
    )
    assert created.status_code == 201, created.text
    approval_id = client.approve_call(created.json())

    queued = client.patch(
        f"/v1/orgs/{client.org_id}/telephony/calls/{created.json()['id']}",
        headers=headers(),
        json={"status": "queued", "approval_id": approval_id},
    )
    assert queued.status_code == 200, queued.text
    assert Contact in locked_models
    assert Lead in locked_models



def test_call_creation_cannot_self_assert_recording_consent(client):
    response = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls",
        headers=headers(),
        json={
            "workspace_id": client.ws_id,
            "direction": "inbound",
            "phone_number": "+919999999999",
            "recording_consent": "granted",
        },
    )
    assert response.status_code == 422


def test_transcript_requires_auditable_recording_consent_and_honors_withdrawal(client):
    created = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls",
        headers=headers(),
        json={
            "workspace_id": client.ws_id,
            "direction": "inbound",
            "phone_number": "+919999999999",
        },
    )
    assert created.status_code == 201, created.text
    call_id = created.json()["id"]
    transcript_body = {"transcript_text": "Client requested an automation consultation."}

    blocked = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}/transcripts",
        headers=headers(),
        json=transcript_body,
    )
    assert blocked.status_code == 403

    consented = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}/recording-consent",
        headers=headers(),
        json={
            "status": "granted",
            "source": "verbal",
            "evidence_reference": "consent-evidence:call-001",
        },
    )
    assert consented.status_code == 200, consented.text

    accepted = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}/transcripts",
        headers=headers(),
        json=transcript_body,
    )
    assert accepted.status_code == 201, accepted.text

    withdrawn = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}/recording-consent",
        headers=headers(),
        json={
            "status": "withdrawn",
            "source": "verbal",
            "evidence_reference": "consent-evidence:call-002",
        },
    )
    assert withdrawn.status_code == 200, withdrawn.text

    rejected_after_withdrawal = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}/transcripts",
        headers=headers(),
        json=transcript_body,
    )
    assert rejected_after_withdrawal.status_code == 403

    hidden_after_withdrawal = client.get(
        f"/v1/orgs/{client.org_id}/telephony/calls/{call_id}/transcripts",
        headers=headers(),
    )
    assert hidden_after_withdrawal.status_code == 403



def test_recording_consent_evidence_reference_cannot_be_blank(client):
    created = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls",
        headers=headers(),
        json={
            "workspace_id": client.ws_id,
            "direction": "inbound",
            "phone_number": "+919999999999",
        },
    )
    assert created.status_code == 201, created.text
    rejected = client.post(
        f"/v1/orgs/{client.org_id}/telephony/calls/{created.json()['id']}/recording-consent",
        headers=headers(),
        json={
            "status": "granted",
            "source": "verbal",
            "evidence_reference": "   ",
        },
    )
    assert rejected.status_code == 422
