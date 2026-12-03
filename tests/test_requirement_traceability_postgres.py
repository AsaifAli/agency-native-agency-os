"""Live PostgreSQL acceptance tests for Phase 3 requirement isolation and history."""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.auth import Principal, get_principal
from app.db import get_db, set_rls_context, verify_postgres_role
from app.domain_models import Project, ProjectRequirement, ProjectRequirementRevision
from app.models import Membership, Organization, Role, User, Workspace, WorkspaceGrant
from app.requirement_routes import router

ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
APP_URL = os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and APP_URL),
    reason="Set PostgreSQL admin and app URLs for live requirement RLS tests",
)


def _seed_requirement(admin, suffix):
    org = Organization(name=f"Requirement RLS {suffix}")
    user = User(email=f"requirement-rls-{suffix}@example.test")
    admin.add_all([org, user])
    admin.flush()
    granted = Workspace(org_id=org.id, name="Granted", created_by=user.id)
    hidden = Workspace(org_id=org.id, name="Not granted", created_by=user.id)
    admin.add_all([granted, hidden])
    admin.flush()
    admin.add_all([
        Membership(org_id=org.id, user_id=user.id, role=Role.owner),
        WorkspaceGrant(org_id=org.id, workspace_id=granted.id, user_id=user.id, granted_by=user.id),
    ])
    project = Project(
        org_id=org.id, workspace_id=granted.id, name="Granted project",
        owner_user_id=user.id,
    )
    hidden_project = Project(
        org_id=org.id, workspace_id=hidden.id, name="Hidden project",
        owner_user_id=user.id,
    )
    admin.add_all([project, hidden_project])
    admin.flush()
    requirement = ProjectRequirement(
        org_id=org.id, workspace_id=granted.id, project_id=project.id,
        requirement_key="REQ-001", current_revision=1, status="draft",
        created_by_user_id=user.id,
    )
    hidden_requirement = ProjectRequirement(
        org_id=org.id, workspace_id=hidden.id, project_id=hidden_project.id,
        requirement_key="REQ-HIDDEN", current_revision=1, status="draft",
        created_by_user_id=user.id,
    )
    admin.add_all([requirement, hidden_requirement])
    admin.flush()
    revision = ProjectRequirementRevision(
        org_id=org.id, workspace_id=granted.id, project_id=project.id,
        requirement_id=requirement.id, revision_number=1,
        title="Initial requirement", description="Synthetic acceptance record",
        priority="normal", category="functional",
        acceptance_criteria=["Must remain workspace isolated."],
        change_reason="Initial synthetic record", created_by_user_id=user.id,
    )
    admin.add(revision)
    admin.commit()
    return user, granted, hidden, project, requirement, hidden_requirement, revision


def test_requirement_tables_enforce_workspace_rls_and_revision_append_only():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    try:
        verify_postgres_role(
            app_engine, expected_bypassrls=False, require_rls=True,
            expected_role="agency_os_test_app",
        )
        with Admin() as admin:
            user, granted, hidden, project, requirement, hidden_requirement, revision = _seed_requirement(admin, suffix)
            requirement_id = requirement.id
            hidden_requirement_id = hidden_requirement.id
            hidden_project_id = hidden_requirement.project_id
            revision_id = revision.id
            user_id = user.id
            org_id = requirement.org_id

        with App() as db:
            set_rls_context(db, user_id=user_id)
            assert db.query(ProjectRequirement).filter_by(id=requirement_id).count() == 1
            assert db.query(ProjectRequirementRevision).filter_by(requirement_id=requirement_id).count() == 1
            assert db.query(ProjectRequirement).filter_by(id=hidden_requirement_id).one_or_none() is None
            assert db.query(ProjectRequirementRevision).filter_by(workspace_id=hidden.id).count() == 0

            forbidden_insert = ProjectRequirement(
                org_id=org_id, workspace_id=hidden.id,
                project_id=hidden_project_id, requirement_key="REQ-ATTACK",
                current_revision=1, status="draft", created_by_user_id=user_id,
            )
            db.add(forbidden_insert)
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

            set_rls_context(db, user_id=user_id)
            row = db.query(ProjectRequirementRevision).filter_by(id=revision_id).one()
            row.title = "Attempted mutation"
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()

            set_rls_context(db, user_id=user_id)
            row = db.query(ProjectRequirementRevision).filter_by(id=revision_id).one()
            db.delete(row)
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()
    finally:
        # Keep unique synthetic revision rows in the disposable CI database;
        # deleting them would bypass the append-only evidence contract.
        app_engine.dispose()
        admin_engine.dispose()


def test_concurrent_requirement_revisions_allocate_distinct_monotonic_numbers():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, autoflush=False, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    try:
        verify_postgres_role(
            app_engine, expected_bypassrls=False, require_rls=True,
            expected_role="agency_os_test_app",
        )
        with Admin() as admin:
            user, workspace, _, _, requirement, _, _ = _seed_requirement(admin, suffix)
            user_id, org_id = user.id, requirement.org_id
            requirement_id, workspace_id = requirement.id, workspace.id

        app = FastAPI()
        app.include_router(router)

        def override_db():
            db = App()
            try:
                set_rls_context(db, user_id=user_id)
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_principal] = lambda: Principal(user=user)
        client = TestClient(app)
        barrier = Barrier(2)

        def revise(version):
            barrier.wait(timeout=10)
            return client.post(
                f"/v1/orgs/{org_id}/requirements/{requirement_id}/revisions",
                json={
                    "workspace_id": workspace_id,
                    "title": f"Concurrent revision {version}",
                    "description": "Synthetic concurrency acceptance",
                    "priority": "normal", "category": "functional",
                    "acceptance_criteria": [f"Revision {version} is recorded."],
                    "change_reason": f"Concurrent acceptance {version}",
                },
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(revise, (1, 2)))

        assert [response.status_code for response in responses] == [201, 201], [
            response.text for response in responses
        ]
        revision_numbers = sorted(response.json()["revision"]["revision_number"] for response in responses)
        assert revision_numbers == [2, 3]

        with App() as db:
            set_rls_context(db, user_id=user_id)
            current = db.query(ProjectRequirement).filter_by(id=requirement_id).one()
            assert current.current_revision == 3
            assert db.query(ProjectRequirementRevision).filter_by(
                requirement_id=requirement_id,
            ).count() == 3
    finally:
        app_engine.dispose()
        admin_engine.dispose()
