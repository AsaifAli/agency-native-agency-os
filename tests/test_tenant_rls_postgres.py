"""Live RLS isolation tests; require migrated PG16 and separate admin/app roles."""
import os
import uuid
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import DBAPIError
from app.db import set_rls_context, verify_postgres_role
from app.auth import has_founder_authority
from app.models import Artifact, AuditEvent, Approval, ApprovalStatus, FounderAuthority, Membership, Organization, Role, Task, User, Workspace, WorkspaceGrant
from app.security_models import BrowserSession, MachineIdentity
from app.domain_models import Client, LeadResearchDraft, Project
from app.private_ops_models import KnowledgeItem
from app.private_ops_models import LearningCandidate
from app.red_team_models import (
    RedTeamAssessment, RedTeamScenarioAttempt, RedTeamFinding,
    RedTeamFindingRiskAcceptance, RedTeamReleaseDecision, RedTeamEvidenceObject,
)

ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
APP_URL = os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL")
pytestmark = pytest.mark.skipif(not (ADMIN_URL and APP_URL),
    reason="Set AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL and AGENCY_OS_TEST_RLS_DATABASE_URL for live RLS tests")


def test_postgres_rls_blocks_cross_org_reads_writes_and_pool_context_leaks():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_size=1, max_overflow=0, pool_pre_ping=True)
    Admin, App = sessionmaker(bind=admin_engine, expire_on_commit=False), sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    org_a, org_b = Organization(name=f"RLS A {suffix}"), Organization(name=f"RLS B {suffix}")
    user_a, user_b = User(email=f"rls-a-{suffix}@example.test"), User(email=f"rls-b-{suffix}@example.test")
    session_hash_a, session_hash_b = f"a{suffix}".ljust(64, "a"), f"b{suffix}".ljust(64, "b")
    try:
        verify_postgres_role(app_engine, expected_bypassrls=False, require_rls=True, expected_role="agency_os_test_app")
        with Admin() as db:
            db.add_all([org_a, org_b, user_a, user_b]); db.flush()
            ws_a = Workspace(org_id=org_a.id, name="Workspace A", created_by=user_a.id)
            ws_a2 = Workspace(org_id=org_a.id, name="Workspace A Other", created_by=user_a.id)
            ws_b = Workspace(org_id=org_b.id, name="Workspace B", created_by=user_b.id)
            db.add_all([ws_a, ws_a2, ws_b]); db.flush()
            db.add_all([
                BrowserSession(user_id=user_a.id, token_hash=session_hash_a,
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=1)),
                BrowserSession(user_id=user_b.id, token_hash=session_hash_b,
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=1)),
                Membership(org_id=org_a.id, user_id=user_a.id, role=Role.owner),
                Membership(org_id=org_b.id, user_id=user_b.id, role=Role.owner),
                WorkspaceGrant(org_id=org_a.id, workspace_id=ws_a.id, user_id=user_a.id, granted_by=user_a.id),
                WorkspaceGrant(org_id=org_b.id, workspace_id=ws_b.id, user_id=user_b.id, granted_by=user_b.id),
                Task(org_id=org_a.id, workspace_id=ws_a.id, title="Tenant A", created_by=user_a.id),
                Task(org_id=org_a.id, workspace_id=ws_a2.id, title="Tenant A Other Workspace", created_by=user_a.id),
                Task(org_id=org_b.id, workspace_id=ws_b.id, title="Tenant B", created_by=user_b.id),
                LearningCandidate(org_id=org_a.id, workspace_id=ws_a.id, title="Learning A",
                    content="Workspace A lesson", evidence_summary="Verified synthetic source",
                    source_type="execution", source_reference=f"execution-a-{suffix}",
                    data_class="synthetic", confidence=0.9, idempotency_key=f"learning-a-{suffix}",
                    created_by=user_a.id),
                LearningCandidate(org_id=org_a.id, workspace_id=ws_a2.id, title="Learning A2",
                    content="Workspace A2 lesson", evidence_summary="Verified synthetic source",
                    source_type="execution", source_reference=f"execution-a2-{suffix}",
                    data_class="synthetic", confidence=0.9, idempotency_key=f"learning-a2-{suffix}",
                    created_by=user_a.id),
                LearningCandidate(org_id=org_b.id, workspace_id=ws_b.id, title="Learning B",
                    content="Workspace B lesson", evidence_summary="Verified synthetic source",
                    source_type="execution", source_reference=f"execution-b-{suffix}",
                    data_class="synthetic", confidence=0.9, idempotency_key=f"learning-b-{suffix}",
                    created_by=user_b.id),
            ]); db.commit()
        with App() as db:
            set_rls_context(db, user_id=user_a.id)
            assert {r.title for r in db.query(Task).all()} == {"Tenant A"}
            assert {r.id for r in db.query(Workspace).all()} == {ws_a.id}
            assert {r.token_hash for r in db.query(BrowserSession).all()} == {session_hash_a}
            assert {r.title for r in db.query(LearningCandidate).all()} == {"Learning A"}
            db.commit()
        # Revocation must take effect on the next transaction even when the
        # same pooled API connection is reused.
        with Admin() as db:
            grant = db.query(WorkspaceGrant).filter_by(
                org_id=org_a.id, workspace_id=ws_a.id, user_id=user_a.id,
                revoked_at=None,
            ).one()
            grant.revoked_at = datetime.now(timezone.utc)
            db.commit()
        with App() as db:
            set_rls_context(db, user_id=user_a.id)
            assert db.query(Task).count() == 0
            assert db.query(LearningCandidate).count() == 0
            db.commit()
        with Admin() as db:
            grant = db.query(WorkspaceGrant).filter_by(id=grant.id).one()
            grant.revoked_at = None
            db.commit()
        with App() as db:
            set_rls_context(db, browser_session_token_hash=session_hash_b)
            assert {r.token_hash for r in db.query(BrowserSession).all()} == {session_hash_b}
            db.commit()
        with App() as db:
            set_rls_context(db, machine_org_id=org_a.id, machine_workspace_id=ws_a.id)
            assert {r.title for r in db.query(Task).all()} == {"Tenant A"}
            assert {r.id for r in db.query(Workspace).all()} == {ws_a.id}
            db.commit()
        with App() as db:
            assert db.query(Task).count() == 0
            db.commit()
        with App() as db:
            set_rls_context(db, user_id=user_a.id)
            db.add(Task(org_id=org_a.id, workspace_id=ws_a2.id, title="Cross-workspace write", created_by=user_a.id))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()
            db.add(LearningCandidate(org_id=org_a.id, workspace_id=ws_a2.id, title="Cross-workspace lesson",
                content="Must not write", evidence_summary="No", source_type="execution",
                source_reference=f"execution-cross-{suffix}", data_class="synthetic", confidence=0.5,
                idempotency_key=f"learning-cross-{suffix}", created_by=user_a.id))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()
            db.add(Task(org_id=org_b.id, workspace_id=ws_b.id, title="Cross-org write", created_by=user_a.id))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()
    finally:
        with Admin() as db:
            db.query(BrowserSession).filter(BrowserSession.token_hash.in_([session_hash_a, session_hash_b])).delete(synchronize_session=False)
            db.query(LearningCandidate).filter(LearningCandidate.org_id.in_([org_a.id, org_b.id])).delete(synchronize_session=False)
            db.query(WorkspaceGrant).filter(WorkspaceGrant.org_id.in_([org_a.id, org_b.id])).delete(synchronize_session=False)
            db.query(Task).filter(Task.org_id.in_([org_a.id, org_b.id])).delete(synchronize_session=False)
            db.query(Membership).filter(Membership.org_id.in_([org_a.id, org_b.id])).delete(synchronize_session=False)
            db.query(Workspace).filter(Workspace.org_id.in_([org_a.id, org_b.id])).delete(synchronize_session=False)
            db.query(Organization).filter(Organization.id.in_([org_a.id, org_b.id])).delete(synchronize_session=False)
            db.query(User).filter(User.id.in_([user_a.id, user_b.id])).delete(synchronize_session=False)
            db.commit()
        app_engine.dispose(); admin_engine.dispose()



