import hashlib
import hmac
import json
import time
import pytest
import uuid
from datetime import datetime, timezone
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import Principal, get_principal
from app.config import settings
from app.db import Base, get_db, set_rls_context
from app.models import Approval, ApprovalStatus, FounderAuthority, Membership, Organization, Role, User, Workspace, WorkspaceGrant
from app.telephony.models import OutboxEvent
from app.domain_models import Contact, Lead
import app.domain_models  # noqa: F401
import app.operations_models  # noqa: F401
import app.telephony.models  # noqa: F401
import app.workforce_models  # noqa: F401
from app.outreach.models import OutboundMessage, OutboundMessageEvent, OutboundSender, CommunicationBlock, CommunicationConsent
import app.outreach.models  # noqa: F401
from app.outreach.routes import router
from app.outreach.provider_webhooks import router as provider_webhook_router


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
    founder = User(email="outreach-founder@example.test", display_name="Founder")
    org = Organization(name="Outreach Test Org")
    other_org = Organization(name="Other Outreach Org")
    db.add_all([founder, org, other_org])
    db.flush()
    ws = Workspace(id="outreach-ws", org_id=org.id, name="Workspace")
    other_ws = Workspace(id="other-outreach-ws", org_id=other_org.id, name="Other")
    db.add_all([ws, other_ws])
    db.add(Membership(org_id=org.id, user_id=founder.id, role=Role.owner))
    db.add(FounderAuthority(org_id=org.id, user_id=founder.id, grant_source="test"))
    db.add(WorkspaceGrant(
        org_id=org.id, workspace_id=ws.id,
        user_id=founder.id, granted_by=founder.id,
    ))
    db.flush()
    contact = Contact(
        org_id=org.id, workspace_id=ws.id, first_name="Asha",
        email="asha@example.test", created_by=founder.id,
    )
    foreign_contact = Contact(
        org_id=other_org.id, workspace_id=other_ws.id, first_name="Foreign",
        email="foreign@example.test", created_by=founder.id,
    )
    db.add_all([contact, foreign_contact])
    db.flush()
    lead = Lead(
        org_id=org.id, workspace_id=ws.id, contact_id=contact.id,
        company_name="Acme", email=contact.email, source="referral",
        stage="qualified", score=80, created_by=founder.id,
    )
    db.add(lead)
    db.commit()

    app = FastAPI()
    app.include_router(router)
    app.include_router(provider_webhook_router)
    principal = {"user": founder}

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
    test_client.set_principal = lambda selected_user: principal.update(user=selected_user)
    test_client.org_id = org.id
    test_client.ws_id = ws.id
    test_client.other_ws_id = other_ws.id
    test_client.user_id = founder.id
    test_client.contact_id = contact.id
    test_client.foreign_contact_id = foreign_contact.id
    test_client.lead_id = lead.id
    test_client.session_factory = TestingSession
    test_client.founder = founder
    yield test_client
    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def auth():
    return {"Authorization": "Bearer test"}


def _approved_outreach_action(client, resource_id, request_payload):
    db = client.session_factory()
    try:
        approval = Approval(
            org_id=client.org_id, workspace_id=client.ws_id,
            action_type="external_communication.sensitive", resource_id=resource_id,
            idempotency_key=f"outreach-approval-{uuid.uuid4().hex}",
            request_payload=request_payload, status=ApprovalStatus.approved,
            requested_by=client.founder.id, decided_by=client.founder.id,
        )
        db.add(approval)
        db.commit()
        return approval.id
    finally:
        db.close()


def _release_block(client, block_id, note):
    db = client.session_factory()
    try:
        block = db.query(CommunicationBlock).filter_by(
            id=block_id, org_id=client.org_id, workspace_id=client.ws_id,
        ).one()
        latest = db.query(CommunicationConsent).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            contact_id=block.contact_id, channel=block.channel,
        ).order_by(CommunicationConsent.recorded_at.desc()).first()
        payload = {
            "operation": "release_communication_block", "block_id": block.id,
            "contact_id": block.contact_id, "channel": block.channel,
            "reason": block.reason, "consent_id": latest.id,
            "consent_status": latest.status,
            "consent_recorded_at": latest.recorded_at.isoformat(),
            "note": note.strip(),
        }
    finally:
        db.close()
    approval_id = _approved_outreach_action(client, block_id, payload)
    return client.post(
        "/v1/orgs/" + client.org_id + "/outreach/blocks/" + block_id + "/release",
        params={"approval_id": approval_id}, headers=auth(), json={"note": note},
    )


