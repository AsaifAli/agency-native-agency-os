import pytest
from pathlib import Path
from datetime import datetime, timezone
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import Principal, get_principal
from app.db import Base, get_db, set_rls_context
from app.models import (
    Approval, ApprovalStatus, FounderAuthority, Membership, Organization,
    Role, User, Workspace, Task, WorkspaceGrant,
)
from app.domain_models import Project, Opportunity, Client
from app.operations_models import ServicePlaybook, ServiceOffering, Proposal, ContractRecord, ClientOnboarding, OnboardingChecklistItem, InvoiceRecord, PaymentReceipt, ScopeChangeRequest, TimeEntry, ProjectCost, RetainerServicePeriod, OperationalAlert
from app.operational_alert_routes import router as operational_alert_router
from app.models import AuditEvent
from app.operations_routes import router
from app.outbox_observability_routes import router as outbox_observability_router
from app.telephony.models import OutboxEvent


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    db = TestingSession()
    user = User(email="founder-ops@example.test", display_name="Founder")
    org = Organization(name="Operations Test Org")
    other_org = Organization(name="Other Org")
    db.add_all([user, org, other_org])
    db.flush()
    ws = Workspace(id="ops-ws", org_id=org.id, name="Workspace")
    other_ws = Workspace(id="ops-other-ws", org_id=other_org.id, name="Other")
    db.add_all([ws, other_ws])
    db.add_all([
        Membership(org_id=org.id, user_id=user.id, role=Role.owner),
        FounderAuthority(org_id=org.id, user_id=user.id, grant_source="test"),
        WorkspaceGrant(org_id=org.id, workspace_id=ws.id, user_id=user.id, granted_by=user.id),
    ])
    client = Client(
        org_id=org.id, workspace_id=ws.id, name="Acme Test Client",
        created_by=user.id,
    )
    db.add(client)
    db.flush()
    project = Project(
        org_id=org.id, workspace_id=ws.id, name="Build AI workflow",
        client_id=client.id,
        budget_minor=500000, contract_value_minor=1200000,
        estimated_hours=80, currency="INR", owner_user_id=user.id,
        due_date=datetime(2027, 1, 31, tzinfo=timezone.utc),
    )
    db.add(project)
    db.flush()
    opportunity = Opportunity(
        org_id=org.id, workspace_id=ws.id, client_id=client.id, title="AI workflow engagement",
        amount_minor=1500000, currency="INR", probability=60, owner_user_id=user.id,
    )
    db.add(opportunity)
    db.commit()

    app = FastAPI()
    app.include_router(router)
    app.include_router(operational_alert_router)
    app.include_router(outbox_observability_router)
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
    tc = TestClient(app)
    original_request = tc.request

    def workspace_scoped_request(method, url, **kwargs):
        url_text = str(url)
        params = kwargs.get("params")
        if "/v1/orgs/" in url_text and "workspace_id=" not in url_text:
            scoped_params = dict(params or {})
            scoped_params.setdefault("workspace_id", ws.id)
            kwargs["params"] = scoped_params
        return original_request(method, url, **kwargs)

    tc.request = workspace_scoped_request
    tc.set_principal = lambda selected_user: principal.update(user=selected_user)
    tc.org_id, tc.ws_id, tc.other_ws_id, tc.user_id, tc.project_id, tc.opportunity_id, tc.client_id = org.id, ws.id, other_ws.id, user.id, project.id, opportunity.id, client.id
    tc.session_factory = TestingSession
    yield tc
    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def headers():
    return {"Authorization": "Bearer test"}


def test_playbook_create_and_founder_activation(client):
    org, ws = client.org_id, client.ws_id
    created = client.post(f"/v1/orgs/{org}/operations/playbooks", headers=headers(), json={
        "workspace_id": ws, "title": "Enterprise RAG delivery",
        "service_line": "custom_ai_applications",
        "required_inputs": ["sample documents", "identity requirements"],
        "deliverables": ["retrieval API", "evaluation report"],
        "acceptance_criteria": ["citations verified", "tenant isolation tested"],
        "security_checks": ["PII review", "access control tests"],
    })
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "draft"
    activated = client.patch(
        f"/v1/orgs/{org}/operations/playbooks/{created.json()['id']}/status",
        headers=headers(), json={"status": "active"},
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["version"] == 2


def test_proposal_supports_one_time_and_retainer_engagement_terms(client):
    org, ws = client.org_id, client.ws_id
    base = {
        "workspace_id": ws, "opportunity_id": client.opportunity_id,
        "title": "Managed AI operations retainer", "service_line": "AI Engineering",
        "scope_summary": "Ongoing operation, monitoring and improvement of the agreed AI workflows.",
        "amount_minor": 950000, "currency": "INR",
    }
    invalid = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json={
        **base, "engagement_type": "retainer", "billing_frequency": "one_time",
        "term_months": 6, "included_hours_per_period": 40,
    })
    assert invalid.status_code == 422
    incomplete_period = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json={
        **base, "engagement_type": "retainer", "billing_frequency": "quarterly",
        "term_months": 5, "included_hours_per_period": 40,
    })
    assert incomplete_period.status_code == 422
    created = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json={
        **base, "engagement_type": "retainer", "billing_frequency": "monthly",
        "term_months": 6, "included_hours_per_period": 40,
        "rollover_hours": True, "support_response_hours": 8,
        "auto_renew": False,
    })
    assert created.status_code == 201, created.text
    payload = created.json()
    assert payload["engagement_type"] == "retainer"
    assert payload["billing_frequency"] == "monthly"
    assert payload["term_months"] == 6
    assert payload["included_hours_per_period"] == 40
    assert payload["rollover_hours"] is True
    assert payload["support_response_hours"] == 8
    assert payload["auto_renew"] is False
    one_time = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json={
        **base, "title": "One-time AI implementation",
    })
    assert one_time.status_code == 201, one_time.text
    assert one_time.json()["engagement_type"] == "one_time"
    assert one_time.json()["billing_frequency"] == "one_time"


def test_proposal_snapshots_active_service_offering(client):
    org, ws = client.org_id, client.ws_id
    created = client.post(f"/v1/orgs/{org}/operations/service-catalog", headers=headers(), json={
        "workspace_id": ws, "code": "ai-workflow-build", "name": "AI Workflow Build",
        "service_line": "AI Engineering",
        "description": "Design and implement a governed AI workflow for the client.",
        "pricing_model": "fixed", "indicative_price_minor": 1250000, "currency": "INR",
        "deliverables": ["Architecture", "Implementation"], "exclusions": ["Third-party fees"],
    })
    assert created.status_code == 201, created.text
    offering = created.json()
    activated = client.patch(
        f"/v1/orgs/{org}/operations/service-catalog/{offering['id']}/status",
        headers=headers(), json={"status": "active"},
    )
    assert activated.status_code == 200, activated.text
    proposal = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json={
        "workspace_id": ws, "opportunity_id": client.opportunity_id,
        "service_offering_id": offering["id"], "title": "AI workflow proposal",
        "service_line": "Ignored when catalogue offering is selected",
        "scope_summary": "Implement the agreed workflow and hand over the verified solution.",
        "amount_minor": 1400000, "currency": "INR",
    })
    assert proposal.status_code == 201, proposal.text
    payload = proposal.json()
    assert payload["service_offering_id"] == offering["id"]
    assert payload["service_line"] == "AI Engineering"
    assert payload["deliverables"] == ["Architecture", "Implementation"]
    assert payload["exclusions"] == ["Third-party fees"]
    assert payload["service_offering_snapshot"]["version"] == 1
    assert payload["service_offering_snapshot"]["indicative_price_minor"] == 1250000


def test_proposal_requires_single_use_founder_pricing_approval(client):
    org, ws, opportunity = client.org_id, client.ws_id, client.opportunity_id
    created = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json={
        "workspace_id": ws, "opportunity_id": opportunity,
        "title": "AI workflow implementation proposal", "service_line": "AI Engineering",
        "scope_summary": "Design, implement and evaluate an internal workflow automation system.",
        "deliverables": ["Workflow API", "Evaluation report"],
        "assumptions": ["Client provides source access"],
        "exclusions": ["Third-party subscription fees"],
        "amount_minor": 1800000, "currency": "INR", "validity_days": 30,
    })
    assert created.status_code == 201, created.text
    proposal_id = created.json()["id"]
    assert created.json()["status"] == "draft"

    submitted = client.post(
        f"/v1/orgs/{org}/operations/proposals/{proposal_id}/submit-for-approval",
        headers=headers(),
    )
    assert submitted.status_code == 200, submitted.text
    approval_id = submitted.json()["approval_id"]
    assert submitted.json()["status"] == "pending_approval"

    premature = client.post(
        f"/v1/orgs/{org}/operations/proposals/{proposal_id}/approve",
        headers=headers(), json={"approval_id": approval_id},
    )
    assert premature.status_code == 409

    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        approval.status = ApprovalStatus.approved
        approval.decided_by = client.user_id
        approval.decided_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()

    approved = client.post(
        f"/v1/orgs/{org}/operations/proposals/{proposal_id}/approve",
        headers=headers(), json={"approval_id": approval_id},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    repeated = client.post(
        f"/v1/orgs/{org}/operations/proposals/{proposal_id}/approve",
        headers=headers(), json={"approval_id": approval_id},
    )
    assert repeated.status_code == 409

    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.consumed_at is not None
        assert approval.consumed_by == client.user_id
    finally:
        db.close()


def test_proposal_pricing_approval_rejects_mutated_scope(client):
    created = client.post(f"/v1/orgs/{client.org_id}/operations/proposals", headers=headers(), json={
        "workspace_id": client.ws_id, "opportunity_id": client.opportunity_id,
        "title": "Approved scope snapshot", "service_line": "AI Engineering",
        "scope_summary": "Build and evaluate the agreed workflow.",
        "deliverables": ["Workflow API"], "assumptions": ["Client provides access"],
        "exclusions": ["Third-party fees"], "amount_minor": 750000,
        "currency": "INR", "validity_days": 30,
    })
    assert created.status_code == 201, created.text
    proposal_id = created.json()["id"]
    submitted = client.post(
        f"/v1/orgs/{client.org_id}/operations/proposals/{proposal_id}/submit-for-approval",
        headers=headers(),
    )
    assert submitted.status_code == 200, submitted.text
    approval_id = submitted.json()["approval_id"]
    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        approval.status = ApprovalStatus.approved
        approval.decided_by = client.user_id
        approval.decided_at = datetime.now(timezone.utc)
        proposal = db.query(Proposal).filter_by(id=proposal_id).one()
        proposal.scope_summary = "Unapproved expanded scope"
        db.commit()
    finally:
        db.close()

    approved = client.post(
        f"/v1/orgs/{client.org_id}/operations/proposals/{proposal_id}/approve",
        headers=headers(), json={"approval_id": approval_id},
    )
    assert approved.status_code == 403
    db = client.session_factory()
    try:
        proposal = db.query(Proposal).filter_by(id=proposal_id).one()
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert proposal.status == "pending_approval"
        assert approval.consumed_at is None
    finally:
        db.close()


def test_founder_can_reject_proposal_and_approval_together(client):
    org, ws = client.org_id, client.ws_id
    created = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json={
        "workspace_id": ws, "opportunity_id": client.opportunity_id,
        "title": "Alternative engagement proposal", "service_line": "AI Engineering",
        "scope_summary": "A scoped discovery and implementation engagement for internal automation.",
        "amount_minor": 100000, "currency": "INR",
    })
    assert created.status_code == 201, created.text
    proposal_id = created.json()["id"]
    submitted = client.post(
        f"/v1/orgs/{org}/operations/proposals/{proposal_id}/submit-for-approval",
        headers=headers(),
    )
    approval_id = submitted.json()["approval_id"]
    rejected = client.post(
        f"/v1/orgs/{org}/operations/proposals/{proposal_id}/reject",
        headers=headers(), json={"approval_id": approval_id, "note": "Commercial scope needs revision"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.status == ApprovalStatus.rejected
        assert approval.decided_by == client.user_id
    finally:
        db.close()


def test_proposal_can_sync_an_existing_founder_rejection(client):
    org = client.org_id
    created = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json={
        "workspace_id": client.ws_id, "opportunity_id": client.opportunity_id,
        "title": "Proposal requiring revision", "service_line": "AI Engineering",
        "scope_summary": "A proposal draft that must be rejected through the approvals queue.",
        "amount_minor": 250000, "currency": "INR",
    })
    assert created.status_code == 201, created.text
    proposal_id = created.json()["id"]
    submitted = client.post(
        f"/v1/orgs/{org}/operations/proposals/{proposal_id}/submit-for-approval",
        headers=headers(),
    )
    approval_id = submitted.json()["approval_id"]
    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        approval.status = ApprovalStatus.rejected
        approval.decided_by = client.user_id
        approval.decision_note = "Rejected in the central approval queue"
        approval.decided_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()
    synced = client.post(
        f"/v1/orgs/{org}/operations/proposals/{proposal_id}/reject",
        headers=headers(), json={"approval_id": approval_id, "note": "Synchronize proposal status"},
    )
    assert synced.status_code == 200, synced.text
    assert synced.json()["status"] == "rejected"


def test_proposal_rejects_cross_workspace_opportunity_and_currency(client):
    org = client.org_id
    payload = {
        "workspace_id": client.ws_id, "opportunity_id": "not-an-opportunity",
        "title": "Invalid proposal", "service_line": "AI Engineering",
        "scope_summary": "This proposal must not attach to an unknown opportunity.",
        "amount_minor": 100000, "currency": "INR",
    }
    missing = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json=payload)
    assert missing.status_code == 404
    payload["opportunity_id"] = client.opportunity_id
    payload["currency"] = "USD"
    mismatch = client.post(f"/v1/orgs/{org}/operations/proposals", headers=headers(), json=payload)
    assert mismatch.status_code == 422