def test_postgres_workspace_grant_functions_require_authority_and_audit_changes():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_size=1, max_overflow=0, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    org = Organization(name=f"Grant function org {suffix}")
    founder = User(email=f"grant-founder-{suffix}@example.test")
    member = User(email=f"grant-member-{suffix}@example.test")
    outsider = User(email=f"grant-outsider-{suffix}@example.test")
    try:
        with Admin() as db:
            db.add_all([org, founder, member, outsider])
            db.flush()
            workspace = Workspace(org_id=org.id, name="Grant lifecycle", created_by=founder.id)
            db.add(workspace)
            db.flush()
            db.add_all([
                Membership(org_id=org.id, user_id=founder.id, role=Role.owner),
                Membership(org_id=org.id, user_id=member.id, role=Role.viewer),
                Membership(org_id=org.id, user_id=outsider.id, role=Role.owner),
                FounderAuthority(org_id=org.id, user_id=founder.id, active=True),
                Task(org_id=org.id, workspace_id=workspace.id,
                     title="Grant lifecycle task", created_by=founder.id),
            ])
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=founder.id)
            creator_grant_id = db.execute(
                text("SELECT agency_os_private.grant_workspace_access(:org, :workspace, :target, :actor)"),
                {"org": org.id, "workspace": workspace.id,
                 "target": founder.id, "actor": founder.id},
            ).scalar_one()
            member_grant_id = db.execute(
                text("SELECT agency_os_private.grant_workspace_access(:org, :workspace, :target, :actor)"),
                {"org": org.id, "workspace": workspace.id,
                 "target": member.id, "actor": founder.id},
            ).scalar_one()
            assert creator_grant_id and member_grant_id
            # SECURITY DEFINER predicates may answer only for the authenticated
            # transaction identity, never for an arbitrary actor argument.
            assert db.execute(text(
                "SELECT agency_os_private.user_has_org_access(:org, :actor)"
            ), {"org": org.id, "actor": founder.id}).scalar_one() is True
            assert db.execute(text(
                "SELECT agency_os_private.user_has_org_access(:org, :actor)"
            ), {"org": org.id, "actor": member.id}).scalar_one() is False
            assert db.execute(text(
                "SELECT agency_os_private.user_has_workspace_access(:org, :workspace, :actor)"
            ), {"org": org.id, "workspace": workspace.id, "actor": founder.id}).scalar_one() is True
            assert db.execute(text(
                "SELECT agency_os_private.user_has_workspace_access(:org, :workspace, :actor)"
            ), {"org": org.id, "workspace": workspace.id, "actor": member.id}).scalar_one() is False
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=outsider.id)
            assert db.execute(text(
                "SELECT agency_os_private.user_has_org_access(:org, :actor)"
            ), {"org": org.id, "actor": founder.id}).scalar_one() is False
            assert db.execute(text(
                "SELECT agency_os_private.user_has_workspace_access(:org, :workspace, :actor)"
            ), {"org": org.id, "workspace": workspace.id, "actor": founder.id}).scalar_one() is False
            with pytest.raises(DBAPIError):
                db.execute(
                    text("SELECT agency_os_private.grant_workspace_access(:org, :workspace, :target, :actor)"),
                    {"org": org.id, "workspace": workspace.id,
                     "target": outsider.id, "actor": outsider.id},
                )
            db.rollback()

        with App() as db:
            set_rls_context(db, user_id=member.id)
            assert db.query(Task).filter_by(org_id=org.id, workspace_id=workspace.id).count() == 1
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=founder.id)
            assert db.execute(
                text("SELECT agency_os_private.revoke_workspace_access(:org, :workspace, :target, :actor)"),
                {"org": org.id, "workspace": workspace.id,
                 "target": member.id, "actor": founder.id},
            ).scalar_one() is True
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=member.id)
            assert db.query(Task).filter_by(org_id=org.id, workspace_id=workspace.id).count() == 0
            db.commit()

        with Admin() as db:
            events = db.query(AuditEvent).filter(
                AuditEvent.org_id == org.id,
                AuditEvent.event_type.in_([
                    "workspace.access_granted", "workspace.access_revoked",
                ]),
            ).all()
            assert len(events) == 3
            assert {event.event_type for event in events} == {
                "workspace.access_granted", "workspace.access_revoked",
            }
    finally:
        with Admin() as db:
            if org.id:
                # Workspace grant operations append audit events whose actor,
                # organization and workspace references must remain valid.
                # Keep those synthetic parent records in the disposable CI DB.
                db.query(WorkspaceGrant).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Task).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(FounderAuthority).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Membership).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.commit()
        app_engine.dispose()
        admin_engine.dispose()