def _create_sender(client, email="hello@example.test", max_per_hour=10):
    response = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/senders",
        headers=auth(), json={
            "workspace_id": client.ws_id, "display_name": "Agency Team",
            "email_address": email, "max_per_hour": max_per_hour, "max_per_day": 50,
        },
    )
    assert response.status_code == 201, response.text
    sender_id = response.json()["id"]
    db = client.session_factory()
    try:
        sender = db.query(OutboundSender).filter_by(id=sender_id).one()
        payload = {
            "operation": "activate_outbound_sender", "sender_id": sender.id,
            "max_per_hour": sender.max_per_hour, "max_per_day": sender.max_per_day,
        }
    finally:
        db.close()
    approval_id = _approved_outreach_action(client, sender_id, payload)
    active = client.patch(
        "/v1/orgs/" + client.org_id + "/outreach/senders/" + sender_id + "/status",
        params={"approval_id": approval_id}, headers=auth(), json={"status": "active"},
    )
    assert active.status_code == 200, active.text
    return sender_id


def _record_consent(client, status="granted", evidence="consent-form-001", contact_id=None):
    return client.post(
        "/v1/orgs/" + client.org_id + "/outreach/consents",
        headers=auth(), json={
            "workspace_id": client.ws_id, "contact_id": contact_id or client.contact_id,
            "channel": "email", "status": status,
            "legal_basis": "consent" if status != "legitimate_interest_reviewed" else "legitimate_interest",
            "source": "website consent form",
            "evidence_reference": evidence,
            "review_note": "Founder reviewed source and scope for this contact." if status == "legitimate_interest_reviewed" else "",
        },
    )


def _create_message(client, sender_id, subject="Project discovery", contact_id=None, lead_id=None):
    response = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages",
        headers=auth(), json={
            "workspace_id": client.ws_id, "sender_id": sender_id,
            "contact_id": contact_id or client.contact_id,
            "lead_id": client.lead_id if lead_id is None else lead_id,
            "subject": subject,
            "body": "Hello Asha, I would like to understand your team's workflow challenges.",
            "purpose": "Founder-reviewed business development follow-up",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _approve_message(client, message_id):
    submitted = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages/" + message_id + "/submit-for-approval",
        headers=auth(),
    )
    assert submitted.status_code == 200, submitted.text
    approval_id = submitted.json()["approval_id"]
    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        approval.status = ApprovalStatus.approved
        approval.decided_by = client.user_id
        approval.decided_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()
    return approval_id


def _queue_message(client, message_id):
    approval_id = _approve_message(client, message_id)
    queued = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages/" + message_id + "/queue",
        headers=auth(),
    )
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "queued"
    assert queued.json()["sent_at"] is None
    assert queued.json()["provider_message_id"] is None
    return approval_id



def test_outreach_queue_rejects_message_body_mutated_after_approval(client):
    sender_id = _create_sender(client)
    assert _record_consent(client).status_code == 201
    message_id = _create_message(client, sender_id, "Approved subject")
    approval_id = _approve_message(client, message_id)

    db = client.session_factory()
    try:
        message = db.query(OutboundMessage).filter_by(id=message_id).one()
        message.body = "Changed content that the founder did not approve."
        db.commit()
    finally:
        db.close()

    queued = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages/" + message_id + "/queue",
        headers=auth(),
    )
    assert queued.status_code == 403, queued.text

    db = client.session_factory()
    try:
        message = db.query(OutboundMessage).filter_by(id=message_id).one()
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert message.status == "pending_approval"
        assert message.queued_at is None
        assert approval.consumed_at is None
        assert db.query(OutboxEvent).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            event_type="outreach.message_queued", aggregate_type="outbound_message",
            aggregate_id=message_id,
        ).count() == 0
    finally:
        db.close()

