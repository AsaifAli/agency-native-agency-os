"""Structural tests for the Red Team persistence boundary."""
import app.red_team_models  # noqa: F401
from app.db import REQUIRED_RLS_TABLES
from app.models import Base


def test_red_team_tables_are_tenant_scoped_and_rls_inventory_protected():
    expected = {
        "red_team_assessments",
        "red_team_scenario_attempts",
        "red_team_findings",
        "red_team_finding_remediations",
        "red_team_finding_verifications",
    }
    assert expected <= set(Base.metadata.tables)
    assert expected <= REQUIRED_RLS_TABLES


def test_red_team_assessment_requires_scoped_approval_and_project():
    table = Base.metadata.tables["red_team_assessments"]
    foreign_keys = {
        tuple(element.parent.name for element in constraint.elements)
        for constraint in table.foreign_key_constraints
    }
    assert ("org_id", "workspace_id", "approval_id") in foreign_keys
    assert ("org_id", "workspace_id", "project_id") in foreign_keys
    assert ("org_id", "workspace_id") in foreign_keys


def test_red_team_attempts_are_unique_per_scenario_attempt_number():
    table = Base.metadata.tables["red_team_scenario_attempts"]
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("org_id", "workspace_id", "assessment_id", "scenario_id", "attempt_number") in unique_columns


def test_red_team_findings_link_to_same_workspace_qa_issue():
    table = Base.metadata.tables["red_team_findings"]
    foreign_keys = {
        tuple(element.parent.name for element in constraint.elements)
        for constraint in table.foreign_key_constraints
    }
    assert ("org_id", "workspace_id", "qa_issue_id") in foreign_keys
    assert ("org_id", "workspace_id", "scenario_attempt_id") in foreign_keys



def test_red_team_assessment_is_unique_per_scoped_approval():
    table = Base.metadata.tables["red_team_assessments"]
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("org_id", "workspace_id", "approval_id") in unique_columns



def test_red_team_finding_lifecycle_records_are_append_only_and_scope_linked():
    remediation = Base.metadata.tables["red_team_finding_remediations"]
    verification = Base.metadata.tables["red_team_finding_verifications"]
    remediation_foreign_keys = {
        tuple(element.parent.name for element in constraint.elements)
        for constraint in remediation.foreign_key_constraints
    }
    verification_foreign_keys = {
        tuple(element.parent.name for element in constraint.elements)
        for constraint in verification.foreign_key_constraints
    }
    assert ("org_id", "workspace_id", "finding_id") in remediation_foreign_keys
    assert ("org_id", "workspace_id", "finding_id", "remediation_id") in verification_foreign_keys
    assert ("org_id", "workspace_id", "assessment_id", "scenario_attempt_id") in verification_foreign_keys
    assert ("submitted_by_user_id",) in remediation_foreign_keys
    assert ("verified_by_user_id",) in verification_foreign_keys