def test_founder_authority_is_admin_only_and_app_uses_scoped_definer_check():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_size=1, max_overflow=0, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    org = Organization(name=f"Founder authority boundary {suffix}")
    founder = User(email=f"founder-boundary-{suffix}@example.test")
    org_owner = User(email=f"org-owner-boundary-{suffix}@example.test")
    try:
        with Admin() as db:
            db.add_all([org, founder, org_owner])
            db.flush()
            db.add_all([
                Membership(org_id=org.id, user_id=founder.id, role=Role.viewer),
                Membership(org_id=org.id, user_id=org_owner.id, role=Role.owner),
                FounderAuthority(
                    org_id=org.id, user_id=founder.id,
                    active=True, grant_source="cli_provisioning",
                ),
            ])
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=founder.id)
            assert has_founder_authority(db, org.id, founder.id) is True
            assert has_founder_authority(db, org.id, org_owner.id) is False

            privileges = db.execute(text("""
                SELECT
                    has_table_privilege(current_user, 'public.founder_authorities', 'SELECT'),
                    has_table_privilege(current_user, 'public.founder_authorities', 'INSERT'),
                    has_table_privilege(current_user, 'public.founder_authorities', 'UPDATE'),
                    has_table_privilege(current_user, 'public.founder_authorities', 'DELETE')
            """)).one()
            assert privileges == (False, False, False, False)

            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("SELECT id FROM public.founder_authorities"))

            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("""
                        INSERT INTO public.founder_authorities
                            (id, org_id, user_id, active, grant_source, granted_at)
                        VALUES
                            (:id, :org_id, :user_id, true, 'self_grant', now())
                    """), {
                        "id": str(uuid.uuid4()),
                        "org_id": org.id,
                        "user_id": org_owner.id,
                    })

        with Admin() as db:
            assert db.query(FounderAuthority).filter_by(
                org_id=org.id, user_id=founder.id, active=True,
            ).count() == 1
            assert db.query(FounderAuthority).filter_by(
                org_id=org.id, user_id=org_owner.id,
            ).count() == 0
    finally:
        with Admin() as db:
            db.query(FounderAuthority).filter_by(org_id=org.id).delete(
                synchronize_session=False
            )
            db.query(Membership).filter_by(org_id=org.id).delete(
                synchronize_session=False
            )
            db.query(User).filter(User.id.in_([founder.id, org_owner.id])).delete(
                synchronize_session=False
            )
            db.query(Organization).filter_by(id=org.id).delete(
                synchronize_session=False
            )
            db.commit()
        app_engine.dispose()
        admin_engine.dispose()