def test_founder_approved_outreach_queue_and_reply_stop(client):
    sender_id = _create_sender(client)
    consent = _record_consent(client)
    assert consent.status_code == 201, consent.text

    first = _create_message(client, sender_id, "First message")
    second = _create_message(client, sender_id, "Follow-up message")
    _queue_message(client, first)
    _queue_message(client, second)

    event = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages/" + first + "/events",
        headers=auth(), json={
            "event_type": "reply", "source": "manual",
            "external_event_id": "inbound-reply-001",
            "note": "Prospect replied and asked for a meeting.",
        },
    )
    assert event.status_code == 201, event.text

    db = client.session_factory()
    try:
        first_row = db.query(OutboundMessage).filter_by(id=first).one()
        second_row = db.query(OutboundMessage).filter_by(id=second).one()
        block = db.query(CommunicationBlock).filter_by(
            contact_id=client.contact_id, channel="email",
        ).one()
        assert first_row.status == "replied"
        assert second_row.status == "cancelled"
        assert second_row.stop_reason == "reply"
        assert block.status == "active"
        assert block.reason == "reply"
    finally:
        db.close()

    blocked_message = _create_message(client, sender_id, "Another follow-up")
    blocked = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages/" + blocked_message + "/submit-for-approval",
        headers=auth(),
    )
    assert blocked.status_code == 403

    released = _release_block(
        client, block.id, "Founder reviewed the reply and approved a new conversation."
    )
    assert released.status_code == 200, released.text
    assert released.json()["status"] == "released"

    provider = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages/" + first + "/events",
        headers=auth(), json={"event_type": "reply", "source": "provider"},
    )
    assert provider.status_code == 409 or provider.status_code == 403


def test_communication_block_reason_cannot_be_weakened_by_later_events(client):
    from app.outreach.routes import _activate_block

    db = client.session_factory()
    try:
        block = _activate_block(
            db, client.org_id, client.ws_id, client.contact_id,
            "email", "opt_out", "provider", "Unsubscribed", client.user_id,
        )
        db.commit()
        block = _activate_block(
            db, client.org_id, client.ws_id, client.contact_id,
            "email", "reply", "provider", "A reply was received", client.user_id,
        )
        assert block.status == "active"
        assert block.reason == "opt_out"
        assert block.source == "provider"
        assert block.note == "Unsubscribed"

        block = _activate_block(
            db, client.org_id, client.ws_id, client.contact_id,
            "email", "manual", "founder", "Founder suppression", client.user_id,
        )
        db.commit()
        block = _activate_block(
            db, client.org_id, client.ws_id, client.contact_id,
            "email", "bounce", "provider", "Provider bounce", client.user_id,
        )
        assert block.reason == "manual"
        assert block.source == "founder"

        block.status = "released"
        block.released_by = client.user_id
        block.released_at = datetime.now(timezone.utc)
        db.commit()
        block = _activate_block(
            db, client.org_id, client.ws_id, client.contact_id,
            "email", "reply", "provider", "New reply after release", client.user_id,
        )
        assert block.status == "active"
        assert block.reason == "reply"
        assert block.note == "New reply after release"
    finally:
        db.close()


def test_opt_out_creates_persistent_block_until_new_consent(client):
    sender_id = _create_sender(client)
    assert _record_consent(client).status_code == 201
    message_id = _create_message(client, sender_id)
    _queue_message(client, message_id)

    event = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages/" + message_id + "/events",
        headers=auth(), json={
            "event_type": "opt_out", "source": "manual",
            "external_event_id": "unsubscribe-001", "note": "Contact requested no further email.",
        },
    )
    assert event.status_code == 201, event.text

    db = client.session_factory()
    try:
        block = db.query(CommunicationBlock).filter_by(contact_id=client.contact_id, channel="email").one()
        consent = db.query(CommunicationConsent).filter_by(contact_id=client.contact_id, channel="email").order_by(CommunicationConsent.recorded_at.desc()).first()
        assert block.status == "active" and block.reason == "opt_out"
        assert consent.status == "withdrawn"
    finally:
        db.close()

    early_release = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/blocks/" + block.id + "/release",
        headers=auth(), json={"note": "Attempt without fresh consent evidence."},
    )
    assert early_release.status_code == 403

    new_consent = _record_consent(client, status="granted", evidence="new-consent-after-optout")
    assert new_consent.status_code == 201, new_consent.text
    missing_approval = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/blocks/" + block.id + "/release",
        headers=auth(), json={"note": "Fresh consent but no approval record."},
    )
    assert missing_approval.status_code == 403
    released = _release_block(
        client, block.id, "Fresh consent evidence reviewed by founder."
    )
    assert released.status_code == 200, released.text


