from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Approval, ApprovalStatus, Organization, User, Workspace
from app.domain_models import Contact, Lead
from app.telephony.models import CallSession
from app.telephony.dispatch import create_telephony_dispatch_handler
from app.telephony.providers.base import MockTelephonyProvider
from app.outbox_service import OutboxMessage
import app.domain_models  # noqa: F401
import app.telephony.models  # noqa: F401


@pytest.fixture()
def telephony_dispatch_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    db = factory()
    user = User(email="dispatch-owner@example.test")
    org = Organization(name="Dispatch")
    db.add_all([user, org]); db.flush()
    workspace = Workspace(org_id=org.id, name="Dispatch", created_by=user.id)
    db.add(workspace); db.flush()
    lead = Lead(org_id=org.id, workspace_id=workspace.id, company_name="Acme", created_by=user.id)
    contact = Contact(
        org_id=org.id, workspace_id=workspace.id, first_name="Ada",
        phone="+919999999999", phone_call_consent_status="granted",
        phone_call_consent_source="written",
        phone_call_consent_recorded_at=datetime.now(timezone.utc),
        created_by=user.id,
    )
    db.add_all([lead, contact]); db.flush()
    call = CallSession(
        org_id=org.id, workspace_id=workspace.id, lead_id=lead.id,
        contact_id=contact.id, direction="outbound", status="queued",
        phone_number=contact.phone, purpose="Requested callback",
        recording_consent="not_requested", created_by=user.id,
    )
    db.add(call); db.flush()
    approval = Approval(
        org_id=org.id, workspace_id=workspace.id,
        action_type="telephony.outbound_call", idempotency_key="approve-"+call.id,
        resource_id=call.id,
        request_payload={"call_id":call.id,"phone_number":call.phone_number,
                         "contact_id":contact.id,"lead_id":lead.id,"purpose":call.purpose},
        status=ApprovalStatus.approved, requested_by=user.id, decided_by=user.id,
        decided_at=datetime.now(timezone.utc), consumed_at=datetime.now(timezone.utc),
        consumed_by=user.id,
    )
    db.add(approval); db.commit()
    ids = (org.id, workspace.id, lead.id, contact.id, call.id)
    db.close()
    yield factory, ids
    Base.metadata.drop_all(engine); engine.dispose()


def _event(ids):
    org_id, workspace_id, _, _, call_id = ids
    return OutboxMessage(
        id="event-"+call_id, org_id=org_id, workspace_id=workspace_id,
        event_type="telephony.call_status_changed", schema_version=1,
        aggregate_type="call", aggregate_id=call_id,
        idempotency_key="call-queued:"+call_id,
        payload={"status":"queued","outcome":""}, attempts=1,
    )


def test_dispatch_revalidates_and_idempotently_persists_provider_acceptance(telephony_dispatch_db):
    factory, ids = telephony_dispatch_db
    provider = MockTelephonyProvider()
    handler = create_telephony_dispatch_handler(session_factory=factory, provider=provider)
    handler(_event(ids))
    handler(_event(ids))
    with factory() as db:
        call = db.query(CallSession).filter_by(id=ids[4]).one()
        assert call.status == "ringing"
        assert call.provider == "mock_telephony"
        assert call.provider_call_id.startswith("mock-call-")


def test_dispatch_blocks_withdrawn_consent_before_provider_call(telephony_dispatch_db):
    factory, ids = telephony_dispatch_db
    provider = MockTelephonyProvider()
    with factory() as db:
        contact = db.query(Contact).filter_by(id=ids[3]).one()
        contact.phone_call_consent_status = "withdrawn"
        db.commit()
    handler = create_telephony_dispatch_handler(session_factory=factory, provider=provider)
    with pytest.raises(ValueError, match="consent"):
        handler(_event(ids))
    assert provider._accepted == {}


def test_dispatch_blocks_expired_founder_approval(telephony_dispatch_db):
    factory, ids = telephony_dispatch_db
    provider = MockTelephonyProvider()
    with factory() as db:
        approval = db.query(Approval).filter_by(resource_id=ids[4]).one()
        approval.decided_at = datetime.now(timezone.utc) - timedelta(minutes=20)
        db.commit()
    handler = create_telephony_dispatch_handler(session_factory=factory, provider=provider)
    with pytest.raises(ValueError, match="expired"):
        handler(_event(ids))
    assert provider._accepted == {}