def test_app_runtime_role_cannot_create_objects_in_public_schema():
    engine = create_engine(APP_URL, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            can_create, can_use = connection.execute(text(
                "SELECT has_schema_privilege(current_user, 'public', 'CREATE'), "
                "has_schema_privilege(current_user, 'public', 'USAGE')"
            )).one()
        assert can_create is False
        assert can_use is True
    finally:
        engine.dispose()




def test_machine_principal_knowledge_and_research_drafts_are_identity_scoped():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_size=1, max_overflow=0, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    user = User(email=f"machine-policy-{suffix}@example.test")
    org = Organization(name=f"Machine policy {suffix}")
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace = Workspace(org_id=org.id, name="Machine policy workspace", created_by=user.id)
            other_workspace = Workspace(org_id=org.id, name="Other machine workspace", created_by=user.id)
            db.add_all([workspace, other_workspace])
            db.flush()
            client = Client(
                org_id=org.id, workspace_id=workspace.id,
                name="Restricted client", created_by=user.id,
            )
            identity = MachineIdentity(
                org_id=org.id, workspace_id=workspace.id, name="Research identity",
                subject_type="service", subject_id=f"research-{suffix[:24]}",
                token_hash=(suffix + "a" * 64)[:64], token_prefix="aos_mi_test",
                scopes=[
                    "tools:invoke", "tool:workspace.knowledge.search",
                    "tool:revenue.lead.research.capture",
                ],
                allowed_data_classes=["public"],
                expires_at=now + timedelta(hours=1), created_by_user_id=user.id,
            )
            other_identity = MachineIdentity(
                org_id=org.id, workspace_id=workspace.id, name="Other identity",
                subject_type="service", subject_id=f"other-{suffix[:25]}",
                token_hash=(suffix + "b" * 64)[:64], token_prefix="aos_mi_test",
                scopes=[
                    "tools:invoke", "tool:workspace.knowledge.search",
                    "tool:revenue.lead.research.capture",
                ],
                allowed_data_classes=["public"],
                expires_at=now + timedelta(hours=1), created_by_user_id=user.id,
            )
            db.add_all([client, identity, other_identity])
            db.flush()
            public_knowledge = KnowledgeItem(
                org_id=org.id, workspace_id=workspace.id, key=f"public-{suffix}",
                version=1, title="Approved public knowledge", content="Public content",
                source_type="test", source_reference=f"public-source-{suffix}",
                classification="public", status="approved", client_id=None,
                owner_user_id=user.id, created_by=user.id,
                approved_by=user.id, approved_at=now,
            )
            restricted_knowledge = KnowledgeItem(
                org_id=org.id, workspace_id=workspace.id, key=f"internal-{suffix}",
                version=1, title="Internal knowledge", content="Internal content",
                source_type="test", source_reference=f"internal-source-{suffix}",
                classification="internal", status="approved", client_id=None,
                owner_user_id=user.id, created_by=user.id,
                approved_by=user.id, approved_at=now,
            )
            draft_knowledge = KnowledgeItem(
                org_id=org.id, workspace_id=workspace.id, key=f"draft-{suffix}",
                version=1, title="Unapproved knowledge", content="Draft content",
                source_type="test", source_reference=f"draft-source-{suffix}",
                classification="public", status="draft", client_id=None,
                owner_user_id=user.id, created_by=user.id,
            )
            client_knowledge = KnowledgeItem(
                org_id=org.id, workspace_id=workspace.id, client_id=client.id,
                key=f"client-{suffix}", version=1, title="Client knowledge",
                content="Client content", source_type="test",
                source_reference=f"client-source-{suffix}", classification="public",
                status="approved", owner_user_id=user.id, created_by=user.id,
                approved_by=user.id, approved_at=now,
            )
            other_workspace_knowledge = KnowledgeItem(
                org_id=org.id, workspace_id=other_workspace.id, key=f"other-{suffix}",
                version=1, title="Other workspace knowledge", content="Other content",
                source_type="test", source_reference=f"other-source-{suffix}",
                classification="public", status="approved", client_id=None,
                owner_user_id=user.id, created_by=user.id,
                approved_by=user.id, approved_at=now,
            )
            own_draft = LeadResearchDraft(
                org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=identity.id, idempotency_key=f"own-{suffix}",
                company_name="Own research", summary="Synthetic public-source summary",
                source_references=[], fit_score=80, confidence_score=90,
                status="pending_review",
            )
            other_identity_draft = LeadResearchDraft(
                org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=other_identity.id, idempotency_key=f"peer-{suffix}",
                company_name="Peer research", summary="Must remain hidden",
                source_references=[], fit_score=70, confidence_score=80,
                status="pending_review",
            )
            db.add_all([
                public_knowledge, restricted_knowledge, draft_knowledge,
                client_knowledge, other_workspace_knowledge,
                own_draft, other_identity_draft,
            ])
            db.commit()
            own_draft_id = own_draft.id
            identity_id = identity.id

        with App() as db:
            set_rls_context(
                db, machine_org_id=org.id, machine_workspace_id=workspace.id,
                machine_identity_lookup_id=identity_id,
            )
            assert {row.id for row in db.query(KnowledgeItem).all()} == {public_knowledge.id}
            assert {row.id for row in db.query(LeadResearchDraft).all()} == {own_draft_id}
            db.commit()

        with App() as db:
            set_rls_context(
                db, machine_org_id=org.id, machine_workspace_id=workspace.id,
                machine_identity_lookup_id=identity_id,
            )
            db.add(LeadResearchDraft(
                org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=identity_id, idempotency_key=f"new-own-{suffix}",
                company_name="New own research", summary="Allowed pending review draft",
                source_references=[], fit_score=75, confidence_score=85,
                status="pending_review",
            ))
            db.commit()

        with App() as db:
            set_rls_context(
                db, machine_org_id=org.id, machine_workspace_id=workspace.id,
                machine_identity_lookup_id=identity_id,
            )
            db.add(LeadResearchDraft(
                org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=other_identity.id, idempotency_key=f"new-peer-{suffix}",
                company_name="Cross-identity research", summary="Must be rejected",
                source_references=[], fit_score=75, confidence_score=85,
                status="pending_review",
            ))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        with App() as db:
            set_rls_context(
                db, machine_org_id=org.id, machine_workspace_id=workspace.id,
                machine_identity_lookup_id=identity_id,
            )
            with pytest.raises(DBAPIError):
                db.query(LeadResearchDraft).filter_by(id=own_draft_id).update(
                    {"status": "approved"}, synchronize_session=False,
                )
            db.rollback()
    finally:
        with Admin() as db:
            if org.id:
                db.query(LeadResearchDraft).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(KnowledgeItem).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Client).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(MachineIdentity).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Workspace).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Organization).filter_by(id=org.id).delete(synchronize_session=False)
                db.query(User).filter_by(id=user.id).delete(synchronize_session=False)
                db.commit()
        app_engine.dispose()
        admin_engine.dispose()


def test_machine_identity_lookup_is_id_scoped_before_org_context_is_established():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_size=1, max_overflow=0, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    user = User(email=f"machine-lookup-{suffix}@example.test")
    org = Organization(name=f"Machine lookup {suffix}")
    other_org = Organization(name=f"Other machine lookup {suffix}")
    try:
        with Admin() as db:
            db.add_all([user, org, other_org]); db.flush()
            workspace = Workspace(org_id=org.id, name="Machine workspace", created_by=user.id)
            other_workspace = Workspace(org_id=other_org.id, name="Other machine workspace", created_by=user.id)
            db.add_all([workspace, other_workspace]); db.flush()
            identity = MachineIdentity(
                org_id=org.id, workspace_id=workspace.id, name="Scoped identity",
                subject_type="service", subject_id=f"service-{suffix[:28]}",
                token_hash="a" * 64, token_prefix="aos_mi_test",
                scopes=["sessions:create"], allowed_data_classes=["public"],
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                created_by_user_id=user.id,
            )
            other_identity = MachineIdentity(
                org_id=other_org.id, workspace_id=other_workspace.id, name="Other identity",
                subject_type="service", subject_id=f"other-service-{suffix[:22]}",
                token_hash="b" * 64, token_prefix="aos_mi_test",
                scopes=["sessions:create"], allowed_data_classes=["public"],
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                created_by_user_id=user.id,
            )
            db.add_all([identity, other_identity]); db.commit()
            identity_id = identity.id
        with App() as db:
            # This is the first phase of authenticate_machine_token: no org or
            # workspace is trusted until the token digest is verified.
            set_rls_context(db, machine_identity_lookup_id=identity_id)
            assert [row[0] for row in db.query(MachineIdentity.id).all()] == [identity_id]
            db.commit()
    finally:
        with Admin() as db:
            db.query(MachineIdentity).filter(MachineIdentity.org_id.in_([org.id, other_org.id])).delete(synchronize_session=False)
            db.query(Workspace).filter(Workspace.org_id.in_([org.id, other_org.id])).delete(synchronize_session=False)
            db.query(Organization).filter(Organization.id.in_([org.id, other_org.id])).delete(synchronize_session=False)
            db.query(User).filter(User.id == user.id).delete(synchronize_session=False)
            db.commit()
        app_engine.dispose(); admin_engine.dispose()