def test_sender_activation_requires_matching_founder_approval(client):
    created = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/senders",
        headers=auth(), json={
            "workspace_id": client.ws_id, "display_name": "Draft Sender",
            "email_address": "draft-sender@example.test", "max_per_hour": 5, "max_per_day": 20,
        },
    )
    assert created.status_code == 201, created.text
    sender_id = created.json()["id"]
    denied = client.patch(
        "/v1/orgs/" + client.org_id + "/outreach/senders/" + sender_id + "/status",
        headers=auth(), json={"status": "active"},
    )
    assert denied.status_code == 403
    db = client.session_factory()
    try:
        assert db.query(OutboundSender).filter_by(id=sender_id).one().status == "draft"
    finally:
        db.close()


def test_consumed_sender_approval_cannot_be_reused_after_pause(client):
    created = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/senders",
        headers=auth(), json={
            "workspace_id": client.ws_id, "display_name": "Single Use Sender",
            "email_address": "single-use@example.test", "max_per_hour": 5, "max_per_day": 20,
        },
    )
    assert created.status_code == 201, created.text
    sender_id = created.json()["id"]
    payload = {
        "operation": "activate_outbound_sender", "sender_id": sender_id,
        "max_per_hour": 5, "max_per_day": 20,
    }
    approval_id = _approved_outreach_action(client, sender_id, payload)
    activated = client.patch(
        "/v1/orgs/" + client.org_id + "/outreach/senders/" + sender_id + "/status",
        params={"approval_id": approval_id}, headers=auth(), json={"status": "active"},
    )
    assert activated.status_code == 200, activated.text

    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.consumed_at is not None
        assert approval.consumed_by == client.user_id
    finally:
        db.close()

    paused = client.patch(
        "/v1/orgs/" + client.org_id + "/outreach/senders/" + sender_id + "/status",
        headers=auth(), json={"status": "paused"},
    )
    assert paused.status_code == 200, paused.text
    reused = client.patch(
        "/v1/orgs/" + client.org_id + "/outreach/senders/" + sender_id + "/status",
        params={"approval_id": approval_id}, headers=auth(), json={"status": "active"},
    )
    assert reused.status_code == 409

    db = client.session_factory()
    try:
        assert db.query(OutboundSender).filter_by(id=sender_id).one().status == "paused"
    finally:
        db.close()


def test_sender_rate_limit_workspace_isolation_and_founder_controls(client):
    sender_id = _create_sender(client, email="limited@example.test", max_per_hour=1)
    assert _record_consent(client).status_code == 201
    first = _create_message(client, sender_id, "Rate limited first")
    _queue_message(client, first)

    second = _create_message(client, sender_id, "Rate limited second")
    limited = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages/" + second + "/submit-for-approval",
        headers=auth(),
    )
    assert limited.status_code == 429

    foreign = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/messages",
        headers=auth(), json={
            "workspace_id": client.ws_id, "sender_id": sender_id,
            "contact_id": client.foreign_contact_id,
            "subject": "Foreign contact", "body": "This must not cross workspaces.",
        },
    )
    assert foreign.status_code == 404

    db = client.session_factory()
    try:
        operator = User(email="outreach-operator@example.test", display_name="Operator")
        db.add(operator)
        db.flush()
        db.add(Membership(org_id=client.org_id, user_id=operator.id, role=Role.operator))
        db.add(WorkspaceGrant(
            org_id=client.org_id, workspace_id=client.ws_id,
            user_id=operator.id, granted_by=client.user_id,
        ))
        db.commit()
        client.set_principal(operator)
    finally:
        db.close()

    new_sender = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/senders",
        headers=auth(), json={
            "workspace_id": client.ws_id, "display_name": "Unapproved Sender",
            "email_address": "unapproved@example.test",
        },
    )
    assert new_sender.status_code == 201
    denied = client.patch(
        "/v1/orgs/" + client.org_id + "/outreach/senders/" + new_sender.json()["id"] + "/status",
        headers=auth(), json={"status": "active"},
    )
    assert denied.status_code == 403
    consent_denied = client.post(
        "/v1/orgs/" + client.org_id + "/outreach/consents",
        headers=auth(), json={
            "workspace_id": client.ws_id, "contact_id": client.contact_id,
            "channel": "email", "status": "granted", "legal_basis": "consent",
            "source": "operator", "evidence_reference": "not-authorized",
        },
    )
    assert consent_denied.status_code == 403