def test_service_catalogue_draft_requires_founder_activation(client):
    org, ws = client.org_id, client.ws_id
    missing_price = client.post(f"/v1/orgs/{org}/operations/service-catalog", headers=headers(), json={
        "workspace_id": ws, "code": "workflow-build", "name": "Workflow Build",
        "service_line": "AI Engineering", "description": "Design and build a governed workflow automation solution.",
        "pricing_model": "fixed", "currency": "INR",
    })
    assert missing_price.status_code == 422

    created = client.post(f"/v1/orgs/{org}/operations/service-catalog", headers=headers(), json={
        "workspace_id": ws, "code": "workflow-build", "name": "Workflow Build",
        "service_line": "AI Engineering", "description": "Design and build a governed workflow automation solution.",
        "pricing_model": "custom", "currency": "INR", "typical_duration_days": 30,
        "target_outcomes": ["Reduce manual operations"],
        "deliverables": ["Workflow API", "Evaluation report"],
        "required_inputs": ["Process documentation"], "exclusions": ["Provider subscription fees"],
    })
    assert created.status_code == 201, created.text
    offering_id = created.json()["id"]
    assert created.json()["status"] == "draft"

    duplicate = client.post(f"/v1/orgs/{org}/operations/service-catalog", headers=headers(), json={
        "workspace_id": ws, "code": "workflow-build", "name": "Duplicate Offering",
        "service_line": "AI Engineering", "description": "Another duplicate catalogue entry.",
        "pricing_model": "custom", "currency": "INR",
    })
    assert duplicate.status_code == 409

    db = client.session_factory()
    try:
        founder = db.query(User).filter_by(id=client.user_id).one()
        operator = User(email="catalog-operator@example.test", display_name="Operator")
        db.add(operator); db.flush()
        db.add(Membership(org_id=org, user_id=operator.id, role=Role.operator))
        db.add(WorkspaceGrant(org_id=org, workspace_id=client.ws_id, user_id=operator.id, granted_by=client.user_id))
        db.commit()
        client.set_principal(operator)
    finally:
        db.close()
    denied = client.patch(
        f"/v1/orgs/{org}/operations/service-catalog/{offering_id}/status",
        headers=headers(), json={"status": "active"},
    )
    assert denied.status_code == 403
    client.set_principal(founder)
    activated = client.patch(
        f"/v1/orgs/{org}/operations/service-catalog/{offering_id}/status",
        headers=headers(), json={"status": "active"},
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"
    assert activated.json()["version"] == 1

    retired = client.patch(
        f"/v1/orgs/{org}/operations/service-catalog/{offering_id}/status",
        headers=headers(), json={"status": "retired"},
    )
    assert retired.status_code == 200, retired.text
    revised = client.post(f"/v1/orgs/{org}/operations/service-catalog", headers=headers(), json={
        "workspace_id": ws, "code": "workflow-build", "name": "Workflow Build v2",
        "service_line": "AI Engineering", "description": "Revised workflow automation service offering.",
        "pricing_model": "custom", "currency": "INR",
    })
    assert revised.status_code == 201, revised.text
    assert revised.json()["version"] == 2
    assert revised.json()["status"] == "draft"



def _create_approved_proposal_for_contract(client, engagement_terms=None):
    proposal_payload = {
        "workspace_id": client.ws_id, "opportunity_id": client.opportunity_id,
        "title": "Signed AI workflow engagement", "service_line": "AI Engineering",
        "scope_summary": "Design, implement and evaluate a governed AI workflow for the client.",
        "deliverables": ["Workflow API", "Evaluation report"],
        "assumptions": ["Client provides access"], "exclusions": ["Cloud subscription fees"],
        "amount_minor": 1800000, "currency": "INR", "validity_days": 30,
    }
    proposal_payload.update(engagement_terms or {})
    response = client.post(
        "/v1/orgs/" + client.org_id + "/operations/proposals",
        headers=headers(), json=proposal_payload,
    )
    assert response.status_code == 201, response.text
    db = client.session_factory()
    try:
        proposal = db.query(Proposal).filter_by(id=response.json()["id"]).one()
        now = datetime.now(timezone.utc)
        approval = Approval(
            org_id=client.org_id, workspace_id=client.ws_id,
            action_type="pricing.change", resource_id=proposal.id,
            idempotency_key="test-pricing-approved:" + proposal.id,
            request_payload={"amount_minor": proposal.amount_minor, "currency": proposal.currency},
            status=ApprovalStatus.approved, requested_by=client.user_id,
            decided_by=client.user_id, decision_note="Founder approved pricing",
            decided_at=now, consumed_at=now, consumed_by=client.user_id,
        )
        db.add(approval)
        db.flush()
        proposal.status = "approved"
        proposal.approval_id = approval.id
        proposal.approved_by = client.user_id
        proposal.approved_at = now
        db.commit()
    finally:
        db.close()
    return response.json()["id"]


def test_contract_snapshots_retainer_commercial_terms(client):
    proposal_id = _create_approved_proposal_for_contract(client, {
        "engagement_type": "retainer", "billing_frequency": "monthly",
        "term_months": 12, "included_hours_per_period": 60,
        "rollover_hours": True, "support_response_hours": 4,
        "auto_renew": False,
    })
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/contracts",
        headers=headers(), json={
            "workspace_id": client.ws_id, "proposal_id": proposal_id,
            "contract_number": "AG-2026-RETAINER", "title": "Managed AI Services Retainer",
        },
    )
    assert created.status_code == 201, created.text
    terms = created.json()["terms_snapshot"]
    assert terms["engagement_type"] == "retainer"
    assert terms["billing_frequency"] == "monthly"
    assert terms["term_months"] == 12
    assert terms["billing_period_count"] == 12
    assert terms["billing_amount_per_period_minor"] == 1800000
    assert terms["amount_minor"] == 21600000
    assert created.json()["amount_minor"] == 21600000
    assert terms["included_hours_per_period"] == 60
    assert terms["rollover_hours"] is True
    assert terms["support_response_hours"] == 4
    assert terms["auto_renew"] is False


