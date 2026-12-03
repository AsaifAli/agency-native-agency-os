"""Schema contracts for Phase 3.1 requirement traceability.

These tests intentionally precede the implementation. They pin the tenant and
relationship constraints that the ORM models must provide before API work starts.
"""
from sqlalchemy import UniqueConstraint

from app.db import Base, REQUIRED_RLS_TABLES
import app.models  # noqa: F401 - register shared models
import app.domain_models  # noqa: F401 - register Revenue/Delivery models


REQUIREMENT_TABLES = {
    "project_requirements",
    "project_requirement_revisions",
    "requirement_task_links",
    "requirement_qa_issue_links",
    "requirement_evaluation_links",
}


def _unique_keys(table):
    return {
        tuple(constraint.columns.keys())
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def _foreign_key_pairs(table):
    return {
        (
            tuple(constraint.column_keys),
            tuple(element.target_fullname for element in constraint.elements),
        )
        for constraint in table.foreign_key_constraints
    }


def test_requirement_traceability_models_are_registered():
    assert REQUIREMENT_TABLES <= set(Base.metadata.tables)


def test_requirement_registry_is_unique_within_project_and_workspace_scoped():
    table = Base.metadata.tables["project_requirements"]
    assert {
        "id", "org_id", "workspace_id", "project_id", "requirement_key",
        "current_revision", "status",
    } <= set(table.columns.keys())
    assert ("org_id", "workspace_id", "project_id", "requirement_key") in _unique_keys(table)
    assert (
        ("org_id", "workspace_id", "project_id"),
        ("projects.org_id", "projects.workspace_id", "projects.id"),
    ) in _foreign_key_pairs(table)


def test_requirement_revision_history_has_monotonic_unique_revision_identity():
    table = Base.metadata.tables["project_requirement_revisions"]
    assert {
        "org_id", "workspace_id", "project_id", "requirement_id",
        "revision_number", "change_reason", "created_by_user_id",
    } <= set(table.columns.keys())
    assert (
        "org_id", "workspace_id", "requirement_id", "revision_number"
    ) in _unique_keys(table)
    assert (
        "org_id", "workspace_id", "project_id", "requirement_id"
    ) not in _unique_keys(table), "A requirement must support multiple revisions"
    assert (
        ("org_id", "workspace_id", "project_id", "requirement_id"),
        (
            "project_requirements.org_id",
            "project_requirements.workspace_id",
            "project_requirements.project_id",
            "project_requirements.id",
        ),
    ) in _foreign_key_pairs(table)


def test_requirement_task_links_are_workspace_scoped_and_unique():
    table = Base.metadata.tables["requirement_task_links"]
    assert {"org_id", "workspace_id", "project_id", "requirement_id", "milestone_id", "task_id"} <= set(table.columns.keys())
    assert ("org_id", "workspace_id", "requirement_id", "task_id") in _unique_keys(table)
    pairs = _foreign_key_pairs(table)
    assert (
        ("org_id", "workspace_id", "project_id", "requirement_id"),
        (
            "project_requirements.org_id",
            "project_requirements.workspace_id",
            "project_requirements.project_id",
            "project_requirements.id",
        ),
    ) in pairs
    assert (
        ("org_id", "workspace_id", "project_id", "milestone_id"),
        ("milestones.org_id", "milestones.workspace_id", "milestones.project_id", "milestones.id"),
    ) in pairs
    assert (
        ("org_id", "workspace_id", "milestone_id", "task_id"),
        ("tasks.org_id", "tasks.workspace_id", "tasks.milestone_id", "tasks.id"),
    ) in pairs


def test_requirement_qa_issue_links_preserve_same_project_scope():
    table = Base.metadata.tables["requirement_qa_issue_links"]
    assert {"org_id", "workspace_id", "project_id", "requirement_id", "qa_issue_id"} <= set(table.columns.keys())
    assert ("org_id", "workspace_id", "requirement_id", "qa_issue_id") in _unique_keys(table)
    pairs = _foreign_key_pairs(table)
    assert (
        ("org_id", "workspace_id", "project_id", "requirement_id"),
        (
            "project_requirements.org_id",
            "project_requirements.workspace_id",
            "project_requirements.project_id",
            "project_requirements.id",
        ),
    ) in pairs
    assert (
        ("org_id", "workspace_id", "project_id", "qa_issue_id"),
        (
            "qa_issues.org_id",
            "qa_issues.workspace_id",
            "qa_issues.project_id",
            "qa_issues.id",
        ),
    ) in pairs


def test_requirement_evaluation_links_cannot_cross_workspace_or_unlinked_task():
    table = Base.metadata.tables["requirement_evaluation_links"]
    assert {
        "org_id", "workspace_id", "project_id", "requirement_id",
        "task_id", "evaluation_run_id",
    } <= set(table.columns.keys())
    assert ("org_id", "workspace_id", "requirement_id", "evaluation_run_id") in _unique_keys(table)
    pairs = _foreign_key_pairs(table)
    assert (
        ("org_id", "workspace_id", "project_id", "requirement_id"),
        (
            "project_requirements.org_id",
            "project_requirements.workspace_id",
            "project_requirements.project_id",
            "project_requirements.id",
        ),
    ) in pairs
    assert (
        ("org_id", "workspace_id", "evaluation_run_id", "task_id"),
        (
            "evaluation_runs.org_id",
            "evaluation_runs.workspace_id",
            "evaluation_runs.id",
            "evaluation_runs.task_id",
        ),
    ) in pairs
    assert (
        ("org_id", "workspace_id", "requirement_id", "task_id"),
        (
            "requirement_task_links.org_id",
            "requirement_task_links.workspace_id",
            "requirement_task_links.requirement_id",
            "requirement_task_links.task_id",
        ),
    ) in pairs
def test_all_requirement_traceability_tables_are_in_closed_rls_inventory():
    assert REQUIREMENT_TABLES <= REQUIRED_RLS_TABLES