def test_reply_stops_queued_followups_to_other_contacts_at_same_company(client):
    sender_id = _create_sender(client)
    assert _record_consent(client).status_code == 201

    db = client.session_factory()
    try:
        second_contact = Contact(
            org_id=client.org_id, workspace_id=client.ws_id,
            first_name="Ravi", email="ravi@example.test", created_by=client.user_id,
        )
        db.add(second_contact)
        db.flush()
        second_lead = Lead(
            org_id=client.org_id, workspace_id=client.ws_id,
            contact_id=second_contact.id, company_name="  ACME  ",
            email=second_contact.email, source="referral", stage="qualified",
            score=70, created_by=client.user_id,
        )
        db.add(second_lead)
        db.commit()
        second_contact_id = second_contact.id
        second_lead_id = second_lead.id
    finally:
        db.close()

    assert _record_consent(
        client, evidence="consent-form-002", contact_id=second_contact_id
    ).status_code == 201

    first_message = _create_message(
        client, sender_id, "First contact", contact_id=client.contact_id,
        lead_id=client.lead_id,
    )
    second_message = _create_message(
        client, sender_id, "Second contact", contact_id=second_contact_id,
        lead_id=second_lead_id,
    )
    _queue_message(client, first_message)
    _queue_message(client, second_message)

    response = client.post(
        f"/v1/orgs/{client.org_id}/outreach/messages/{first_message}/events",
        headers=auth(),
        json={"event_type": "reply", "source": "manual", "note": "Prospect replied."},
    )
    assert response.status_code == 201, response.text

    db = client.session_factory()
    try:
        first = db.query(OutboundMessage).filter_by(id=first_message).one()
        second = db.query(OutboundMessage).filter_by(id=second_message).one()
        assert first.status == "replied"
        assert second.status == "cancelled"
        assert second.stop_reason == "reply"
        # A reply is not an opt-out: other company contacts are not globally blocked.
        assert db.query(CommunicationBlock).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            contact_id=second_contact_id, channel="email", status="active",
        ).count() == 0
    finally:
        db.close()


def _signed_provider_event(event, *, secret, key_id, timestamp=None):
    timestamp = str(timestamp if timestamp is not None else int(time.time()))
    raw = json.dumps(event, separators=(",", ":"), sort_keys=True).encode()
    signature = hmac.new(
        secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256
    ).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-AgencyOS-Timestamp": timestamp,
        "X-AgencyOS-Key-Id": key_id,
        "X-AgencyOS-Signature": signature,
        "Idempotency-Key": f"outreach-email:{event['provider']}:{event['event_id']}",
    }
    return raw, headers