def test_contract_requires_approved_proposal_and_records_signed_evidence(client):
    org, ws = client.org_id, client.ws_id
    draft_proposal = client.post(
        "/v1/orgs/" + org + "/operations/proposals",
        headers=headers(), json={
            "workspace_id": ws, "opportunity_id": client.opportunity_id,
            "title": "Unapproved proposal", "service_line": "AI Engineering",
            "scope_summary": "This proposal is not yet approved for contract preparation.",
            "amount_minor": 500000, "currency": "INR",
        },
    )
    assert draft_proposal.status_code == 201
    blocked = client.post(
        "/v1/orgs/" + org + "/operations/contracts",
        headers=headers(), json={
            "workspace_id": ws, "proposal_id": draft_proposal.json()["id"],
            "contract_number": "AG-2026-001", "title": "Client AI Services Agreement",
        },
    )
    assert blocked.status_code == 409

    proposal_id = _create_approved_proposal_for_contract(client)
    created = client.post(
        "/v1/orgs/" + org + "/operations/contracts",
        headers=headers(), json={
            "workspace_id": ws, "proposal_id": proposal_id,
            "contract_number": "AG-2026-002", "title": "Client AI Services Agreement",
        },
    )
    assert created.status_code == 201, created.text
    contract_id = created.json()["id"]
    assert created.json()["status"] == "draft"
    assert created.json()["amount_minor"] == 1800000
    assert created.json()["terms_snapshot"]["proposal_id"] == proposal_id

    submitted = client.post(
        "/v1/orgs/" + org + "/operations/contracts/" + contract_id + "/submit-for-approval",
        headers=headers(),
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

    missing_evidence = client.post(
        "/v1/orgs/" + org + "/operations/contracts/" + contract_id + "/record-execution",
        headers=headers(), json={
            "approval_id": approval_id, "signed_reference": " ",
            "signed_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert missing_evidence.status_code == 422

    executed = client.post(
        "/v1/orgs/" + org + "/operations/contracts/" + contract_id + "/record-execution",
        headers=headers(), json={
            "approval_id": approval_id, "signed_reference": "signed-copy://AG-2026-002",
            "signed_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert executed.status_code == 200, executed.text
    assert executed.json()["status"] == "executed"
    assert executed.json()["signed_reference"] == "signed-copy://AG-2026-002"

    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.consumed_at is not None
        assert approval.consumed_by == client.user_id
    finally:
        db.close()

    replay = client.post(
        "/v1/orgs/" + org + "/operations/contracts/" + contract_id + "/record-execution",
        headers=headers(), json={
            "approval_id": approval_id, "signed_reference": "signed-copy://AG-2026-002",
            "signed_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert replay.status_code == 409



def test_contract_execution_rejects_mutated_terms_after_approval(client):
    proposal_id = _create_approved_proposal_for_contract(client)
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/contracts", headers=headers(),
        json={"workspace_id": client.ws_id, "proposal_id": proposal_id,
              "contract_number": "AG-2026-SNAPSHOT", "title": "Snapshot Agreement"},
    )
    assert created.status_code == 201, created.text
    contract_id = created.json()["id"]
    submitted = client.post(
        f"/v1/orgs/{client.org_id}/operations/contracts/{contract_id}/submit-for-approval",
        headers=headers(),
    )
    assert submitted.status_code == 200, submitted.text
    approval_id = submitted.json()["approval_id"]
    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        approval.status = ApprovalStatus.approved
        approval.decided_by = client.user_id
        approval.decided_at = datetime.now(timezone.utc)
        contract = db.query(ContractRecord).filter_by(id=contract_id).one()
        contract.terms_snapshot = {**contract.terms_snapshot, "scope_summary": "Changed after approval"}
        db.commit()
    finally:
        db.close()

    executed = client.post(
        f"/v1/orgs/{client.org_id}/operations/contracts/{contract_id}/record-execution",
        headers=headers(), json={
            "approval_id": approval_id, "signed_reference": "signed-copy://mutated",
            "signed_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert executed.status_code == 403
    db = client.session_factory()
    try:
        contract = db.query(ContractRecord).filter_by(id=contract_id).one()
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert contract.status == "pending_approval"
        assert contract.signed_reference == ""
        assert approval.consumed_at is None
    finally:
        db.close()


def test_founder_can_reject_contract_execution_and_approval_together(client):
    proposal_id = _create_approved_proposal_for_contract(client)
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/contracts",
        headers=headers(), json={
            "workspace_id": client.ws_id, "proposal_id": proposal_id,
            "contract_number": "AG-2026-REJECT", "title": "Rejected Agreement",
        },
    )
    assert created.status_code == 201, created.text
    contract_id = created.json()["id"]
    submitted = client.post(
        "/v1/orgs/" + client.org_id + "/operations/contracts/" + contract_id + "/submit-for-approval",
        headers=headers(),
    )
    assert submitted.status_code == 200, submitted.text
    approval_id = submitted.json()["approval_id"]
    rejected = client.post(
        "/v1/orgs/" + client.org_id + "/operations/contracts/" + contract_id + "/reject",
        headers=headers(), json={"approval_id": approval_id, "note": "Commercial terms need revision"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.status == ApprovalStatus.rejected
        assert approval.decided_by == client.user_id
    finally:
        db.close()



def _create_executed_contract(client, contract_number="AG-2026-ONBOARD", engagement_terms=None):
    proposal_id = _create_approved_proposal_for_contract(client, engagement_terms)
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/contracts",
        headers=headers(), json={
            "workspace_id": client.ws_id, "proposal_id": proposal_id,
            "contract_number": contract_number, "title": "Client AI Services Agreement",
        },
    )
    assert created.status_code == 201, created.text
    contract_id = created.json()["id"]
    submitted = client.post(
        "/v1/orgs/" + client.org_id + "/operations/contracts/" + contract_id + "/submit-for-approval",
        headers=headers(),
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
    executed = client.post(
        "/v1/orgs/" + client.org_id + "/operations/contracts/" + contract_id + "/record-execution",
        headers=headers(), json={
            "approval_id": approval_id, "signed_reference": "signed-copy://" + contract_number,
            "signed_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert executed.status_code == 200, executed.text
    return contract_id


def test_onboarding_requires_executed_contract_checklist_and_delivery_approval(client):
    org, ws = client.org_id, client.ws_id
    draft_proposal = client.post(
        "/v1/orgs/" + org + "/operations/proposals",
        headers=headers(), json={
            "workspace_id": ws, "opportunity_id": client.opportunity_id,
            "title": "Not ready for onboarding", "service_line": "AI Engineering",
            "scope_summary": "This proposal has not reached the executed contract stage.",
            "amount_minor": 250000, "currency": "INR",
        },
    )
    assert draft_proposal.status_code == 201
    unapproved_contract = client.post(
        "/v1/orgs/" + org + "/operations/contracts",
        headers=headers(), json={
            "workspace_id": ws, "proposal_id": draft_proposal.json()["id"],
            "contract_number": "AG-2026-NO-ONBOARD", "title": "Not signed",
        },
    )
    assert unapproved_contract.status_code == 409

    contract_id = _create_executed_contract(client)
    created = client.post(
        "/v1/orgs/" + org + "/operations/onboardings",
        headers=headers(), json={"workspace_id": ws, "contract_id": contract_id},
    )
    assert created.status_code == 201, created.text
    onboarding_id = created.json()["id"]
    assert created.json()["status"] == "preparing"

    duplicate = client.post(
        "/v1/orgs/" + org + "/operations/onboardings",
        headers=headers(), json={"workspace_id": ws, "contract_id": contract_id},
    )
    assert duplicate.status_code == 409

    checklist = client.get(
        "/v1/orgs/" + org + "/operations/onboardings/" + onboarding_id + "/checklist",
        headers=headers(),
    )
    assert checklist.status_code == 200, checklist.text
    assert len(checklist.json()) == 6

    plan = {
        "project_name": "Acme AI Workflow Delivery",
        "budget_minor": 900000,
        "estimated_hours": 120,
        "due_date": "2027-02-15T12:00:00+05:30",
    }
    blocked = client.post(
        "/v1/orgs/" + org + "/operations/onboardings/" + onboarding_id + "/submit-for-activation",
        headers=headers(), json=plan,
    )
    assert blocked.status_code == 409

    for item in checklist.json():
        updated = client.patch(
            "/v1/orgs/" + org + "/operations/onboardings/" + onboarding_id + "/checklist/" + item["id"],
            headers=headers(), json={"status": "completed", "note": "Reviewed and confirmed with the client."},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["status"] == "completed"

    submitted = client.post(
        "/v1/orgs/" + org + "/operations/onboardings/" + onboarding_id + "/submit-for-activation",
        headers=headers(), json=plan,
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "pending_approval"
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

    activated = client.post(
        "/v1/orgs/" + org + "/operations/onboardings/" + onboarding_id + "/activate",
        headers=headers(),
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"
    project_id = activated.json()["project_id"]
    assert project_id

    db = client.session_factory()
    try:
        project = db.query(Project).filter_by(id=project_id, org_id=org, workspace_id=ws).one()
        assert project.client_id == client.client_id
        assert project.contract_value_minor == 1800000
        assert project.budget_minor == 900000
        assert project.status == "planned"
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.consumed_at is not None
        assert approval.consumed_by == client.user_id
    finally:
        db.close()

    replay = client.post(
        "/v1/orgs/" + org + "/operations/onboardings/" + onboarding_id + "/activate",
        headers=headers(),
    )
    assert replay.status_code == 409



def test_delivery_activation_rejects_mutated_plan_after_approval(client):
    contract_id = _create_executed_contract(client, "AG-2026-ACTIVATION-SNAPSHOT")
    created = client.post(
        f"/v1/orgs/{client.org_id}/operations/onboardings",
        headers=headers(), json={"workspace_id": client.ws_id, "contract_id": contract_id},
    )
    assert created.status_code == 201, created.text
    onboarding_id = created.json()["id"]
    checklist = client.get(
        f"/v1/orgs/{client.org_id}/operations/onboardings/{onboarding_id}/checklist",
        headers=headers(),
    )
    assert checklist.status_code == 200, checklist.text
    for item in checklist.json():
        updated = client.patch(
            f"/v1/orgs/{client.org_id}/operations/onboardings/{onboarding_id}/checklist/{item['id']}",
            headers=headers(), json={"status": "completed", "note": "Reviewed and confirmed with the client."},
        )
        assert updated.status_code == 200, updated.text
    submitted = client.post(
        f"/v1/orgs/{client.org_id}/operations/onboardings/{onboarding_id}/submit-for-activation",
        headers=headers(), json={
            "project_name": "Approved project name", "budget_minor": 500000,
            "estimated_hours": 80, "due_date": "2027-03-01T12:00:00+00:00",
        },
    )
    assert submitted.status_code == 200, submitted.text
    approval_id = submitted.json()["approval_id"]
    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        approval.status = ApprovalStatus.approved
        approval.decided_by = client.user_id
        approval.decided_at = datetime.now(timezone.utc)
        onboarding = db.query(ClientOnboarding).filter_by(id=onboarding_id).one()
        onboarding.budget_minor = 700000
        db.commit()
    finally:
        db.close()

    activated = client.post(
        f"/v1/orgs/{client.org_id}/operations/onboardings/{onboarding_id}/activate",
        headers=headers(),
    )
    assert activated.status_code == 403
    db = client.session_factory()
    try:
        onboarding = db.query(ClientOnboarding).filter_by(id=onboarding_id).one()
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert onboarding.status == "pending_approval"
        assert onboarding.project_id is None
        assert approval.consumed_at is None
        assert db.query(Project).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id, name="Approved project name"
        ).count() == 0
    finally:
        db.close()


def test_rejected_delivery_activation_returns_to_preparation_for_retry(client):
    contract_id = _create_executed_contract(client, "AG-2026-RETRY")
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/onboardings",
        headers=headers(), json={"workspace_id": client.ws_id, "contract_id": contract_id},
    )
    assert created.status_code == 201, created.text
    onboarding_id = created.json()["id"]
    checklist = client.get(
        "/v1/orgs/" + client.org_id + "/operations/onboardings/" + onboarding_id + "/checklist",
        headers=headers(),
    ).json()
    for item in checklist:
        updated = client.patch(
            "/v1/orgs/" + client.org_id + "/operations/onboardings/" + onboarding_id + "/checklist/" + item["id"],
            headers=headers(), json={"status": "completed", "note": "Confirmed for retry test."},
        )
        assert updated.status_code == 200, updated.text
    plan = {
        "project_name": "Retryable delivery project",
        "budget_minor": 500000, "estimated_hours": 60,
    }
    first = client.post(
        "/v1/orgs/" + client.org_id + "/operations/onboardings/" + onboarding_id + "/submit-for-activation",
        headers=headers(), json=plan,
    )
    assert first.status_code == 200, first.text
    first_approval_id = first.json()["approval_id"]
    blocked_rejection = client.post(
        "/v1/orgs/" + client.org_id + "/operations/onboardings/" + onboarding_id + "/reject-activation?workspace_id=" + client.ws_id,
        headers=headers(),
        json={"approval_id": first_approval_id, "note": "Credential: sk-ant-api-1234567890abcdefghijkl"},
    )
    assert blocked_rejection.status_code == 422

    rejected = client.post(
        "/v1/orgs/" + client.org_id + "/operations/onboardings/" + onboarding_id + "/reject-activation?workspace_id=" + client.ws_id,
        headers=headers(), json={"approval_id": first_approval_id, "note": "Revise the delivery budget; contact jane.doe@example.com"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "preparing"
    db = client.session_factory()
    try:
        first_approval = db.query(Approval).filter_by(id=first_approval_id).one()
        assert first_approval.status == ApprovalStatus.rejected
        assert "jane.doe@example.com" not in first_approval.decision_note
        rejection_event = db.query(OutboxEvent).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            event_type="delivery.onboarding_activation_rejected",
            aggregate_type="client_onboarding", aggregate_id=onboarding_id,
        ).one()
        assert rejection_event.status == "pending"
        assert rejection_event.payload["approval_id"] == first_approval_id
    finally:
        db.close()
    second = client.post(
        "/v1/orgs/" + client.org_id + "/operations/onboardings/" + onboarding_id + "/submit-for-activation",
        headers=headers(), json=plan,
    )
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "pending_approval"
    assert second.json()["approval_id"] != first_approval_id


def test_only_founder_can_waive_required_onboarding_checklist_item(client):
    contract_id = _create_executed_contract(client, "AG-2026-WAIVE")
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/onboardings",
        headers=headers(), json={"workspace_id": client.ws_id, "contract_id": contract_id},
    )
    assert created.status_code == 201, created.text
    item = client.get(
        "/v1/orgs/" + client.org_id + "/operations/onboardings/" + created.json()["id"] + "/checklist",
        headers=headers(),
    ).json()[0]
    db = client.session_factory()
    try:
        founder = db.query(User).filter_by(id=client.user_id).one()
        operator = User(email="onboarding-operator@example.test", display_name="Operator")
        db.add(operator)
        db.flush()
        db.add(Membership(org_id=client.org_id, user_id=operator.id, role=Role.operator))
        db.add(WorkspaceGrant(org_id=client.org_id, workspace_id=client.ws_id, user_id=operator.id, granted_by=client.user_id))
        db.commit()
        client.set_principal(operator)
    finally:
        db.close()
    denied = client.patch(
        "/v1/orgs/" + client.org_id + "/operations/onboardings/" + created.json()["id"] + "/checklist/" + item["id"],
        headers=headers(), json={"status": "waived", "note": "Not applicable for this engagement"},
    )
    assert denied.status_code == 403
    client.set_principal(founder)
    waived = client.patch(
        "/v1/orgs/" + client.org_id + "/operations/onboardings/" + created.json()["id"] + "/checklist/" + item["id"],
        headers=headers(), json={"status": "waived", "note": "Founder accepted this documented exception"},
    )
    assert waived.status_code == 200, waived.text
    assert waived.json()["status"] == "waived"


def test_contract_rejects_cross_workspace_proposal(client):
    response = client.post(
        "/v1/orgs/" + client.org_id + "/operations/contracts",
        headers=headers(), json={
            "workspace_id": client.other_ws_id, "proposal_id": "proposal-from-another-workspace",
            "contract_number": "AG-2026-003", "title": "Wrong workspace contract",
        },
    )
    assert response.status_code == 404



def test_founder_authority_viewer_can_read_commercial_and_delivery_registers(client):
    db = client.session_factory()
    try:
        founder_viewer = User(email="founder-viewer@example.test", display_name="Founder Viewer")
        db.add(founder_viewer)
        db.flush()
        db.add(Membership(org_id=client.org_id, user_id=founder_viewer.id, role=Role.viewer))
        db.add(FounderAuthority(org_id=client.org_id, user_id=founder_viewer.id, grant_source="test"))
        db.add(WorkspaceGrant(org_id=client.org_id, workspace_id=client.ws_id, user_id=founder_viewer.id, granted_by=client.user_id))
        db.commit()
        client.set_principal(founder_viewer)
    finally:
        db.close()
    for path in [
        "/service-catalog", "/proposals", "/contracts", "/onboardings",
    ]:
        response = client.get(
            "/v1/orgs/" + client.org_id + "/operations" + path,
            params={"workspace_id": client.ws_id}, headers=headers(),
        )
        assert response.status_code == 200, (path, response.text)



def test_invoice_issuance_and_partial_payment_reconciliation(client):
    contract_id = _create_executed_contract(client, "AG-2026-INVOICE")
    due_date = "2027-01-15T12:00:00+00:00"
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json={
            "workspace_id": client.ws_id, "contract_id": contract_id,
            "invoice_number": "INV-2026-001", "title": "AI workflow milestone 1",
            "description": "Initial discovery and architecture milestone.",
            "line_items": [
                {"description": "Discovery and architecture", "amount_minor": 600000},
                {"description": "Initial implementation", "amount_minor": 400000},
            ],
            "due_date": due_date,
        },
    )
    assert created.status_code == 201, created.text
    invoice_id = created.json()["id"]
    assert created.json()["amount_minor"] == 1000000
    assert created.json()["paid_minor"] == 0
    assert created.json()["outstanding_minor"] == 1000000
    assert created.json()["status"] == "draft"

    over_contract = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json={
            "workspace_id": client.ws_id, "contract_id": contract_id,
            "invoice_number": "INV-2026-OVER", "title": "Overbilled milestone",
            "line_items": [{"description": "Overbilled", "amount_minor": 900000}],
            "due_date": due_date,
        },
    )
    assert over_contract.status_code == 422

    early_payment = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-001", "amount_minor": 100000,
            "payment_method": "bank_transfer", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert early_payment.status_code == 409

    submitted = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/submit-for-approval",
        headers=headers(),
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

    issued = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/record-issued",
        headers=headers(), json={
            "approval_id": approval_id, "external_reference": "ACCOUNTING-INV-001",
            "issued_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert issued.status_code == 200, issued.text
    assert issued.json()["status"] == "issued"

    partial = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-001", "amount_minor": 300000,
            "payment_method": "bank_transfer", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(), "notes": "First instalment",
        },
    )
    assert partial.status_code == 201, partial.text
    invoice = client.get(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), params={"workspace_id": client.ws_id},
    )
    row = next(item for item in invoice.json() if item["id"] == invoice_id)
    assert row["status"] == "partially_paid"
    assert row["paid_minor"] == 300000
    assert row["outstanding_minor"] == 700000

    duplicate = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-001", "amount_minor": 100000,
            "payment_method": "bank_transfer", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert duplicate.status_code == 409

    overpayment = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-002", "amount_minor": 800000,
            "payment_method": "bank_transfer", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert overpayment.status_code == 422

    final_payment = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-003", "amount_minor": 700000,
            "payment_method": "upi", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert final_payment.status_code == 201, final_payment.text
    assert final_payment.json()["amount_minor"] == 700000

    payments = client.get(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(),
    )
    assert payments.status_code == 200
    assert len(payments.json()) == 2

    db = client.session_factory()
    try:
        invoice_record = db.query(InvoiceRecord).filter_by(id=invoice_id).one()
        assert invoice_record.status == "paid"
        assert invoice_record.paid_minor == invoice_record.amount_minor
        assert db.query(PaymentReceipt).filter_by(invoice_id=invoice_id).count() == 2
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.consumed_at is not None
    finally:
        db.close()



def test_invoice_issue_approval_rejects_mutated_commercial_details(client):
    contract_id = _create_executed_contract(client, "AG-2026-INVOICE-SNAPSHOT")
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json={
            "workspace_id": client.ws_id, "contract_id": contract_id,
            "invoice_number": "INV-2026-SNAPSHOT", "title": "Approved milestone",
            "description": "Approved invoice description.",
            "line_items": [{"description": "Discovery", "amount_minor": 100000}],
            "due_date": "2027-01-15T12:00:00+00:00",
        },
    )
    assert created.status_code == 201, created.text
    invoice_id = created.json()["id"]
    submitted = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/submit-for-approval",
        headers=headers(),
    )
    assert submitted.status_code == 200, submitted.text
    approval_id = submitted.json()["approval_id"]

    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        approval.status = ApprovalStatus.approved
        approval.decided_by = client.user_id
        approval.decided_at = datetime.now(timezone.utc)
        invoice = db.query(InvoiceRecord).filter_by(id=invoice_id).one()
        invoice.title = "Changed after founder approval"
        db.commit()
    finally:
        db.close()

    issued = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/record-issued",
        headers=headers(), json={
            "approval_id": approval_id, "external_reference": "ACCOUNTING-SNAPSHOT-001",
            "issued_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert issued.status_code == 403

    db = client.session_factory()
    try:
        invoice = db.query(InvoiceRecord).filter_by(id=invoice_id).one()
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert invoice.status == "pending_approval"
        assert invoice.external_reference is None
        assert approval.consumed_at is None
    finally:
        db.close()


def test_rejected_invoice_can_be_resubmitted_with_new_approval(client):
    contract_id = _create_executed_contract(client, "AG-2026-INVOICE-RETRY")
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json={
            "workspace_id": client.ws_id, "contract_id": contract_id,
            "invoice_number": "INV-2026-RETRY", "title": "Retry invoice",
            "line_items": [{"description": "Milestone", "amount_minor": 100000}],
            "due_date": "2027-01-15T12:00:00+00:00",
        },
    )
    assert created.status_code == 201, created.text
    invoice_id = created.json()["id"]
    first = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/submit-for-approval",
        headers=headers(),
    )
    assert first.status_code == 200
    first_approval = first.json()["approval_id"]
    rejected = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/reject",
        headers=headers(), json={"approval_id": first_approval, "note": "Revise the milestone description"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    second = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/submit-for-approval",
        headers=headers(),
    )
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "pending_approval"
    assert second.json()["approval_id"] != first_approval


def test_invoice_rejects_cross_workspace_contract_and_duplicate_invoice_number(client):
    missing = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json={
            "workspace_id": client.other_ws_id, "contract_id": "foreign-contract",
            "invoice_number": "INV-2026-X", "title": "Foreign invoice",
            "line_items": [{"description": "No access", "amount_minor": 1000}],
            "due_date": "2027-01-15T12:00:00+00:00",
        },
    )
    assert missing.status_code == 404

    contract_id = _create_executed_contract(client, "AG-2026-INVOICE-DUP")
    payload = {
        "workspace_id": client.ws_id, "contract_id": contract_id,
        "invoice_number": "INV-2026-DUP", "title": "Duplicate invoice test",
        "line_items": [{"description": "Milestone", "amount_minor": 100000}],
        "due_date": "2027-01-15T12:00:00+00:00",
    }
    first = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json=payload,
    )
    assert first.status_code == 201, first.text
    second = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json=payload,
    )
    assert second.status_code == 409



def test_invoice_issuance_and_partial_payment_reconciliation(client):
    contract_id = _create_executed_contract(client, "AG-2026-INVOICE")
    due_date = "2027-01-15T12:00:00+00:00"
    created = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json={
            "workspace_id": client.ws_id, "contract_id": contract_id,
            "invoice_number": "INV-2026-001", "title": "AI workflow milestone 1",
            "description": "Initial discovery and architecture milestone.",
            "line_items": [
                {"description": "Discovery and architecture", "amount_minor": 600000},
                {"description": "Initial implementation", "amount_minor": 400000},
            ],
            "due_date": due_date,
        },
    )
    assert created.status_code == 201, created.text
    invoice_id = created.json()["id"]
    assert created.json()["amount_minor"] == 1000000
    assert created.json()["paid_minor"] == 0
    assert created.json()["outstanding_minor"] == 1000000
    assert created.json()["status"] == "draft"

    over_contract = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json={
            "workspace_id": client.ws_id, "contract_id": contract_id,
            "invoice_number": "INV-2026-OVER", "title": "Overbilled milestone",
            "line_items": [{"description": "Overbilled", "amount_minor": 900000}],
            "due_date": due_date,
        },
    )
    assert over_contract.status_code == 422

    early_payment = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-001", "amount_minor": 100000,
            "payment_method": "bank_transfer", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert early_payment.status_code == 409

    submitted = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/submit-for-approval",
        headers=headers(),
    )
    assert submitted.status_code == 200, submitted.text
    approval_id = submitted.json()["approval_id"]
    premature = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/record-issued",
        headers=headers(), json={
            "approval_id": approval_id, "external_reference": "ACCOUNTING-INV-001",
            "issued_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert premature.status_code == 409

    db = client.session_factory()
    try:
        approval = db.query(Approval).filter_by(id=approval_id).one()
        approval.status = ApprovalStatus.approved
        approval.decided_by = client.user_id
        approval.decided_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()

    issued = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/record-issued",
        headers=headers(), json={
            "approval_id": approval_id, "external_reference": "ACCOUNTING-INV-001",
            "issued_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert issued.status_code == 200, issued.text
    assert issued.json()["status"] == "issued"

    partial = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-001", "amount_minor": 300000,
            "payment_method": "bank_transfer", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(), "notes": "First instalment",
        },
    )
    assert partial.status_code == 201, partial.text
    invoice = client.get(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), params={"workspace_id": client.ws_id},
    )
    row = next(item for item in invoice.json() if item["id"] == invoice_id)
    assert row["status"] == "partially_paid"
    assert row["paid_minor"] == 300000
    assert row["outstanding_minor"] == 700000

    duplicate = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-001", "amount_minor": 100000,
            "payment_method": "bank_transfer", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert duplicate.status_code == 409

    overpayment = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-002", "amount_minor": 800000,
            "payment_method": "bank_transfer", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert overpayment.status_code == 422

    final_payment = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(), json={
            "external_reference": "BANK-REF-003", "amount_minor": 700000,
            "payment_method": "upi", "source": "manual bank statement",
            "paid_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert final_payment.status_code == 201, final_payment.text

    payments = client.get(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments",
        headers=headers(),
    )
    assert payments.status_code == 200
    assert len(payments.json()) == 2
    immutable = client.patch(
        "/v1/orgs/" + client.org_id + "/operations/invoices/" + invoice_id + "/payments/" + final_payment.json()["id"],
        headers=headers(), json={"amount_minor": 1},
    )
    assert immutable.status_code == 404

    db = client.session_factory()
    try:
        invoice_record = db.query(InvoiceRecord).filter_by(id=invoice_id).one()
        assert invoice_record.status == "paid"
        assert invoice_record.paid_minor == invoice_record.amount_minor
        assert db.query(PaymentReceipt).filter_by(invoice_id=invoice_id).count() == 2
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.consumed_at is not None
    finally:
        db.close()


def test_invoice_rejects_cross_workspace_contract_and_duplicate_invoice_number(client):
    missing = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json={
            "workspace_id": client.other_ws_id, "contract_id": "foreign-contract",
            "invoice_number": "INV-2026-X", "title": "Foreign invoice",
            "line_items": [{"description": "No access", "amount_minor": 1000}],
            "due_date": "2027-01-15T12:00:00+00:00",
        },
    )
    assert missing.status_code == 404

    contract_id = _create_executed_contract(client, "AG-2026-INVOICE-DUP")
    payload = {
        "workspace_id": client.ws_id, "contract_id": contract_id,
        "invoice_number": "INV-2026-DUP", "title": "Duplicate invoice test",
        "line_items": [{"description": "Milestone", "amount_minor": 100000}],
        "due_date": "2027-01-15T12:00:00+00:00",
    }
    first = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json=payload,
    )
    assert first.status_code == 201, first.text
    second = client.post(
        "/v1/orgs/" + client.org_id + "/operations/invoices",
        headers=headers(), json=payload,
    )
    assert second.status_code == 409