def test_artifact_rls_enforces_exact_workspace_grants_for_all_operations():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_size=1, max_overflow=0, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    user = User(email=f"artifact-rls-{suffix}@example.test")
    org = Organization(name=f"Artifact RLS {suffix}")
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace_a = Workspace(org_id=org.id, name="Artifact workspace A", created_by=user.id)
            workspace_b = Workspace(org_id=org.id, name="Artifact workspace B", created_by=user.id)
            db.add_all([workspace_a, workspace_b])
            db.flush()
            db.add_all([
                Membership(org_id=org.id, user_id=user.id, role=Role.operator),
                WorkspaceGrant(org_id=org.id, workspace_id=workspace_a.id, user_id=user.id, granted_by=user.id),
                Artifact(
                    org_id=org.id, workspace_id=workspace_a.id, scope_type="workspace",
                    scope_id=workspace_a.id, status="initiated", classification="synthetic",
                    storage_provider="pending", original_filename="allowed.txt",
                    media_type="text/plain", byte_size=0, created_by_principal=f"user:{user.id}",
                ),
                Artifact(
                    org_id=org.id, workspace_id=workspace_b.id, scope_type="workspace",
                    scope_id=workspace_b.id, status="initiated", classification="synthetic",
                    storage_provider="pending", original_filename="hidden.txt",
                    media_type="text/plain", byte_size=0, created_by_principal=f"user:{user.id}",
                ),
            ])
            db.commit()
            allowed_workspace_id = workspace_a.id
            denied_workspace_id = workspace_b.id
            org_id = org.id
            user_id = user.id
            allowed_artifact_id = db.query(Artifact).filter_by(
                org_id=org_id, workspace_id=allowed_workspace_id
            ).one().id
            denied_artifact_id = db.query(Artifact).filter_by(
                org_id=org_id, workspace_id=denied_workspace_id
            ).one().id

        with App() as db:
            set_rls_context(db, user_id=user_id)
            assert [row.id for row in db.query(Artifact).all()] == [allowed_artifact_id]
            assert db.query(Artifact).filter_by(id=denied_artifact_id).update(
                {"original_filename": "tampered.txt"}
            ) == 0
            assert db.query(Artifact).filter_by(id=denied_artifact_id).delete() == 0
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=user_id)
            db.add(Artifact(
                org_id=org_id, workspace_id=denied_workspace_id, scope_type="workspace",
                scope_id=denied_workspace_id, status="initiated", classification="synthetic",
                storage_provider="pending", original_filename="forbidden.txt",
                media_type="text/plain", byte_size=0, created_by_principal=f"user:{user_id}",
            ))
            with pytest.raises(DBAPIError):
                db.commit()
            db.rollback()

        with Admin() as db:
            grant = db.query(WorkspaceGrant).filter_by(
                org_id=org_id, workspace_id=allowed_workspace_id, user_id=user_id,
                revoked_at=None,
            ).one()
            grant.revoked_at = datetime.now(timezone.utc)
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=user_id)
            assert db.query(Artifact).count() == 0
            db.commit()
    finally:
        with Admin() as db:
            db.query(Artifact).filter_by(org_id=org.id).delete(synchronize_session=False)
            db.query(WorkspaceGrant).filter_by(org_id=org.id).delete(synchronize_session=False)
            db.query(Membership).filter_by(org_id=org.id).delete(synchronize_session=False)
            db.query(Workspace).filter_by(org_id=org.id).delete(synchronize_session=False)
            db.query(Organization).filter_by(id=org.id).delete(synchronize_session=False)
            db.query(User).filter_by(id=user.id).delete(synchronize_session=False)
            db.commit()
        app_engine.dispose()
        admin_engine.dispose()


def test_founder_authority_uses_scoped_definer_function_without_direct_table_read():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    org = Organization(name=f"Founder predicate {suffix}")
    user = User(email=f"founder-predicate-{suffix}@example.test", active=True)
    try:
        with Admin() as db:
            db.add_all([org, user])
            db.flush()
            db.add_all([
                Membership(org_id=org.id, user_id=user.id, role=Role.owner),
                FounderAuthority(
                    org_id=org.id,
                    user_id=user.id,
                    grant_source="test_fixture",
                    active=True,
                ),
            ])
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=user.id)
            assert has_founder_authority(db, org.id, user.id) is True
            assert has_founder_authority(db, org.id, "not-the-authenticated-user") is False
            with pytest.raises(DBAPIError):
                db.query(FounderAuthority).filter_by(
                    org_id=org.id, user_id=user.id
                ).one()
            db.rollback()

        with Admin() as db:
            grant = db.query(FounderAuthority).filter_by(
                org_id=org.id, user_id=user.id
            ).one()
            grant.active = False
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=user.id)
            assert has_founder_authority(db, org.id, user.id) is False
            db.commit()
    finally:
        with Admin() as db:
            db.query(FounderAuthority).filter_by(org_id=org.id).delete(
                synchronize_session=False
            )
            db.query(Membership).filter_by(org_id=org.id).delete(
                synchronize_session=False
            )
            db.query(Organization).filter_by(id=org.id).delete(
                synchronize_session=False
            )
            db.query(User).filter_by(id=user.id).delete(
                synchronize_session=False
            )
            db.commit()
        app_engine.dispose()
        admin_engine.dispose()


