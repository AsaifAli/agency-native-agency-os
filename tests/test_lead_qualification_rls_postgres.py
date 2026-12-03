"""Live PostgreSQL RLS and database-guard tests for lead qualification assessments."""

import os
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.db import set_rls_context, verify_postgres_role
from app.domain_models import Lead, LeadResearchRecord, LeadQualificationAssessment, LeadQualificationEvidence
from app.models import (
    FounderAuthority, Membership, Organization, Role, User, Workspace, WorkspaceGrant,
)

ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
APP_URL = os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and APP_URL),
    reason="Set PostgreSQL admin and app URLs for live qualification RLS tests",
)


def test_lead_qualification_is_workspace_scoped_and_founder_decisions_are_guarded():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    org = Organization(name=f"Qualification RLS {suffix}")
    founder = User(email=f"qualification-founder-{suffix}@example.test")
    org_owner_without_founder_grant = User(
        email=f"qualification-owner-{suffix}@example.test"
    )

    try:
        verify_postgres_role(
            app_engine,
            expected_bypassrls=False,
            require_rls=True,
            expected_role="agency_os_test_app",
        )

        with Admin() as db:
            db.add_all([org, founder, org_owner_without_founder_grant])
            db.flush()
            org_id = org.id
            founder_id = founder.id
            owner_id = org_owner_without_founder_grant.id
            granted_workspace = Workspace(
                org_id=org.id, name="Granted qualification workspace",
                created_by=founder.id,
            )
            hidden_workspace = Workspace(
                org_id=org.id, name="Un-granted qualification workspace",
                created_by=founder.id,
            )
            db.add_all([granted_workspace, hidden_workspace])
            db.flush()
            db.add_all([
                Membership(org_id=org.id, user_id=founder.id, role=Role.owner),
                Membership(
                    org_id=org.id, user_id=org_owner_without_founder_grant.id,
                    role=Role.owner,
                ),
                WorkspaceGrant(
                    org_id=org.id, workspace_id=granted_workspace.id,
                    user_id=founder.id, granted_by=founder.id,
                ),
                WorkspaceGrant(
                    org_id=org.id, workspace_id=granted_workspace.id,
                    user_id=org_owner_without_founder_grant.id,
                    granted_by=founder.id,
                ),
                FounderAuthority(org_id=org.id, user_id=founder.id, active=True),
            ])
            db.flush()

            granted_lead = Lead(
                org_id=org.id, workspace_id=granted_workspace.id,
                company_name="Granted synthetic lead", source="synthetic_test",
                created_by=founder.id,
            )
            hidden_lead = Lead(
                org_id=org.id, workspace_id=hidden_workspace.id,
                company_name="Hidden synthetic lead", source="synthetic_test",
                created_by=founder.id,
            )
            same_workspace_other_lead = Lead(
                org_id=org.id, workspace_id=granted_workspace.id,
                company_name="Other same-workspace synthetic lead",
                source="synthetic_test", created_by=founder.id,
            )
            db.add_all([granted_lead, hidden_lead, same_workspace_other_lead])
            db.flush()

            granted_research = LeadResearchRecord(
                org_id=org.id, workspace_id=granted_workspace.id,
                lead_id=granted_lead.id, summary="Synthetic fit evidence",
                fit_score=82, confidence_score=91, created_by=founder.id,
                source_references=[],
            )
            hidden_research = LeadResearchRecord(
                org_id=org.id, workspace_id=hidden_workspace.id,
                lead_id=hidden_lead.id, summary="Hidden synthetic evidence",
                fit_score=75, confidence_score=80, created_by=founder.id,
                source_references=[],
            )
            same_workspace_other_research = LeadResearchRecord(
                org_id=org.id, workspace_id=granted_workspace.id,
                lead_id=same_workspace_other_lead.id,
                summary="Evidence belonging to a different lead in the same workspace",
                fit_score=70, confidence_score=85, created_by=founder.id,
                source_references=[],
            )
            db.add_all([granted_research, hidden_research, same_workspace_other_research])
            db.flush()

            granted_assessment = LeadQualificationAssessment(
                org_id=org.id, workspace_id=granted_workspace.id,
                lead_id=granted_lead.id, score=82, confidence_score=91,
                recommendation="qualified",
                score_components={"fit": 82, "confidence": 91},
                created_by=founder.id,
            )
            hidden_assessment = LeadQualificationAssessment(
                org_id=org.id, workspace_id=hidden_workspace.id,
                lead_id=hidden_lead.id, score=75, confidence_score=80,
                recommendation="review_required",
                score_components={"fit": 75, "confidence": 80},
                created_by=founder.id,
            )
            db.add_all([granted_assessment, hidden_assessment])
            db.flush()
            granted_research_id = granted_research.id
            db.add_all([
                LeadQualificationEvidence(
                    org_id=org.id, workspace_id=granted_workspace.id,
                    lead_id=granted_lead.id, assessment_id=granted_assessment.id,
                    research_record_id=granted_research.id, position=0,
                ),
                LeadQualificationEvidence(
                    org_id=org.id, workspace_id=hidden_workspace.id,
                    lead_id=hidden_lead.id, assessment_id=hidden_assessment.id,
                    research_record_id=hidden_research.id, position=0,
                ),
            ])
            founder_id = founder.id
            org_id = org.id
            org_owner_id = org_owner_without_founder_grant.id
            db.commit()

            # Same-workspace evidence is not sufficient: the research record
            # must belong to the exact lead attached to the assessment.
            with pytest.raises(DBAPIError):
                db.add(LeadQualificationEvidence(
                    org_id=org.id, workspace_id=granted_workspace.id,
                    lead_id=granted_lead.id, assessment_id=granted_assessment.id,
                    research_record_id=same_workspace_other_research.id,
                    position=1,
                ))
                db.flush()
            db.rollback()

            granted_assessment_id = granted_assessment.id
            hidden_assessment_id = hidden_assessment.id
            hidden_lead_id = hidden_lead.id
            hidden_workspace_id = hidden_workspace.id
            granted_workspace_id = granted_workspace.id

        with App() as db:
            set_rls_context(db, user_id=founder_id)
            visible = db.query(LeadQualificationAssessment).all()
            assert [row.id for row in visible] == [granted_assessment_id]
            assert db.query(LeadQualificationAssessment).filter_by(
                id=hidden_assessment_id
            ).first() is None
            visible_evidence = db.query(LeadQualificationEvidence).all()
            assert len(visible_evidence) == 1
            assert visible_evidence[0].assessment_id == granted_assessment_id

            # A valid lead in another workspace must still fail the RLS WITH CHECK.
            db.add(LeadQualificationAssessment(
                org_id=org_id, workspace_id=hidden_workspace_id,
                lead_id=hidden_lead_id, score=60, confidence_score=60,
                recommendation="review_required",
                score_components={"fit": 60, "confidence": 60},
                created_by=founder_id,
            ))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        # Organization owner membership is not founder authority. The member
        # has workspace access and UPDATE column grants, but the trigger rejects
        # a decision unless the authenticated actor has an explicit founder grant.
        with App() as db:
            set_rls_context(db, user_id=owner_id)
            row = db.query(LeadQualificationAssessment).filter_by(
                id=granted_assessment_id
            ).one()
            row.decision = "accepted"
            row.rationale = "Owner role alone is insufficient."
            row.decided_by_user_id = owner_id
            row.decided_at = datetime.now(timezone.utc)
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        # Explicit founder authority permits exactly one decision transition.
        with App() as db:
            set_rls_context(db, user_id=founder_id)
            row = db.query(LeadQualificationAssessment).filter_by(
                id=granted_assessment_id
            ).one()
            row.decision = "accepted"
            row.rationale = "Reviewed against the cited research evidence."
            row.decided_by_user_id = founder_id
            row.decided_at = datetime.now(timezone.utc)
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=founder_id)
            row = db.query(LeadQualificationAssessment).filter_by(
                id=granted_assessment_id
            ).one()
            assert row.decision == "accepted"
            row.decision = "rejected"
            row.rationale = "Attempt to overwrite the founder decision."
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

            # The application role has no DELETE privilege on this table.
            set_rls_context(db, user_id=founder_id)
            row = db.query(LeadQualificationAssessment).filter_by(
                id=granted_assessment_id
            ).one()
            db.delete(row)
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        # Even the privileged migration/admin role cannot rewrite evidence or
        # delete the assessment: the database trigger is the final guard.
        with Admin() as db:
            row = db.query(LeadQualificationAssessment).filter_by(
                id=granted_assessment_id
            ).one()
            row.score = 99
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        with Admin() as db:
            research = db.query(LeadResearchRecord).filter_by(
                id=granted_research_id
            ).one()
            research.summary = "Attempt to rewrite immutable research evidence"
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        with Admin() as db:
            research = db.query(LeadResearchRecord).filter_by(
                id=granted_research_id
            ).one()
            db.delete(research)
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        with Admin() as db:
            evidence = db.query(LeadQualificationEvidence).filter_by(
                assessment_id=granted_assessment_id
            ).one()
            evidence.position = 1
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        with Admin() as db:
            evidence = db.query(LeadQualificationEvidence).filter_by(
                assessment_id=granted_assessment_id
            ).one()
            db.delete(evidence)
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        with Admin() as db:
            row = db.query(LeadQualificationAssessment).filter_by(
                id=granted_assessment_id
            ).one()
            db.delete(row)
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

    finally:
        # The assessment table is deliberately undeletable, including to the
        # migration role. This test uses unique synthetic fixtures in the
        # disposable CI PostgreSQL database; preserve the evidence rows.
        app_engine.dispose()
        admin_engine.dispose()