def test_time_and_cost_roll_up_to_project_financial_summary(client):
    org, ws, project = client.org_id, client.ws_id, client.project_id
    t = client.post(f"/v1/orgs/{org}/operations/time-entries", headers=headers(), json={
        "workspace_id": ws, "project_id": project, "description": "Implement retrieval pipeline",
        "duration_minutes": 120, "billable": True, "hourly_cost_minor": 30000,
        "started_at": "2026-11-24T09:00:00Z",
    })
    assert t.status_code == 201, t.text
    c = client.post(f"/v1/orgs/{org}/operations/project-costs", headers=headers(), json={
        "workspace_id": ws, "project_id": project, "category": "cloud",
        "description": "Development environment", "amount_minor": 50000,
        "currency": "INR", "incurred_at": "2026-11-24T10:00:00Z",
    })
    assert c.status_code == 201, c.text
    summary = client.get(
        f"/v1/orgs/{org}/operations/projects/{project}/financial-summary",
        params={"workspace_id": ws}, headers=headers(),
    )
    assert summary.status_code == 200, summary.text
    data = summary.json()
    assert data["actual_minutes"] == 120
    assert data["labor_cost_minor"] == 60000
    assert data["other_cost_minor"] == 50000
    assert data["actual_cost_minor"] == 110000
    assert data["gross_margin_minor"] == 1090000
    assert data["budget_remaining_minor"] == 390000
    assert data["margin_is_provisional"] is True