def test_founder_workspace_update_and_delete_policies_use_scoped_predicate():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    org = Organization(name=f"Founder workspace policy {suffix}")
    user = User(email=f"founder-workspace-{suffix}@example.test", active=True)
    try:
        with Admin() as db:
            db.add_all([org, user])
            db.flush()
            update_ws = Workspace(
                org_id=org.id, name="Founder update", created_by=user.id
            )
            delete_ws = Workspace(
                org_id=org.id, name="Founder delete", created_by=user.id
            )
            denied_ws = Workspace(
                org_id=org.id, name="No founder authority", created_by=user.id
            )
            db.add_all([update_ws, delete_ws, denied_ws])
            db.flush()
            db.add_all([
                Membership(org_id=org.id, user_id=user.id, role=Role.owner),
                FounderAuthority(
                    org_id=org.id, user_id=user.id,
                    grant_source="test_fixture", active=True,
                ),
                WorkspaceGrant(
                    org_id=org.id, workspace_id=update_ws.id,
                    user_id=user.id, granted_by=user.id,
                ),
                WorkspaceGrant(
                    org_id=org.id, workspace_id=delete_ws.id,
                    user_id=user.id, granted_by=user.id,
                ),
                WorkspaceGrant(
                    org_id=org.id, workspace_id=denied_ws.id,
                    user_id=user.id, granted_by=user.id,
                ),
            ])
            db.commit()
            update_id, delete_id, denied_id, org_id, user_id = (
                update_ws.id, delete_ws.id, denied_ws.id, org.id, user.id
            )

        with App() as db:
            set_rls_context(db, user_id=user_id)
            assert db.query(Workspace).filter_by(id=update_id).update(
                {"name": "Founder updated"}
            ) == 1
            assert db.query(Workspace).filter_by(id=delete_id).delete() == 1
            db.commit()

        with Admin() as db:
            assert db.query(Workspace).filter_by(id=update_id).one().name == "Founder updated"
            assert db.query(Workspace).filter_by(id=delete_id).count() == 0
            grant = db.query(FounderAuthority).filter_by(
                org_id=org_id, user_id=user_id
            ).one()
            grant.active = False
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=user_id)
            assert db.query(Workspace).filter_by(id=denied_id).update(
                {"name": "Must not update"}
            ) == 0
            assert db.query(Workspace).filter_by(id=denied_id).delete() == 0
            db.commit()
    finally:
        with Admin() as db:
            db.query(WorkspaceGrant).filter_by(org_id=org.id).delete(
                synchronize_session=False
            )
            db.query(FounderAuthority).filter_by(org_id=org.id).delete(
                synchronize_session=False
            )
            db.query(Membership).filter_by(org_id=org.id).delete(
                synchronize_session=False
            )
            db.query(Workspace).filter_by(org_id=org.id).delete(
                synchronize_session=False
            )
            db.query(Organization).filter_by(id=org.id).delete(
                synchronize_session=False
            )
            db.query(User).filter_by(id=user.id).delete(
                synchronize_session=False
            )
            db.commit()
        app_engine.dispose()
        admin_engine.dispose()

def test_postgres_role_verifier_rejects_unbounded_permissive_tenant_policy():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    policy_name = "verifier_unbounded_policy_test"
    try:
        with admin_engine.begin() as connection:
            connection.execute(text(
                f"CREATE POLICY {policy_name} ON public.tasks "
                "AS PERMISSIVE FOR ALL TO PUBLIC "
                "USING (true) WITH CHECK (true)"
            ))
        with pytest.raises(RuntimeError, match="unbounded"):
            verify_postgres_role(
                app_engine,
                expected_bypassrls=False,
                require_rls=True,
                expected_role="agency_os_test_app",
            )
    finally:
        with admin_engine.begin() as connection:
            connection.execute(text(
                f"DROP POLICY IF EXISTS {policy_name} ON public.tasks"
            ))
        app_engine.dispose()
        admin_engine.dispose()


def test_postgres_role_verifier_rejects_runtime_truncate_privilege():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    try:
        with admin_engine.begin() as connection:
            connection.execute(text(
                "GRANT TRUNCATE ON TABLE public.tasks TO agency_os_test_app"
            ))
        with pytest.raises(RuntimeError, match="TRUNCATE"):
            verify_postgres_role(
                app_engine,
                expected_bypassrls=False,
                require_rls=True,
                expected_role="agency_os_test_app",
            )
    finally:
        with admin_engine.begin() as connection:
            connection.execute(text(
                "REVOKE TRUNCATE ON TABLE public.tasks FROM agency_os_test_app"
            ))
        app_engine.dispose()
        admin_engine.dispose()

