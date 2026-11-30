"""Workspace authorization regression coverage for requirement traceability."""
import os
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.db import set_rls_context, verify_postgres_role
from app.models import Membership, Organization, Role, User, Workspace, WorkspaceGrant
from app.domain_models import Project, ProjectRequirement

ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
APP_URL = os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and APP_URL),
    reason="Set PostgreSQL admin and app URLs for live requirement RLS tests",
)


def test_requirement_traceability_uses_workspace_grants_not_org_membership():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    org = Organization(name=f"Requirement RLS {suffix}")
    user = User(email=f"requirement-rls-{suffix}@example.test")

    try:
        verify_postgres_role(
            app_engine, expected_bypassrls=False, require_rls=True,
            expected_role="agency_os_test_app",
        )
        with Admin() as db:
            db.add_all([org, user])
            db.flush()
            workspace_a = Workspace(
                org_id=org.id, name="Granted requirement workspace", created_by=user.id
            )
            workspace_b = Workspace(
                org_id=org.id, name="Un-granted requirement workspace", created_by=user.id
            )
            db.add_all([workspace_a, workspace_b])
            db.flush()
            db.add_all([
                Membership(org_id=org.id, user_id=user.id, role=Role.owner),
                WorkspaceGrant(
                    org_id=org.id, workspace_id=workspace_a.id,
                    user_id=user.id, granted_by=user.id,
                ),
            ])
            project_a = Project(
                org_id=org.id, workspace_id=workspace_a.id,
                name="Granted project", owner_user_id=user.id,
            )
            project_b = Project(
                org_id=org.id, workspace_id=workspace_b.id,
                name="Un-granted project", owner_user_id=user.id,
            )
            db.add_all([project_a, project_b])
            db.flush()
            requirement_a = ProjectRequirement(
                org_id=org.id, workspace_id=workspace_a.id, project_id=project_a.id,
                requirement_key="REQ-A", created_by_user_id=user.id,
            )
            requirement_b = ProjectRequirement(
                org_id=org.id, workspace_id=workspace_b.id, project_id=project_b.id,
                requirement_key="REQ-B", created_by_user_id=user.id,
            )
            db.add_all([requirement_a, requirement_b])
            db.commit()
            workspace_a_id = workspace_a.id
            workspace_b_id = workspace_b.id
            project_b_id = project_b.id

        with App() as db:
            set_rls_context(db, user_id=user.id)
            assert db.query(ProjectRequirement).count() == 1
            db.add(ProjectRequirement(
                org_id=org.id, workspace_id=workspace_b_id, project_id=project_b_id,
                requirement_key="UNAUTHORIZED-WRITE", created_by_user_id=user.id,
            ))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        # Machine principals may access their exact workspace without inheriting
        # a human workspace grant, but must not cross into a sibling workspace.
        with App() as db:
            set_rls_context(
                db, machine_org_id=org.id, machine_workspace_id=workspace_a_id,
            )
            assert db.query(ProjectRequirement).count() == 1
            db.add(ProjectRequirement(
                org_id=org.id, workspace_id=workspace_b_id, project_id=project_b_id,
                requirement_key="MACHINE-CROSS-WORKSPACE-WRITE",
                created_by_user_id=user.id,
            ))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

        # A newly committed grant must immediately authorize the second workspace.
        with Admin() as db:
            db.add(WorkspaceGrant(
                org_id=org.id, workspace_id=workspace_b_id,
                user_id=user.id, granted_by=user.id,
            ))
            db.commit()
        with App() as db:
            set_rls_context(db, user_id=user.id)
            assert db.query(ProjectRequirement).count() == 2

        # Revocation must take effect on the next transaction without stale access.
        with Admin() as db:
            grant = db.query(WorkspaceGrant).filter_by(
                org_id=org.id, workspace_id=workspace_b_id, user_id=user.id,
                revoked_at=None,
            ).one()
            grant.revoked_at = datetime.now(timezone.utc)
            db.commit()
        with App() as db:
            set_rls_context(db, user_id=user.id)
            assert db.query(ProjectRequirement).count() == 1

    finally:
        with Admin() as db:
            if org.id is not None:
                db.query(ProjectRequirement).filter_by(org_id=org.id).delete(
                    synchronize_session=False
                )
                db.query(Project).filter_by(org_id=org.id).delete(
                    synchronize_session=False
                )
                db.query(WorkspaceGrant).filter_by(org_id=org.id).delete(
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
            if user.id is not None:
                db.query(User).filter_by(id=user.id).delete(synchronize_session=False)
            db.commit()
        app_engine.dispose()
        admin_engine.dispose()


def test_forward_migration_replaces_org_policy_with_workspace_policy():
    from pathlib import Path

    migration = (
        Path(__file__).parents[1]
        / "migrations/versions/q5c3d7e9a1b4_requirement_traceability_workspace_rls.py"
    )
    source = migration.read_text()
    assert 'revision = "q5c3d7e9a1b4"' in source
    assert 'down_revision = "q4b2c3d4e5f6"' in source
    assert "user_has_workspace_access" in source
    assert "user_has_org_access" not in source
    assert "agency_os.machine_org_id" in source
    assert "agency_os.machine_workspace_id" in source
    assert "DROP POLICY IF EXISTS tenant_isolation" in source
    assert "FORCE ROW LEVEL SECURITY" not in source



def test_requirement_traceability_has_one_workspace_scoped_permissive_policy_per_table():
    """Prevent a second permissive policy from OR-bypassing workspace isolation."""
    from sqlalchemy import text

    engine = create_engine(APP_URL, pool_pre_ping=True)
    expected_tables = {
        "project_requirements",
        "project_requirement_revisions",
        "requirement_task_links",
        "requirement_qa_issue_links",
        "requirement_evaluation_links",
    }
    try:
        with engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT tablename, policyname, permissive, qual, with_check
                FROM pg_catalog.pg_policies
                WHERE schemaname = 'public'
                  AND tablename IN (
                    'project_requirements',
                    'project_requirement_revisions',
                    'requirement_task_links',
                    'requirement_qa_issue_links',
                    'requirement_evaluation_links'
                  )
                ORDER BY tablename, policyname
            """)).mappings().all()

        assert len(rows) == len(expected_tables), (
            "Each requirement-traceability table must have exactly one policy; "
            f"found {[(row['tablename'], row['policyname']) for row in rows]}"
        )
        assert {row["tablename"] for row in rows} == expected_tables
        for row in rows:
            assert row["policyname"] == "tenant_isolation"
            assert row["permissive"] == "PERMISSIVE"
            for expression in (row["qual"], row["with_check"]):
                assert "user_has_workspace_access" in expression
                assert "user_has_org_access" not in expression
                assert "agency_os.machine_org_id" in expression
                assert "agency_os.machine_workspace_id" in expression
    finally:
        engine.dispose()