def test_scope_change_requires_single_use_founder_approval(client):
    org, ws, project = client.org_id, client.ws_id, client.project_id
    change = client.post(f"/v1/orgs/{org}/operations/scope-changes", headers=headers(), json={
        "workspace_id": ws, "project_id": project, "title": "Add a second data source",
        "description": "Include another internal repository",
        "impact_summary": "Additional connector and regression coverage",
        "estimated_hours_delta": 12, "budget_delta_minor": 40000,
        "contract_value_delta_minor": 90000, "schedule_days_delta": 5,
    })
    assert change.status_code == 201, change.text
    change_id = change.json()["id"]

    # No approval means no commercial or schedule mutation.
    denied = client.post(
        f"/v1/orgs/{org}/operations/scope-changes/{change_id}/approve",
        headers=headers(), json={"approval_id": "missing-approval"},
    )
    assert denied.status_code == 403

    from app.db import get_db as db_dependency
    session_gen = client.app.dependency_overrides[db_dependency]()
    db = next(session_gen)
    try:
        approval = Approval(
            org_id=org, workspace_id=ws, action_type="scope.change.accept",
            resource_id=change_id, idempotency_key="scope-approval-1",
            request_payload={
                "project_id": project,
                "title": "Add a second data source",
                "description": "Include another internal repository",
                "impact_summary": "Additional connector and regression coverage",
                "estimated_hours_delta": 12,
                "budget_delta_minor": 40000,
                "contract_value_delta_minor": 90000,
                "schedule_days_delta": 5,
            },
            status=ApprovalStatus.approved, requested_by=client.user_id,
            decided_by=client.user_id, decision_note="Approved",
            decided_at=datetime.now(timezone.utc),
        )
        db.add(approval)
        db.commit()
        approval_id = approval.id
    finally:
        try:
            next(session_gen)
        except StopIteration:
            pass

    accepted = client.post(
        f"/v1/orgs/{org}/operations/scope-changes/{change_id}/approve",
        headers=headers(), json={"approval_id": approval_id},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "approved"

    again = client.post(
        f"/v1/orgs/{org}/operations/scope-changes/{change_id}/approve",
        headers=headers(), json={"approval_id": approval_id},
    )
    assert again.status_code == 409



def test_scope_change_rejects_mutated_request_after_founder_approval(client):
    org, ws, project_id = client.org_id, client.ws_id, client.project_id
    created = client.post(
        f"/v1/orgs/{org}/operations/scope-changes", headers=headers(), json={
            "workspace_id": ws, "project_id": project_id,
            "title": "Increase delivery capacity",
            "description": "Add engineering capacity for the agreed scope",
            "impact_summary": "More implementation hours",
            "estimated_hours_delta": 8, "budget_delta_minor": 25000,
            "contract_value_delta_minor": 30000, "schedule_days_delta": 2,
        },
    )
    assert created.status_code == 201, created.text
    change_id = created.json()["id"]

    db = client.session_factory()
    try:
        project = db.query(Project).filter_by(id=project_id).one()
        before = (project.budget_minor, project.contract_value_minor,
                  project.estimated_hours, project.due_date)
        approval = Approval(
            org_id=org, workspace_id=ws, action_type="scope.change.accept",
            resource_id=change_id, idempotency_key="scope-approval-mutated-request",
            request_payload={
                "project_id": project_id,
                "title": "Increase delivery capacity",
                "description": "Add engineering capacity for the agreed scope",
                "impact_summary": "More implementation hours",
                "estimated_hours_delta": 8,
                "budget_delta_minor": 25000,
                "contract_value_delta_minor": 30000,
                "schedule_days_delta": 2,
            },
            status=ApprovalStatus.approved, requested_by=client.user_id,
            decided_by=client.user_id, decision_note="Approved exact scope change",
            decided_at=datetime.now(timezone.utc),
        )
        db.add(approval)
        db.flush()
        change = db.query(ScopeChangeRequest).filter_by(id=change_id).one()
        change.budget_delta_minor = 250000
        db.commit()
        approval_id = approval.id
    finally:
        db.close()

    response = client.post(
        f"/v1/orgs/{org}/operations/scope-changes/{change_id}/approve",
        headers=headers(), json={"approval_id": approval_id},
    )
    assert response.status_code == 403, response.text

    db = client.session_factory()
    try:
        project = db.query(Project).filter_by(id=project_id).one()
        assert (project.budget_minor, project.contract_value_minor,
                project.estimated_hours, project.due_date) == before
        change = db.query(ScopeChangeRequest).filter_by(id=change_id).one()
        assert change.status == "pending_approval"
        approval = db.query(Approval).filter_by(id=approval_id).one()
        assert approval.consumed_at is None
    finally:
        db.close()

def test_project_currency_must_match_cost_currency(client):
    r = client.post(f"/v1/orgs/{client.org_id}/operations/project-costs", headers=headers(), json={
        "workspace_id": client.ws_id, "project_id": client.project_id,
        "category": "cloud", "description": "Cloud bill", "amount_minor": 100,
        "currency": "USD", "incurred_at": "2026-11-24T10:00:00Z",
    })
    assert r.status_code == 422


def test_cross_workspace_project_is_not_visible(client):
    r = client.get(
        f"/v1/orgs/{client.org_id}/operations/projects/{client.project_id}/financial-summary",
        params={"workspace_id": client.other_ws_id}, headers=headers(),
    )
    assert r.status_code == 404



def test_founder_exception_inbox_surfaces_pending_approvals_and_blocked_tasks(client):
    db = client.session_factory()
    try:
        db.add(Approval(
            org_id=client.org_id, workspace_id=client.ws_id,
            action_type="pricing.change", resource_id="quote-1",
            idempotency_key="pending-pricing-approval",
            request_payload={"reason": "Price review"},
            status=ApprovalStatus.pending, requested_by=client.user_id,
        ))
        db.add(Task(
            org_id=client.org_id, workspace_id=client.ws_id,
            title="Resolve provider failure", status="blocked",
            created_by=client.user_id,
        ))
        db.commit()
    finally:
        db.close()
    r = client.get(
        f"/v1/orgs/{client.org_id}/operations/exceptions",
        params={"workspace_id": client.ws_id}, headers=headers(),
    )
    assert r.status_code == 200, r.text
    kinds = {item["kind"] for item in r.json()["items"]}
    assert {"approval", "blocked_task"} <= kinds


def test_agent_performance_is_workspace_scoped(client):
    r = client.get(
        f"/v1/orgs/{client.org_id}/operations/agent-performance",
        params={"workspace_id": client.ws_id}, headers=headers(),
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"items": []}

def test_outbox_health_is_founder_only_and_org_scoped(client):
    db = client.session_factory()
    try:
        db.add_all([
            OutboxEvent(
                org_id=client.org_id,
                workspace_id=client.ws_id,
                event_type="test.pending",
                schema_version=1,
                aggregate_type="test",
                aggregate_id="pending-1",
                idempotency_key="health-pending-1",
                payload={"must_not_be_exposed": True},
                status="pending",
                attempts=0,
            ),
            OutboxEvent(
                org_id=client.org_id,
                workspace_id=client.ws_id,
                event_type="test.retry",
                schema_version=1,
                aggregate_type="test",
                aggregate_id="retry-1",
                idempotency_key="health-retry-1",
                payload={},
                status="pending",
                attempts=2,
            ),
            OutboxEvent(
                org_id=client.org_id,
                workspace_id=client.ws_id,
                event_type="test.dead",
                schema_version=1,
                aggregate_type="test",
                aggregate_id="dead-1",
                idempotency_key="health-dead-1",
                payload={},
                status="dead_letter",
                attempts=8,
            ),
            OutboxEvent(
                org_id=client.other_ws_id,
                workspace_id=client.other_ws_id,
                event_type="test.other",
                schema_version=1,
                aggregate_type="test",
                aggregate_id="other-1",
                idempotency_key="health-other-1",
                payload={},
                status="dead_letter",
                attempts=8,
            ),
        ])
        db.commit()
    finally:
        db.close()

    response = client.get(
        f"/v1/orgs/{client.org_id}/operations/outbox-health",
        params={"workspace_id": client.ws_id},
        headers=headers(),
    )

    assert response.status_code == 200, response.text
    data = response.json()

    assert data["pending_count"] == 2
    assert data["retrying_count"] == 1
    assert data["dead_letter_count"] == 1
    assert "payload" not in data
    assert "idempotency_key" not in data
    assert "worker_id" not in data

def test_outbox_health_denies_member_without_founder_authority(client):
    db = client.session_factory()
    try:
        member = User(
            email="ordinary-member@example.test",
            display_name="Ordinary Member",
        )
        db.add(member)
        db.flush()

        db.add(Membership(
            org_id=client.org_id,
            user_id=member.id,
            role=Role.operator,
        ))
        db.commit()

        db.add(WorkspaceGrant(
            org_id=client.org_id, workspace_id=client.ws_id,
            user_id=member.id, granted_by=client.user_id,
        ))
        db.commit()
        client.set_principal(member)

        response = client.get(
            f"/v1/orgs/{client.org_id}/operations/outbox-health",
            params={"workspace_id": client.ws_id},
            headers=headers(),
        )

        assert response.status_code == 403
    finally:
        db.close()

def test_retainer_period_usage_rollover_and_closed_period_guard(client):
    org, ws = client.org_id, client.ws_id
    db = client.session_factory()
    try:
        proposal = Proposal(
            org_id=org, workspace_id=ws, opportunity_id=client.opportunity_id,
            title="Retainer", service_line="AI Engineering", scope_summary="Managed AI operations",
            deliverables=[], assumptions=[], exclusions=[], amount_minor=100000,
            currency="INR", validity_days=30, engagement_type="retainer",
            billing_frequency="monthly", term_months=2, included_hours_per_period=10,
            rollover_hours=True, support_response_hours=8, auto_renew=False,
            status="approved", created_by=client.user_id,
        )
        db.add(proposal)
        db.flush()
        contract = ContractRecord(
            org_id=org, workspace_id=ws, client_id=client.client_id, proposal_id=proposal.id,
            contract_number="RET-001", title="Retainer", amount_minor=200000, currency="INR",
            terms_snapshot={"engagement_type":"retainer","billing_frequency":"monthly",
                            "billing_period_count":2,"billing_amount_per_period_minor":100000,"included_hours_per_period":10,
                            "rollover_hours":True}, status="executed",
            signed_reference="test-signed-evidence", signed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            executed_by=client.user_id, executed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            created_by=client.user_id,
        )
        db.add(contract)
        db.flush()
        db.add(ClientOnboarding(
            org_id=org, workspace_id=ws, client_id=client.client_id,
            contract_id=contract.id, project_id=client.project_id, status="active",
            created_by=client.user_id,
        ))
        db.commit()
        contract_id = contract.id
    finally:
        db.close()

    invalid_period = client.post(f"/v1/orgs/{org}/operations/retainer-periods", headers=headers(), json={
        "workspace_id":ws,"contract_id":contract_id,"project_id":client.project_id,
        "period_number":1,"starts_at":"2026-01-01T00:00:00+00:00",
        "ends_at":"2026-01-31T00:00:00+00:00",
    })
    assert invalid_period.status_code == 422

    period_one = client.post(f"/v1/orgs/{org}/operations/retainer-periods", headers=headers(), json={
        "workspace_id":ws,"contract_id":contract_id,"project_id":client.project_id,
        "period_number":1,"starts_at":"2026-01-01T00:00:00+00:00",
        "ends_at":"2026-02-01T00:00:00+00:00",
    })
    assert period_one.status_code == 201, period_one.text
    period_id = period_one.json()["id"]
    early_invoice = client.post(
        f"/v1/orgs/{org}/operations/retainer-periods/{period_id}/invoice-draft",
        headers=headers(), json={"due_date":"2026-02-08T00:00:00+00:00"},
    )
    assert early_invoice.status_code == 409

    db = client.session_factory()
    try:
        db.add(TimeEntry(
            org_id=org, workspace_id=ws, project_id=client.project_id,
            user_id=client.user_id, description="Billable retainer work",
            duration_minutes=12*60, billable=True, hourly_cost_minor=0,
            started_at=datetime(2026, 1, 15, tzinfo=timezone.utc),
        ))
        db.commit()
    finally:
        db.close()

    closed = client.post(
        f"/v1/orgs/{org}/operations/retainer-periods/{period_id}/close",
        headers=headers(),
    )
    assert closed.status_code == 200, closed.text
    assert closed.json()["used_minutes"] == 720
    assert closed.json()["overage_minutes"] == 120

    invoice = client.post(
        f"/v1/orgs/{org}/operations/retainer-periods/{period_id}/invoice-draft",
        headers=headers(),
        json={"due_date":"2026-02-08T00:00:00+00:00"},
    )
    assert invoice.status_code == 200, invoice.text
    assert invoice.json()["amount_minor"] == 100000
    assert invoice.json()["retainer_period_id"] == period_id
    assert "overage" in invoice.json()["description"].lower()
    duplicate_invoice = client.post(
        f"/v1/orgs/{org}/operations/retainer-periods/{period_id}/invoice-draft",
        headers=headers(),
        json={"due_date":"2026-02-10T00:00:00+00:00"},
    )
    assert duplicate_invoice.status_code == 200, duplicate_invoice.text
    assert duplicate_invoice.json()["id"] == invoice.json()["id"]

    period_two = client.post(f"/v1/orgs/{org}/operations/retainer-periods", headers=headers(), json={
        "workspace_id":ws,"contract_id":contract_id,"project_id":client.project_id,
        "period_number":2,"starts_at":"2026-02-01T00:00:00+00:00",
        "ends_at":"2026-03-01T00:00:00+00:00",
    })
    assert period_two.status_code == 201, period_two.text
    assert period_two.json()["rollover_in_hours"] == 0

    late_entry = client.post(f"/v1/orgs/{org}/operations/time-entries", headers=headers(), json={
        "workspace_id":ws,"project_id":client.project_id,"description":"Late billable entry",
        "duration_minutes":30,"billable":True,"hourly_cost_minor":0,
        "started_at":"2026-01-20T00:00:00+00:00",
    })
    assert late_entry.status_code == 409



def test_support_case_uses_executed_contract_response_hours_and_workspace_scope(client):
    org, ws = client.org_id, client.ws_id
    contract_id = _create_executed_contract(
        client, "AG-2026-SUPPORT-SLA", {"engagement_type": "retainer", "billing_frequency": "monthly", "term_months": 12, "included_hours_per_period": 10, "support_response_hours": 8, "auto_renew": False},
    )
    created = client.post(
        f"/v1/orgs/{org}/operations/support-cases",
        headers=headers(),
        json={
            "workspace_id": ws, "contract_id": contract_id,
            "project_id": client.project_id, "title": "Workflow is unavailable",
            "description": "The production workflow is returning an error to users.",
            "category": "incident", "priority": "high",
        },
    )
    assert created.status_code == 201, created.text
    case = created.json()
    assert case["status"] == "open"
    assert case["response_sla_hours"] == 8
    assert case["response_due_at"] is not None
    created_at = datetime.fromisoformat(case["created_at"])
    due_at = datetime.fromisoformat(case["response_due_at"])
    assert abs((due_at - created_at).total_seconds() - 8 * 3600) < 2

    wrong_workspace = client.post(
        f"/v1/orgs/{org}/operations/support-cases",
        headers=headers(),
        json={
            "workspace_id": client.other_ws_id, "contract_id": contract_id,
            "title": "Cross-workspace access", "description": "This must not be accepted.",
            "category": "incident", "priority": "normal",
        },
    )
    assert wrong_workspace.status_code in (404, 422)


def test_support_case_requires_executed_contract_and_records_first_response_only_when_sent(client):
    org, ws = client.org_id, client.ws_id
    proposal_id = _create_approved_proposal_for_contract(client, {"engagement_type": "retainer", "billing_frequency": "monthly", "term_months": 12, "included_hours_per_period": 10, "support_response_hours": 4, "auto_renew": False})
    draft = client.post(
        f"/v1/orgs/{org}/operations/contracts", headers=headers(),
        json={"workspace_id": ws, "proposal_id": proposal_id,
              "contract_number": "AG-2026-SUPPORT-DRAFT", "title": "Draft only"},
    )
    assert draft.status_code == 201
    rejected = client.post(
        f"/v1/orgs/{org}/operations/support-cases", headers=headers(),
        json={"workspace_id": ws, "contract_id": draft.json()["id"],
              "title": "Not covered", "description": "A draft contract is not active support.",
              "category": "question", "priority": "normal"},
    )
    assert rejected.status_code == 409

    contract_id = _create_executed_contract(
        client, "AG-2026-SUPPORT-RESPONSE", {"engagement_type": "retainer", "billing_frequency": "monthly", "term_months": 12, "included_hours_per_period": 10, "support_response_hours": 4, "auto_renew": False},
    )
    created = client.post(
        f"/v1/orgs/{org}/operations/support-cases", headers=headers(),
        json={"workspace_id": ws, "contract_id": contract_id,
              "title": "Need help", "description": "A support question from the client.",
              "category": "question", "priority": "normal"},
    )
    assert created.status_code == 201, created.text
    case_id = created.json()["id"]

    draft_message = client.post(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/messages",
        headers=headers(),
        json={"workspace_id": ws, "kind": "outbound_draft",
              "body": "We are investigating and will update you shortly."},
    )
    assert draft_message.status_code == 201, draft_message.text
    assert draft_message.json()["delivery_status"] == "draft"

    still_unanswered = client.get(
        f"/v1/orgs/{org}/operations/support-cases?workspace_id={ws}",
        headers=headers(),
    )
    assert still_unanswered.status_code == 200
    item = next(x for x in still_unanswered.json() if x["id"] == case_id)
    assert item["first_response_at"] is None

    sent_record = client.post(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/messages",
        headers=headers(),
        json={"workspace_id": ws, "kind": "outbound_sent",
              "body": "We are investigating and will update you shortly.",
              "external_reference": "mail-provider-message:abc123",
              "sent_at": datetime.now(timezone.utc).isoformat()},
    )
    assert sent_record.status_code == 201, sent_record.text
    assert sent_record.json()["delivery_status"] == "recorded"

    db = client.session_factory()
    try:
        message_events = db.query(OutboxEvent).filter_by(
            org_id=org, workspace_id=ws, aggregate_type="support_case",
            aggregate_id=case_id, event_type="support.case_message_recorded",
        ).all()
        message_event = next(row for row in message_events if row.payload["message_id"] == sent_record.json()["id"])
        assert message_event.status == "pending"
        assert message_event.payload["message_id"] == sent_record.json()["id"]
    finally:
        db.close()

    updated = client.get(
        f"/v1/orgs/{org}/operations/support-cases?workspace_id={ws}",
        headers=headers(),
    )
    item = next(x for x in updated.json() if x["id"] == case_id)
    assert item["first_response_at"] is not None


def test_support_case_lifecycle_requires_resolution_evidence_and_audits_transitions(client):
    org, ws = client.org_id, client.ws_id
    contract_id = _create_executed_contract(client, "AG-2026-SUPPORT-LIFECYCLE")
    created = client.post(
        f"/v1/orgs/{org}/operations/support-cases", headers=headers(),
        json={"workspace_id": ws, "contract_id": contract_id,
              "title": "Integration error", "description": "The client integration fails intermittently.",
              "category": "incident", "priority": "urgent"},
    )
    assert created.status_code == 201, created.text
    case_id = created.json()["id"]

    started = client.patch(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/status",
        headers=headers(),
        json={"workspace_id": ws, "status": "in_progress", "note": "Investigation started."},
    )
    assert started.status_code == 200, started.text
    no_evidence = client.patch(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/status",
        headers=headers(),
        json={"workspace_id": ws, "status": "resolved", "note": ""},
    )
    assert no_evidence.status_code == 422

    started = client.patch(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/status",
        headers=headers(),
        json={"workspace_id": ws, "status": "in_progress", "note": "Assigned for investigation."},
    )
    assert started.status_code == 200, started.text
    resolved = client.patch(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/status",
        headers=headers(),
        json={"workspace_id": ws, "status": "resolved",
              "note": "Root cause fixed and the client workflow was verified."},
    )
    assert resolved.status_code == 200, resolved.text

    history = client.get(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/history?workspace_id={ws}",
        headers=headers(),
    )
    assert history.status_code == 200, history.text
    events = [x["event_type"] for x in history.json()]
    assert "support.case_created" in events
    assert "support.case_status_changed" in events

    db = client.session_factory()
    try:
        delivered_intents = db.query(OutboxEvent).filter(
            OutboxEvent.org_id == org,
            OutboxEvent.workspace_id == ws,
            OutboxEvent.aggregate_type == "support_case",
            OutboxEvent.aggregate_id == case_id,
        ).order_by(OutboxEvent.created_at.asc()).all()
        event_types = [row.event_type for row in delivered_intents]
        assert event_types.count("support.case_created") == 1
        assert event_types.count("support.case_status_changed") == 2
        assert len({row.idempotency_key for row in delivered_intents}) == len(delivered_intents)
        assert all(row.status == "pending" for row in delivered_intents)
    finally:
        db.close()


def test_support_case_assignment_requires_active_org_membership_and_workspace_grant(client):
    org, ws = client.org_id, client.ws_id
    contract_id = _create_executed_contract(client, "AG-2026-SUPPORT-ASSIGNMENT")
    created = client.post(
        f"/v1/orgs/{org}/operations/support-cases", headers=headers(),
        json={"workspace_id": ws, "contract_id": contract_id,
              "title": "Assignment test", "description": "Validate workspace-scoped assignment.",
              "category": "request", "priority": "normal"},
    )
    assert created.status_code == 201, created.text
    case_id = created.json()["id"]

    db = client.session_factory()
    try:
        ungranted = User(email="ungranted-support@example.test", display_name="No Workspace Grant")
        granted = User(email="granted-support@example.test", display_name="Workspace Member")
        db.add_all([ungranted, granted])
        db.flush()
        db.add_all([
            Membership(org_id=org, user_id=ungranted.id, role=Role.operator),
            Membership(org_id=org, user_id=granted.id, role=Role.operator),
            WorkspaceGrant(org_id=org, workspace_id=ws, user_id=granted.id, granted_by=client.user_id),
        ])
        db.commit()
        ungranted_id, granted_id = ungranted.id, granted.id
    finally:
        db.close()

    denied = client.patch(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/assignee",
        headers=headers(),
        json={"workspace_id": ws, "assignee_user_id": ungranted_id},
    )
    assert denied.status_code == 422

    assigned = client.patch(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/assignee",
        headers=headers(),
        json={"workspace_id": ws, "assignee_user_id": granted_id},
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["assigned_to_user_id"] == granted_id

    unassigned = client.patch(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/assignee",
        headers=headers(),
        json={"workspace_id": ws, "assignee_user_id": None},
    )
    assert unassigned.status_code == 200, unassigned.text
    assert unassigned.json()["assigned_to_user_id"] is None


def test_support_assignee_roster_contains_only_active_workspace_members(client):
    org, ws = client.org_id, client.ws_id
    db = client.session_factory()
    try:
        granted = User(email="roster-granted@example.test", display_name="Workspace Operator")
        ungranted = User(email="roster-ungranted@example.test", display_name="Other Workspace User")
        inactive = User(email="roster-inactive@example.test", display_name="Inactive User", active=False)
        db.add_all([granted, ungranted, inactive])
        db.flush()
        db.add_all([
            Membership(org_id=org, user_id=granted.id, role=Role.operator),
            Membership(org_id=org, user_id=ungranted.id, role=Role.operator),
            Membership(org_id=org, user_id=inactive.id, role=Role.operator),
            WorkspaceGrant(org_id=org, workspace_id=ws, user_id=granted.id, granted_by=client.user_id),
            WorkspaceGrant(org_id=org, workspace_id=ws, user_id=inactive.id, granted_by=client.user_id),
        ])
        db.commit()
        granted_id, ungranted_id, inactive_id = granted.id, ungranted.id, inactive.id
    finally:
        db.close()

    response = client.get(
        f"/v1/orgs/{org}/operations/support-cases/assignees?workspace_id={ws}",
        headers=headers(),
    )
    assert response.status_code == 200, response.text
    rows = response.json()
    ids = {row["id"] for row in rows}
    assert granted_id in ids
    assert ungranted_id not in ids
    assert inactive_id not in ids
    assert all(set(row) == {"id", "display_name", "role"} for row in rows)


def test_support_case_escalation_is_manual_sequential_and_audited(client):
    org, ws = client.org_id, client.ws_id
    contract_id = _create_executed_contract(client, "AG-2026-SUPPORT-ESCALATION")
    created = client.post(
        f"/v1/orgs/{org}/operations/support-cases", headers=headers(),
        json={"workspace_id": ws, "contract_id": contract_id,
              "title": "Escalation test", "description": "Validate auditable escalation tracking.",
              "category": "incident", "priority": "high"},
    )
    assert created.status_code == 201, created.text
    case_id = created.json()["id"]

    invalid_reason = client.post(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/escalate",
        headers=headers(), json={"workspace_id": ws, "level": 1, "reason": "urgent"},
    )
    assert invalid_reason.status_code == 422

    first = client.post(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/escalate",
        headers=headers(), json={"workspace_id": ws, "level": 1, "reason": "Response deadline at risk; needs lead review."},
    )
    assert first.status_code == 200, first.text
    assert first.json()["escalation_level"] == 1
    assert first.json()["escalation_reason"] == "Response deadline at risk; needs lead review."
    assert first.json()["escalated_by_user_id"] == client.user_id
    assert first.json()["escalated_at"] is not None

    skipped = client.post(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/escalate",
        headers=headers(), json={"workspace_id": ws, "level": 3, "reason": "Escalate directly to executive review."},
    )
    assert skipped.status_code == 409

    second = client.post(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/escalate",
        headers=headers(), json={"workspace_id": ws, "level": 2, "reason": "Still unresolved; request department lead intervention."},
    )
    assert second.status_code == 200, second.text
    assert second.json()["escalation_level"] == 2

    history = client.get(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/history?workspace_id={ws}",
        headers=headers(),
    )
    assert history.status_code == 200
    escalation_events = [row for row in history.json() if row["event_type"] == "support.case_escalated"]
    assert len(escalation_events) == 2
    assert escalation_events[0]["payload"]["to_level"] == 1
    assert escalation_events[1]["payload"]["to_level"] == 2


def test_support_mutations_persist_outbox_events_with_business_changes(client):
    org, ws = client.org_id, client.ws_id
    contract_id = _create_executed_contract(client, "AG-2026-SUPPORT-OUTBOX")
    created = client.post(
        f"/v1/orgs/{org}/operations/support-cases", headers=headers(),
        json={"workspace_id": ws, "contract_id": contract_id,
              "title": "Outbox coverage", "description": "Verify all support changes emit durable events.",
              "category": "incident", "priority": "normal"},
    )
    assert created.status_code == 201, created.text
    case_id = created.json()["id"]

    transitioned = client.patch(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/status",
        headers=headers(),
        json={"workspace_id": ws, "status": "in_progress", "note": "Investigation has started."},
    )
    assert transitioned.status_code == 200, transitioned.text

    db = client.session_factory()
    try:
        assignee = User(email="outbox-assignee@example.test", display_name="Outbox Assignee")
        db.add(assignee)
        db.flush()
        db.add(Membership(org_id=org, user_id=assignee.id, role=Role.operator))
        db.add(WorkspaceGrant(org_id=org, workspace_id=ws, user_id=assignee.id, granted_by=client.user_id))
        db.commit()
        assignee_id = assignee.id
    finally:
        db.close()

    assigned = client.patch(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/assignee",
        headers=headers(),
        json={"workspace_id": ws, "assignee_user_id": assignee_id},
    )
    assert assigned.status_code == 200, assigned.text

    message = client.post(
        f"/v1/orgs/{org}/operations/support-cases/{case_id}/messages",
        headers=headers(),
        json={"workspace_id": ws, "kind": "internal_note", "body": "Engineering owner has been notified internally."},
    )
    assert message.status_code == 201, message.text

    db = client.session_factory()
    try:
        events = db.query(OutboxEvent).filter(
            OutboxEvent.org_id == org,
            OutboxEvent.workspace_id == ws,
            OutboxEvent.aggregate_type == "support_case",
            OutboxEvent.aggregate_id == case_id,
        ).all()
        by_type = {event.event_type: event for event in events}
        assert {
            "support.case_created",
            "support.case_status_changed",
            "support.case_assignee_changed",
            "support.case_message_recorded",
        }.issubset(by_type)
        assert all(event.status == "pending" for event in events)
        assert all(event.idempotency_key for event in events)
    finally:
        db.close()

def test_onboarding_checklist_evidence_is_sanitized_and_emits_outbox_event(client):
    contract_id = _create_executed_contract(client, "AG-2026-ONBOARDING-PRIVACY")
    created = client.post(
        f"/v1/orgs/{client.org_id}/operations/onboardings",
        headers=headers(), json={"workspace_id": client.ws_id, "contract_id": contract_id},
    )
    assert created.status_code == 201, created.text
    onboarding_id = created.json()["id"]
    checklist = client.get(
        f"/v1/orgs/{client.org_id}/operations/onboardings/{onboarding_id}/checklist",
        headers=headers(),
    )
    assert checklist.status_code == 200
    item = checklist.json()[0]

    secret = "sk-ant-api-1234567890abcdefghijkl"
    blocked = client.patch(
        f"/v1/orgs/{client.org_id}/operations/onboardings/{onboarding_id}/checklist/{item['id']}",
        headers=headers(),
        json={"status": "completed", "note": f"Credentials supplied: {secret}"},
    )
    assert blocked.status_code == 422
    assert secret not in blocked.text

    updated = client.patch(
        f"/v1/orgs/{client.org_id}/operations/onboardings/{onboarding_id}/checklist/{item['id']}",
        headers=headers(),
        json={"status": "completed", "note": "Confirmed with client contact jane.doe@example.com."},
    )
    assert updated.status_code == 200, updated.text
    assert "jane.doe@example.com" not in updated.json()["completion_note"]

    db = client.session_factory()
    try:
        event = db.query(OutboxEvent).filter_by(
            org_id=client.org_id, workspace_id=client.ws_id,
            event_type="delivery.onboarding_checklist_updated",
            aggregate_type="onboarding_checklist_item", aggregate_id=item["id"],
        ).one()
        assert event.status == "pending"
        assert "jane.doe@example.com" not in str(event.payload)
    finally:
        db.close()


def test_onboarding_rejection_frontend_sends_workspace_scope():
    source = (Path(__file__).parents[1] / "frontend/app/onboardings/page.tsx").read_text()
    assert "reject-activation?workspace_id=${encodeURIComponent(workspace)}" in source


def test_onboarding_models_declare_composite_parent_scope_constraints():
    onboarding_constraints = {constraint.name for constraint in ClientOnboarding.__table__.constraints}
    assert "uq_client_onboardings_scope_id" in onboarding_constraints
    assert "fk_onboardings_client_scope" in onboarding_constraints
    assert "fk_onboardings_contract_client_scope" in onboarding_constraints
    assert "fk_onboardings_project_client_scope" in onboarding_constraints
    assert "fk_onboardings_approval_scope" in onboarding_constraints

    contract_constraints = {constraint.name for constraint in ContractRecord.__table__.constraints}
    assert "fk_contract_records_client_scope" in contract_constraints
    assert "uq_contract_records_scope_client" in contract_constraints

    checklist_constraints = {constraint.name for constraint in OnboardingChecklistItem.__table__.constraints}
    assert "uq_onboarding_checklist_scope_id" in checklist_constraints
    assert "fk_onboarding_checklist_parent_scope" in checklist_constraints





def test_scope_change_approval_hides_non_pending_resource_without_workspace_grant(client):
    """A same-org member must not learn a hidden scope-change's business state."""
    db = client.session_factory()
    try:
        private_workspace = Workspace(
            id="ops-private-scope-ws", org_id=client.org_id,
            name="Private scope workspace",
        )
        db.add(private_workspace)
        db.flush()
        private_project = Project(
            org_id=client.org_id, workspace_id=private_workspace.id,
            name="Private scope project", budget_minor=1000,
            contract_value_minor=1000, estimated_hours=10,
            currency="INR", owner_user_id=client.user_id,
        )
        db.add(private_project)
        db.flush()
        change = ScopeChangeRequest(
            org_id=client.org_id, workspace_id=private_workspace.id,
            project_id=private_project.id, title="Private completed change",
            description="Hidden request", impact_summary="Hidden state",
            estimated_hours_delta=1, budget_delta_minor=1,
            contract_value_delta_minor=1, schedule_days_delta=1,
            status="approved", requested_by=client.user_id,
        )
        db.add(change)
        db.commit()
        change_id = change.id
    finally:
        db.close()

    response = client.post(
        f"/v1/orgs/{client.org_id}/operations/scope-changes/{change_id}/approve",
        headers=headers(), json={"approval_id": "not-visible"},
    )

    assert response.status_code == 404

def test_canonical_outbox_summary_is_founder_only_and_workspace_scoped(client):
    db = client.session_factory()
    try:
        db.add_all([
            OutboxEvent(
                org_id=client.org_id,
                workspace_id=client.ws_id,
                event_type="test.canonical_pending",
                schema_version=1,
                aggregate_type="test",
                aggregate_id="canonical-pending",
                idempotency_key="canonical-health-pending",
                payload={"private": "must-not-be-returned"},
                status="pending",
                attempts=0,
            ),
            OutboxEvent(
                org_id=client.org_id,
                workspace_id=client.other_ws_id,
                event_type="test.other_workspace_dead",
                schema_version=1,
                aggregate_type="test",
                aggregate_id="other-dead",
                idempotency_key="canonical-health-other-dead",
                payload={},
                status="dead_letter",
                attempts=8,
            ),
        ])
        db.commit()
    finally:
        db.close()

    response = client.get(
        f"/v1/orgs/{client.org_id}/workspaces/{client.ws_id}/outbox/summary",
        headers=headers(),
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["counts"]["pending"] == 1
    assert data["counts"]["dead_letter"] == 0
    assert data["total"] == 1
    assert "payload" not in data
    assert "idempotency_key" not in data
    assert "private" not in response.text


def test_canonical_outbox_summary_denies_member_without_founder_authority(client):
    db = client.session_factory()
    try:
        member = User(
            email="canonical-outbox-member@example.test",
            display_name="Canonical Outbox Member",
        )
        db.add(member)
        db.flush()
        db.add(Membership(
            org_id=client.org_id,
            user_id=member.id,
            role=Role.operator,
        ))
        db.commit()
        db.add(WorkspaceGrant(
            org_id=client.org_id,
            workspace_id=client.ws_id,
            user_id=member.id,
            granted_by=client.user_id,
        ))
        db.commit()
        client.set_principal(member)

        response = client.get(
            f"/v1/orgs/{client.org_id}/workspaces/{client.ws_id}/outbox/summary",
            headers=headers(),
        )
        assert response.status_code == 403
    finally:
        db.close()




def _create_operational_alert(client, *, workspace_id=None, status="active"):
    now = datetime.now(timezone.utc)
    db = client.session_factory()
    try:
        alert = OperationalAlert(
            org_id=client.org_id,
            workspace_id=workspace_id or client.ws_id,
            source="outbox",
            alert_key="pending_age_exceeded",
            severity="warning",
            status=status,
            facts={"oldest_pending_age_seconds": 1200},
            occurrence_count=1,
            first_observed_at=now,
            last_observed_at=now,
            resolved_at=now if status == "resolved" else None,
        )
        db.add(alert)
        db.commit()
        return alert.id
    finally:
        db.close()


def test_founder_can_list_and_acknowledge_workspace_alert_once(client):
    alert_id = _create_operational_alert(client)
    url = (
        f"/v1/orgs/{client.org_id}/workspaces/{client.ws_id}"
        "/operational-alerts"
    )
    listed = client.get(url, headers=headers())
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["items"]) == 1
    assert listed.json()["items"][0]["id"] == alert_id

    detail = client.get(f"{url}/{alert_id}", headers=headers())
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == alert_id
    assert detail.json()["status"] == "active"

    acknowledged = client.post(
        f"{url}/{alert_id}/acknowledge", headers=headers(),
    )
    assert acknowledged.status_code == 200, acknowledged.text
    assert acknowledged.json()["status"] == "acknowledged"
    assert acknowledged.json()["acknowledged_by_user_id"] == client.user_id
    assert acknowledged.json()["acknowledged_at"] is not None

    repeated = client.post(
        f"{url}/{alert_id}/acknowledge", headers=headers(),
    )
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["status"] == "acknowledged"

    db = client.session_factory()
    try:
        events = db.query(AuditEvent).filter_by(
            event_type="operational_alert.acknowledged",
            resource_id=alert_id,
        ).all()
        assert len(events) == 1
        assert events[0].actor_user_id == client.user_id
        assert events[0].workspace_id == client.ws_id
    finally:
        db.close()


def test_operational_alert_routes_enforce_exact_workspace_and_founder_authority(client):
    other_workspace_alert = _create_operational_alert(
        client, workspace_id=client.other_ws_id,
    )
    url = (
        f"/v1/orgs/{client.org_id}/workspaces/{client.ws_id}"
        f"/operational-alerts/{other_workspace_alert}/acknowledge"
    )
    response = client.post(url, headers=headers())
    assert response.status_code == 404
    own_workspace_alerts = client.get(
        f"/v1/orgs/{client.org_id}/workspaces/{client.ws_id}/operational-alerts",
        headers=headers(),
    )
    assert own_workspace_alerts.status_code == 200
    assert own_workspace_alerts.json()["items"] == []

    db = client.session_factory()
    try:
        member = User(
            email="alert-reader@example.test",
            display_name="Alert Reader",
        )
        db.add(member)
        db.flush()
        db.add(Membership(
            org_id=client.org_id, user_id=member.id, role=Role.operator,
        ))
        db.add(WorkspaceGrant(
            org_id=client.org_id, workspace_id=client.ws_id,
            user_id=member.id, granted_by=client.user_id,
        ))
        db.commit()
        client.set_principal(member)
        denied = client.get(
            f"/v1/orgs/{client.org_id}/workspaces/{client.ws_id}/operational-alerts",
            headers=headers(),
        )
        assert denied.status_code == 403
    finally:
        db.close()


def test_resolved_operational_alert_cannot_be_acknowledged(client):
    alert_id = _create_operational_alert(client, status="resolved")
    response = client.post(
        f"/v1/orgs/{client.org_id}/workspaces/{client.ws_id}"
        f"/operational-alerts/{alert_id}/acknowledge",
        headers=headers(),
    )
    assert response.status_code == 409



def test_organization_owner_without_founder_authority_cannot_read_operational_alerts(client):
    db = client.session_factory()
    try:
        org_owner = User(
            email="org-owner-without-founder@example.test",
            display_name="Organization Owner",
        )
        db.add(org_owner)
        db.flush()
        db.add(Membership(
            org_id=client.org_id,
            user_id=org_owner.id,
            role=Role.owner,
        ))
        db.add(WorkspaceGrant(
            org_id=client.org_id,
            workspace_id=client.ws_id,
            user_id=org_owner.id,
            granted_by=client.user_id,
        ))
        db.commit()
        client.set_principal(org_owner)

        response = client.get(
            f"/v1/orgs/{client.org_id}/workspaces/{client.ws_id}/operational-alerts",
            headers=headers(),
        )
        assert response.status_code == 403
    finally:
        db.close()