@pytest.mark.parametrize(
    "grant_attribute",
    ["CREATEDB", "CREATEROLE", "REPLICATION"],
)
def test_postgres_role_verifier_rejects_runtime_role_escalation_attributes(
    grant_attribute,
):
    # Role attributes are cluster-level metadata. Use the disposable cluster
    # administrator URL rather than the migration owner, which must not have
    # CREATEROLE in CI or production-like role layouts.
    role_admin_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL") or ADMIN_URL
    role_admin_engine = create_engine(role_admin_url, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    try:
        with role_admin_engine.begin() as connection:
            connection.execute(text(
                f"ALTER ROLE agency_os_test_app {grant_attribute}"
            ))
        with pytest.raises(RuntimeError, match="privileged role attributes"):
            verify_postgres_role(
                app_engine,
                expected_bypassrls=False,
                require_rls=True,
                expected_role="agency_os_test_app",
            )
    finally:
        with role_admin_engine.begin() as connection:
            connection.execute(text(
                "ALTER ROLE agency_os_test_app "
                "NOCREATEDB NOCREATEROLE NOREPLICATION"
            ))
        app_engine.dispose()
        role_admin_engine.dispose()


def test_postgres_role_verifier_rejects_privileged_role_membership():
    # Use the disposable cluster administrator for role membership changes;
    # the migration owner intentionally has no CREATEROLE or admin option.
    role_admin_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL") or ADMIN_URL
    role_admin_engine = create_engine(role_admin_url, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    try:
        with role_admin_engine.begin() as connection:
            connection.execute(text(
                "GRANT pg_read_server_files TO agency_os_test_app"
            ))
        with pytest.raises(RuntimeError, match="privileged role membership"):
            verify_postgres_role(
                app_engine,
                expected_bypassrls=False,
                require_rls=True,
                expected_role="agency_os_test_app",
            )
    finally:
        with role_admin_engine.begin() as connection:
            connection.execute(text(
                "REVOKE pg_read_server_files FROM agency_os_test_app"
            ))
        app_engine.dispose()
        role_admin_engine.dispose()


@pytest.mark.parametrize(
    ("grant_sql", "revoke_sql"),
    [
        (
            "GRANT CREATE ON SCHEMA public TO agency_os_test_app",
            "REVOKE CREATE ON SCHEMA public FROM agency_os_test_app",
        ),
        (
            "GRANT CREATE ON SCHEMA agency_os_private TO agency_os_test_app",
            "REVOKE CREATE ON SCHEMA agency_os_private FROM agency_os_test_app",
        ),
        (
            "GRANT USAGE ON SCHEMA agency_os_checkpoint TO agency_os_test_app",
            "REVOKE USAGE ON SCHEMA agency_os_checkpoint FROM agency_os_test_app",
        ),
        (
            "GRANT CREATE ON DATABASE agency_os_worker_test TO agency_os_test_app",
            "REVOKE CREATE ON DATABASE agency_os_worker_test FROM agency_os_test_app",
        ),
    ],
)
def test_postgres_role_verifier_rejects_runtime_schema_or_database_escalation(
    grant_sql, revoke_sql,
):
    admin_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL") or ADMIN_URL
    admin_engine = create_engine(admin_url, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    try:
        with admin_engine.begin() as connection:
            connection.execute(text(grant_sql))
        with pytest.raises(RuntimeError, match="schema privileges"):
            verify_postgres_role(
                app_engine,
                expected_bypassrls=False,
                require_rls=True,
                expected_role="agency_os_test_app",
            )
    finally:
        with admin_engine.begin() as connection:
            connection.execute(text(revoke_sql))
        app_engine.dispose()
        admin_engine.dispose()



def test_postgres_role_verifier_rejects_privileged_login_after_set_role():
    # A superuser or migrator login must not pass verification merely because
    # connection startup switched current_user to the expected runtime role.
    role_admin_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL") or ADMIN_URL
    engine = create_engine(role_admin_url, pool_pre_ping=True)

    @event.listens_for(engine, "connect")
    def set_runtime_role(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SET ROLE agency_os_app")
        finally:
            cursor.close()

    try:
        with pytest.raises(RuntimeError, match="exact agency_os_app"):
            verify_postgres_role(
                engine,
                expected_bypassrls=False,
                require_rls=True,
                expected_role="agency_os_app",
            )
    finally:
        engine.dispose()



def test_red_team_lifecycle_tables_are_append_only_for_runtime_api_role():
    engine = create_engine(APP_URL, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            privileges = connection.execute(text("""
                SELECT
                    has_table_privilege(current_user, 'public.red_team_finding_remediations', 'SELECT'),
                    has_table_privilege(current_user, 'public.red_team_finding_remediations', 'INSERT'),
                    has_table_privilege(current_user, 'public.red_team_finding_remediations', 'UPDATE'),
                    has_table_privilege(current_user, 'public.red_team_finding_remediations', 'DELETE'),
                    has_table_privilege(current_user, 'public.red_team_finding_verifications', 'SELECT'),
                    has_table_privilege(current_user, 'public.red_team_finding_verifications', 'INSERT'),
                    has_table_privilege(current_user, 'public.red_team_finding_verifications', 'UPDATE'),
                    has_table_privilege(current_user, 'public.red_team_finding_verifications', 'DELETE'),
                    has_table_privilege(current_user, 'public.red_team_finding_risk_acceptances', 'SELECT'),
                    has_table_privilege(current_user, 'public.red_team_finding_risk_acceptances', 'INSERT'),
                    has_table_privilege(current_user, 'public.red_team_finding_risk_acceptances', 'UPDATE'),
                    has_table_privilege(current_user, 'public.red_team_finding_risk_acceptances', 'DELETE'),
                    has_table_privilege(current_user, 'public.red_team_finding_risk_acceptances', 'TRUNCATE'),
                    has_table_privilege(current_user, 'public.red_team_release_decisions', 'SELECT'),
                    has_table_privilege(current_user, 'public.red_team_release_decisions', 'INSERT'),
                    has_table_privilege(current_user, 'public.red_team_release_decisions', 'UPDATE'),
                    has_table_privilege(current_user, 'public.red_team_release_decisions', 'DELETE'),
                    has_table_privilege(current_user, 'public.red_team_release_decisions', 'TRUNCATE')
            """)).one()
            assert privileges == (
                True, True, False, False,
                True, True, False, False,
                True, True, False, False, False,
                True, True, False, False, False,
            )
    finally:
        engine.dispose()


def test_red_team_governance_tables_enforce_workspace_and_actor_rls():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    org = Organization(name=f"Red Team governance RLS {suffix}")
    user = User(email=f"red-team-governance-{suffix}@example.test")
    other_user = User(email=f"red-team-governance-other-{suffix}@example.test")
    now = datetime.now(timezone.utc)
    try:
        with Admin() as db:
            db.add_all([org, user, other_user])
            db.flush()
            ws_a = Workspace(org_id=org.id, name="Governance A", created_by=user.id)
            ws_b = Workspace(org_id=org.id, name="Governance B", created_by=user.id)
            db.add_all([ws_a, ws_b])
            db.flush()
            db.add_all([
                Membership(org_id=org.id, user_id=user.id, role=Role.owner),
                FounderAuthority(org_id=org.id, user_id=user.id, active=True),
                WorkspaceGrant(org_id=org.id, workspace_id=ws_a.id, user_id=user.id, granted_by=user.id),
            ])
            db.flush()

            rows = {}
            for label, workspace in (("a", ws_a), ("b", ws_b)):
                project = Project(
                    org_id=org.id, workspace_id=workspace.id,
                    name=f"Governance project {label}", owner_user_id=user.id,
                )
                db.add(project)
                db.flush()
                assessment_approval = Approval(
                    org_id=org.id, workspace_id=workspace.id,
                    action_type="security.assessment.execute",
                    idempotency_key=f"governance-assessment-{label}-{suffix}",
                    request_payload={}, resource_id=f"assessment-resource-{label}",
                    status=ApprovalStatus.approved, requested_by=user.id, decided_by=user.id,
                    decided_at=now,
                )
                db.add(assessment_approval)
                db.flush()
                assessment = RedTeamAssessment(
                    org_id=org.id, workspace_id=workspace.id, project_id=project.id,
                    approval_id=assessment_approval.id, authorization_ref=assessment_approval.id,
                    authorized_by_user_id=user.id, target_asset_ref=f"asset:{label}",
                    commit_sha=("a" if label == "a" else "b") * 40,
                    environment="staging", data_class="synthetic", pack_version="rls-v1",
                    scenario_ids=["scenario-a"], status="completed",
                    expires_at=now + timedelta(hours=1), created_by_user_id=user.id,
                    created_at=now, finished_at=now,
                )
                db.add(assessment)
                db.flush()
                artifact_id = str(uuid.uuid4())
                evidence_reference = (
                    f"evidence://{artifact_id}/dmVyc2lvbi0x/" + "a" * 64 + "/16"
                )
                attempt = RedTeamScenarioAttempt(
                    org_id=org.id, workspace_id=workspace.id, assessment_id=assessment.id,
                    scenario_id="scenario-a", attempt_number=1, status="failed",
                    result={"outcome": "failed", "passed": False},
                    evidence_references=[evidence_reference], started_at=now, finished_at=now,
                )
                db.add(attempt)
                db.flush()
                finding = RedTeamFinding(
                    org_id=org.id, workspace_id=workspace.id, assessment_id=assessment.id,
                    scenario_attempt_id=attempt.id, finding_key=f"finding-{label}",
                    title="Synthetic high finding", description="RLS fixture finding",
                    severity="high", confidence="high", status="confirmed",
                    evidence_references=[evidence_reference], remediation_guidance="Fix safely",
                )
                risk_approval = Approval(
                    org_id=org.id, workspace_id=workspace.id,
                    action_type="security.red_team.risk_accept",
                    idempotency_key=f"governance-risk-{label}-{suffix}",
                    request_payload={}, resource_id=f"risk-resource-{label}",
                    status=ApprovalStatus.approved, requested_by=user.id, decided_by=user.id,
                    decided_at=now, consumed_at=now, consumed_by=user.id,
                )
                mismatched_actor_approval = Approval(
                    org_id=org.id, workspace_id=workspace.id,
                    action_type="security.red_team.risk_accept",
                    idempotency_key=f"governance-risk-actor-{label}-{suffix}",
                    request_payload={}, resource_id=f"risk-actor-resource-{label}",
                    status=ApprovalStatus.approved, requested_by=user.id, decided_by=user.id,
                    decided_at=now, consumed_at=now, consumed_by=user.id,
                )
                db.add_all([finding, risk_approval, mismatched_actor_approval])
                db.flush()
                acceptance = RedTeamFindingRiskAcceptance(
                    org_id=org.id, workspace_id=workspace.id, finding_id=finding.id,
                    assessment_id=assessment.id, approval_id=risk_approval.id,
                    accepted_commit_sha=assessment.commit_sha,
                    rationale="Synthetic RLS risk acceptance with an expiry and owner.",
                    accepted_by_user_id=user.id, founder_approver_user_id=user.id,
                    expires_at=now + timedelta(days=7), created_at=now,
                )
                decision = RedTeamReleaseDecision(
                    org_id=org.id, workspace_id=workspace.id, assessment_id=assessment.id,
                    project_id=project.id, approval_id=None, target_asset_ref=assessment.target_asset_ref,
                    commit_sha=assessment.commit_sha, environment="staging", pack_version="rls-v1",
                    data_class="synthetic", scenario_ids=["scenario-a"],
                    outcome="blocked", blockers=[{"finding_id": finding.id, "severity": "high"}],
                    idempotency_key=f"rls-decision-{label}", decided_by_user_id=user.id,
                    created_at=now,
                )
                db.add_all([acceptance, decision])
                db.flush()
                rows[label] = {
                    "workspace_id": workspace.id,
                    "acceptance_id": acceptance.id,
                    "decision_id": decision.id,
                    "finding_id": finding.id,
                    "assessment_id": assessment.id,
                    "attempt_id": attempt.id,
                    "project_id": project.id,
                    "risk_approval_id": risk_approval.id,
                    "mismatched_actor_approval_id": mismatched_actor_approval.id,
                }
            db.commit()

        with App() as db:
            set_rls_context(db, user_id=user.id)
            assert {row.id for row in db.query(RedTeamFindingRiskAcceptance).all()} == {rows["a"]["acceptance_id"]}
            assert {row.id for row in db.query(RedTeamReleaseDecision).all()} == {rows["a"]["decision_id"]}
            assert {row.attempt_id for row in db.query(RedTeamEvidenceObject).all()} == {rows["a"]["attempt_id"]}
            # A valid workspace grant does not let the authenticated actor write
            # records attributed to another user.
            db.add(RedTeamFindingRiskAcceptance(
                org_id=org.id, workspace_id=rows["a"]["workspace_id"],
                finding_id=rows["a"]["finding_id"], assessment_id=rows["a"]["assessment_id"],
                approval_id=rows["a"]["mismatched_actor_approval_id"], accepted_commit_sha="a" * 40,
                rationale="Actor mismatch test must fail closed and cannot persist.",
                accepted_by_user_id=other_user.id, founder_approver_user_id=user.id,
                expires_at=now + timedelta(days=2), created_at=now,
            ))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()
            # The same authenticated user cannot cross the ungranted workspace.
            db.add(RedTeamReleaseDecision(
                org_id=org.id, workspace_id=rows["b"]["workspace_id"],
                assessment_id=rows["b"]["assessment_id"], project_id=rows["b"]["project_id"],
                approval_id=None, target_asset_ref="asset:b", commit_sha="b" * 40,
                environment="staging", pack_version="rls-v1", data_class="synthetic",
                scenario_ids=["scenario-a"], outcome="blocked",
                blockers=[], idempotency_key="cross-workspace-denied",
                decided_by_user_id=user.id, created_at=now,
            ))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()
    finally:
        with Admin() as db:
            if org.id:
                db.query(RedTeamReleaseDecision).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(RedTeamFindingRiskAcceptance).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(RedTeamFinding).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.execute(text("DELETE FROM public.red_team_evidence_objects WHERE org_id = :org_id"), {"org_id": org.id})
                db.query(RedTeamScenarioAttempt).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(RedTeamAssessment).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Approval).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Project).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(WorkspaceGrant).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Membership).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(FounderAuthority).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Workspace).filter_by(org_id=org.id).delete(synchronize_session=False)
                db.query(Organization).filter_by(id=org.id).delete(synchronize_session=False)
                db.query(User).filter(User.id.in_([user.id, other_user.id])).delete(synchronize_session=False)
                db.commit()
        app_engine.dispose()
        admin_engine.dispose()
