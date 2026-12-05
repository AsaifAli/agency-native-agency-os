from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import pytest

from app.db import set_rls_context, verify_postgres_role


def test_rls_context_is_persisted_on_session_and_is_transaction_local():
    engine = create_engine("sqlite://")
    db = sessionmaker(bind=engine)()
    try:
        set_rls_context(db, user_id="user-a")
        assert db.info["agency_os_rls_context"] == {
            "user_id": "user-a", "machine_org_id": "",
            "machine_workspace_id": "", "machine_identity_lookup_id": "",
        "browser_session_token_hash": "",
        }
    finally:
        db.close(); engine.dispose()


def test_rls_context_cannot_leak_between_sessions():
    engine = create_engine("sqlite://")
    factory = sessionmaker(bind=engine)
    first, second = factory(), factory()
    try:
        set_rls_context(first, user_id="user-a")
        set_rls_context(second, machine_org_id="org-b", machine_workspace_id="ws-b")
        assert first.info["agency_os_rls_context"]["user_id"] == "user-a"
        assert first.info["agency_os_rls_context"]["machine_org_id"] == ""
        assert second.info["agency_os_rls_context"]["user_id"] == ""
        assert second.info["agency_os_rls_context"]["machine_org_id"] == "org-b"
    finally:
        first.close(); second.close(); engine.dispose()


def test_postgres_role_verification_fails_closed_for_non_postgres_engine():
    engine = create_engine("sqlite://")
    try:
        with pytest.raises(RuntimeError, match="requires PostgreSQL"):
            verify_postgres_role(engine, expected_bypassrls=False, require_rls=True, expected_role="agency_os_app")
    finally:
        engine.dispose()


def test_required_rls_inventory_covers_every_tenant_table_and_execution_attempts():
    from app.db import REQUIRED_RLS_TABLES

    # Keep this aligned with the current explicit inventory. Outcome tables
    # were added in the RAAS capability migration.
    # Five requirement-traceability tables were added with their own FORCE-RLS policies.
    assert {\"artifacts\", \"learning_outcomes\", \"skill_evolution_proposals\", \"provider_child_executions\"} <= REQUIRED_RLS_TABLES
    assert {
        "red_team_assessments", "red_team_scenario_attempts", "red_team_findings",
        "red_team_finding_remediations", "red_team_finding_verifications",
        "red_team_finding_risk_acceptances", "red_team_release_decisions", "red_team_evidence_objects",
        "red_team_evidence_orphan_candidates", "red_team_evidence_inventory_scans", "red_team_report_artifacts", "red_team_evidence_orphan_reviews",
    } <= REQUIRED_RLS_TABLES
    assert {"project_outcomes", "outcome_measurements", "learning_candidates", "qa_issues", "support_cases", "support_case_messages"}.issubset(REQUIRED_RLS_TABLES)
    assert {
        "artifacts",
        "provider_usage_observations",
        "provider_child_executions",
        "organizations",
        "workspaces",
        "memberships",
        "founder_authorities",
        "browser_sessions",
        "machine_identities",
        "agent_sessions",
        "executions",
        "execution_attempts",
        "tool_invocations",
        "outbox_events",
        "operational_alerts",
        "orchestration_plan_delegations",
    }.issubset(REQUIRED_RLS_TABLES)


def test_required_rls_inventory_has_no_duplicate_table_names():
    from app.db import REQUIRED_RLS_TABLES

    assert len(REQUIRED_RLS_TABLES) == len(set(REQUIRED_RLS_TABLES))



def test_postgres_role_verification_requires_an_exact_expected_role():
    engine = create_engine("sqlite://")
    try:
        with pytest.raises(ValueError, match="expected_role"):
            verify_postgres_role(
                engine, expected_bypassrls=False, require_rls=True,
                expected_role=" ",
            )
    finally:
        engine.dispose()


def test_postgres_role_verification_rejects_public_schema_create_privilege():
    from types import SimpleNamespace

    class Result:
        def __init__(self, mapping=None, scalar=None):
            self.mapping = mapping
            self.scalar = scalar

        def mappings(self):
            return self

        def one_or_none(self):
            return self.mapping

        def one(self):
            return self.mapping

        def scalar_one_or_none(self):
            return self.scalar

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement, parameters=None):
            sql = str(statement)
            if "FROM pg_roles r WHERE r.rolname=current_user" in sql:
                return Result(mapping={
                    "login_role": "agency_os_app",
                    "role_name": "agency_os_app",
                    "rolsuper": False,
                    "rolbypassrls": False,
                    "rolcreatedb": False,
                    "rolcreaterole": False,
                    "rolreplication": False,
                    "owns_rls_tables": False,
                })
            if "WITH RECURSIVE role_memberships" in sql:
                return Result(scalar=None)
            if "has_schema_privilege" in sql:
                return Result(mapping={
                    "public_usage": True,
                    "public_create": True,
                    "private_usage": True,
                    "private_create": False,
                    "checkpoint_usage": False,
                    "checkpoint_create": False,
                    "database_create": False,
                })
            raise AssertionError(f"Unexpected SQL in fake role verification: {sql}")

    class Engine:
        dialect = SimpleNamespace(name="postgresql")

        def connect(self):
            return Connection()

    with pytest.raises(RuntimeError, match="schema privileges"):
        verify_postgres_role(
            Engine(),
            expected_bypassrls=False,
            require_rls=False,
            expected_role="agency_os_app",
        )


def test_postgres_role_verification_rejects_role_switch_from_privileged_login():
    from types import SimpleNamespace

    class Result:
        def mappings(self):
            return self

        def one_or_none(self):
            return {
                "login_role": "agency_os_migrator",
                "role_name": "agency_os_app",
                "rolsuper": False,
                "rolbypassrls": False,
                "rolcreatedb": False,
                "rolcreaterole": False,
                "rolreplication": False,
                "owns_rls_tables": False,
            }

        def scalar_one_or_none(self):
            return None

        def one(self):
            return {
                "public_usage": True,
                "public_create": False,
                "private_usage": True,
                "private_create": False,
                "checkpoint_usage": False,
                "checkpoint_create": False,
                "database_create": False,
            }

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement, parameters=None):
            return Result()

    class Engine:
        dialect = SimpleNamespace(name="postgresql")

        def connect(self):
            return Connection()

    with pytest.raises(RuntimeError, match="exact agency_os_app"):
        verify_postgres_role(
            Engine(),
            expected_bypassrls=False,
            require_rls=False,
            expected_role="agency_os_app",
        )