def test_signed_provider_reply_event_is_idempotent_and_stops_company_followups(client, monkeypatch):
    sender_id = _create_sender(client)
    assert _record_consent(client).status_code == 201

    db = client.session_factory()
    try:
        second_contact = Contact(
            org_id=client.org_id, workspace_id=client.ws_id,
            first_name="Ravi", email="ravi@example.test", created_by=client.user_id,
        )
        db.add(second_contact)
        db.flush()
        second_lead = Lead(
            org_id=client.org_id, workspace_id=client.ws_id,
            contact_id=second_contact.id, company_name="ACME",
            email=second_contact.email, source="referral", stage="qualified",
            score=70, created_by=client.user_id,
        )
        db.add(second_lead)
        db.commit()
        second_contact_id = second_contact.id
        second_lead_id = second_lead.id
    finally:
        db.close()

    assert _record_consent(
        client, evidence="consent-form-003", contact_id=second_contact_id
    ).status_code == 201

    first_message = _create_message(
        client, sender_id, "Provider reply", contact_id=client.contact_id,
        lead_id=client.lead_id,
    )
    second_message = _create_message(
        client, sender_id, "Company follow-up", contact_id=second_contact_id,
        lead_id=second_lead_id,
    )
    _queue_message(client, first_message)
    _queue_message(client, second_message)

    db = client.session_factory()
    try:
        first = db.query(OutboundMessage).filter_by(id=first_message).one()
        first.provider_message_id = "provider-message-123"
        db.commit()
    finally:
        db.close()

    secret = "webhook-secret-" + ("x" * 40)
    key_id = "agency-mail-key"
    monkeypatch.setattr(settings, "outreach_email_webhooks_enabled", True)
    monkeypatch.setattr(settings, "outreach_email_webhook_secret", secret)
    monkeypatch.setattr(settings, "outreach_email_webhook_key_id", key_id)
    monkeypatch.setattr(settings, "outreach_email_webhook_org_id", client.org_id)
    monkeypatch.setattr(settings, "outreach_email_webhook_workspace_id", client.ws_id)
    monkeypatch.setattr(settings, "outreach_email_webhook_provider", "example_mail")

    event = {
        "event_id": "evt_reply_12345",
        "provider": "example_mail",
        "event_type": "reply",
        "message_id": first_message,
        "provider_message_id": "provider-message-123",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
    raw, headers = _signed_provider_event(event, secret=secret, key_id=key_id)
    response = client.post(
        "/v1/integrations/outreach/email/webhooks",
        content=raw, headers=headers,
    )
    assert response.status_code == 202, response.text
    assert response.json() == {"accepted": True, "duplicate": False}

    replay = client.post(
        "/v1/integrations/outreach/email/webhooks",
        content=raw, headers=headers,
    )
    assert replay.status_code == 202, replay.text
    assert replay.json() == {"accepted": True, "duplicate": True}

    db = client.session_factory()
    try:
        first = db.query(OutboundMessage).filter_by(id=first_message).one()
        second = db.query(OutboundMessage).filter_by(id=second_message).one()
        event_row = db.query(OutboundMessageEvent).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            external_event_id="evt_reply_12345",
        ).one()
        assert first.status == "replied"
        assert second.status == "cancelled"
        assert event_row.source == "provider"
        assert event_row.recorded_by == client.user_id
        assert event_row.payload["integration_actor"] == "signed_provider_webhook"
        assert db.query(CommunicationBlock).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            contact_id=second_contact_id, channel="email", status="active",
        ).count() == 0
    finally:
        db.close()


def test_signed_provider_webhook_rejects_tampering_and_is_disabled_by_default(client, monkeypatch):
    monkeypatch.setattr(settings, "outreach_email_webhooks_enabled", False)
    disabled = client.post("/v1/integrations/outreach/email/webhooks", content=b"{}")
    assert disabled.status_code == 404

    secret = "webhook-secret-" + ("x" * 40)
    key_id = "agency-mail-key"
    monkeypatch.setattr(settings, "outreach_email_webhooks_enabled", True)
    monkeypatch.setattr(settings, "outreach_email_webhook_secret", secret)
    monkeypatch.setattr(settings, "outreach_email_webhook_key_id", key_id)
    monkeypatch.setattr(settings, "outreach_email_webhook_org_id", client.org_id)
    monkeypatch.setattr(settings, "outreach_email_webhook_workspace_id", client.ws_id)
    monkeypatch.setattr(settings, "outreach_email_webhook_provider", "example_mail")

    event = {
        "event_id": "evt_tamper_123",
        "provider": "example_mail",
        "event_type": "delivered",
        "message_id": "not-a-real-message",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
    raw, headers = _signed_provider_event(event, secret=secret, key_id=key_id)
    tampered = raw.replace(b"delivered", b"failed")
    response = client.post(
        "/v1/integrations/outreach/email/webhooks",
        content=tampered, headers=headers,
    )
    assert response.status_code == 401

def test_signed_provider_event_id_replay_with_changed_content_is_rejected_without_mutation(client, monkeypatch):
    sender_id = _create_sender(client)
    assert _record_consent(client).status_code == 201
    message_id = _create_message(client, sender_id, "Provider delivery")
    _queue_message(client, message_id)

    secret = "webhook-secret-" + ("x" * 40)
    key_id = "agency-mail-key"
    monkeypatch.setattr(settings, "outreach_email_webhooks_enabled", True)
    monkeypatch.setattr(settings, "outreach_email_webhook_secret", secret)
    monkeypatch.setattr(settings, "outreach_email_webhook_key_id", key_id)
    monkeypatch.setattr(settings, "outreach_email_webhook_org_id", client.org_id)
    monkeypatch.setattr(settings, "outreach_email_webhook_workspace_id", client.ws_id)
    monkeypatch.setattr(settings, "outreach_email_webhook_provider", "example_mail")

    event = {
        "event_id": "evt_delivery_12345",
        "provider": "example_mail",
        "event_type": "delivered",
        "message_id": message_id,
        "provider_message_id": "provider-message-1",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
    raw, headers = _signed_provider_event(event, secret=secret, key_id=key_id)
    first = client.post("/v1/integrations/outreach/email/webhooks", content=raw, headers=headers)
    assert first.status_code == 202

    changed = dict(event, provider_message_id="provider-message-2")
    changed_raw, changed_headers = _signed_provider_event(changed, secret=secret, key_id=key_id)
    replay = client.post(
        "/v1/integrations/outreach/email/webhooks",
        content=changed_raw, headers=changed_headers,
    )
    assert replay.status_code == 409

    db = client.session_factory()
    try:
        message = db.query(OutboundMessage).filter_by(id=message_id).one()
        assert message.provider_message_id == "provider-message-1"
        assert db.query(OutboundMessageEvent).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            external_event_id="evt_delivery_12345",
        ).count() == 1
    finally:
        db.close()


def test_email_provider_webhook_keyring_isolates_workspace_bindings():
    import json
    from types import SimpleNamespace
    from app.outreach.provider_webhooks import resolve_email_provider_webhook_binding

    keyring = {
        "client-a-mail": {
            "secret": "a" * 40, "org_id": "org-a",
            "workspace_id": "workspace-a", "provider": "mail_a",
        },
        "client-b-mail": {
            "secret": "b" * 40, "org_id": "org-b",
            "workspace_id": "workspace-b", "provider": "mail_b",
        },
    }
    config = SimpleNamespace(
        outreach_email_webhook_keyring_json=json.dumps(keyring),
        outreach_email_webhook_key_id="legacy-key",
        outreach_email_webhook_secret="legacy-secret-" + ("x" * 40),
        outreach_email_webhook_org_id="legacy-org",
        outreach_email_webhook_workspace_id="legacy-workspace",
        outreach_email_webhook_provider="legacy_mail",
    )
    a = resolve_email_provider_webhook_binding("client-a-mail", config)
    b = resolve_email_provider_webhook_binding("client-b-mail", config)
    assert a["org_id"] == "org-a" and a["workspace_id"] == "workspace-a"
    assert b["org_id"] == "org-b" and b["workspace_id"] == "workspace-b"
    assert resolve_email_provider_webhook_binding("legacy-key", config) is None
    assert resolve_email_provider_webhook_binding("unknown-key", config) is None


def test_email_provider_webhook_keyring_does_not_fall_back_for_unknown_key():
    import json
    from types import SimpleNamespace
    from app.outreach.provider_webhooks import resolve_email_provider_webhook_binding

    config = SimpleNamespace(
        outreach_email_webhook_keyring_json=json.dumps({
            "known": {
                "secret": "k" * 40, "org_id": "org-a",
                "workspace_id": "workspace-a", "provider": "mail_a",
            }
        }),
        outreach_email_webhook_key_id="legacy",
        outreach_email_webhook_secret="l" * 40,
        outreach_email_webhook_org_id="legacy-org",
        outreach_email_webhook_workspace_id="legacy-workspace",
        outreach_email_webhook_provider="legacy_mail",
    )
    assert resolve_email_provider_webhook_binding("legacy", config) is None


def test_email_webhook_rejects_non_ascii_authentication_headers_without_raising():
    from app.outreach.provider_webhooks import (
        EmailProviderWebhookError, verify_email_provider_webhook,
    )

    secret = "s" * 40
    raw = b'{"event_id":"evt_header_123","provider":"example_mail","event_type":"delivered","message_id":"message-1","occurred_at":"2026-12-05T00:00:00+00:00"}'
    base = {
        "x-agencyos-timestamp": str(int(time.time())),
        "x-agencyos-key-id": "mail-key",
        "x-agencyos-signature": "a" * 64,
        "idempotency-key": "outreach-email:example_mail:evt_header_123",
    }
    for name, value in (
        ("x-agencyos-key-id", "mäl-key"),
        ("x-agencyos-timestamp", "１２３４"),
        ("idempotency-key", "outreach-email:example_mail:événement"),
    ):
        headers = dict(base, **{name: value})
        try:
            verify_email_provider_webhook(
                raw, headers, secret, expected_key_id="mail-key",
            )
        except EmailProviderWebhookError:
            pass
        else:
            raise AssertionError(f"non-ASCII authentication header accepted: {name}")


def test_outbound_dispatch_revalidates_approval_and_persists_provider_acceptance(client):
    from app.outbox_service import OutboxMessage
    from app.outreach.dispatch import create_outreach_message_handler
    from app.outreach.providers.base import EmailSendResult
    sender_id = _create_sender(client)
    assert _record_consent(client).status_code == 201
    message_id = _create_message(client, sender_id, "Approved dispatch")
    approval_id = _queue_message(client, message_id)
    db = client.session_factory()
    try:
        event = db.query(OutboxEvent).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            event_type="outreach.message_queued", aggregate_id=message_id,
        ).one()
        queued = OutboxMessage(
            id=event.id, org_id=event.org_id, workspace_id=event.workspace_id,
            event_type=event.event_type, schema_version=event.schema_version,
            aggregate_type=event.aggregate_type, aggregate_id=event.aggregate_id,
            idempotency_key=event.idempotency_key, payload=dict(event.payload), attempts=1,
        )
    finally:
        db.close()
    class FakeProvider:
        name = "test_mail"
        def __init__(self): self.requests = []
        def send(self, request):
            self.requests.append(request)
            return EmailSendResult(provider=self.name, provider_message_id="provider-message-accepted")
    provider = FakeProvider()
    handler = create_outreach_message_handler(session_factory=client.session_factory, provider=provider)
    handler(queued)
    handler(queued)
    db = client.session_factory()
    try:
        item = db.query(OutboundMessage).filter_by(id=message_id).one()
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert item.status == "sent"
        assert item.provider_message_id == "provider-message-accepted"
        assert item.sent_at is not None
        assert approval.consumed_at is not None
        assert len(provider.requests) == 1
        assert provider.requests[0].idempotency_key == event.idempotency_key
    finally:
        db.close()


def test_outbound_dispatch_refuses_send_after_contact_opt_out(client):
    from app.outbox_service import OutboxMessage
    from app.outreach.dispatch import create_outreach_message_handler
    sender_id = _create_sender(client)
    assert _record_consent(client).status_code == 201
    message_id = _create_message(client, sender_id, "Do not send after opt-out")
    _queue_message(client, message_id)
    db = client.session_factory()
    try:
        event = db.query(OutboxEvent).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            event_type="outreach.message_queued", aggregate_id=message_id,
        ).one()
        queued = OutboxMessage(
            id=event.id, org_id=event.org_id, workspace_id=event.workspace_id,
            event_type=event.event_type, schema_version=event.schema_version,
            aggregate_type=event.aggregate_type, aggregate_id=event.aggregate_id,
            idempotency_key=event.idempotency_key, payload=dict(event.payload), attempts=1,
        )
        from app.outreach.routes import _activate_block
        _activate_block(db, client.org_id, client.ws_id, client.contact_id,
            "email", "opt_out", "test", "Opted out before worker dispatch", client.user_id)
        db.commit()
    finally:
        db.close()
    class FakeProvider:
        name = "test_mail"
        def send(self, request):
            raise AssertionError("Provider must not be called after an opt-out")
    handler = create_outreach_message_handler(session_factory=client.session_factory, provider=FakeProvider())
    with pytest.raises(Exception):
        handler(queued)
