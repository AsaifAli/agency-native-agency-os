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



def test_requirement_migration_downgrades_refuse_to_discard_revision_history(monkeypatch):
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace
    import pytest

    migration_dir = Path(__file__).parents[1] / "migrations" / "versions"

    original_path = migration_dir / "p3a1b2c3d4e5_project_requirement_traceability.py"
    original_spec = importlib.util.spec_from_file_location("requirement_original_migration", original_path)
    original = importlib.util.module_from_spec(original_spec)
    original_spec.loader.exec_module(original)

    class ExistingHistory:
        def scalar_one(self):
            return 2

    class ExistingHistoryConnection:
        dialect = SimpleNamespace(name="postgresql")

        def execute(self, statement):
            return ExistingHistory()

    monkeypatch.setattr(original.op, "get_bind", lambda: ExistingHistoryConnection())
    with pytest.raises(RuntimeError, match="revision history exists"):
        original.downgrade()

    revision_path = migration_dir / "t2u4v6x8z0a2_allow_requirement_revision_history.py"
    revision_spec = importlib.util.spec_from_file_location("requirement_revision_migration", revision_path)
    revision = importlib.util.module_from_spec(revision_spec)
    revision_spec.loader.exec_module(revision)

    class DuplicateRevisionConnection:
        def execute(self, statement):
            return self

        def first(self):
            return ("duplicate",)

    monkeypatch.setattr(revision.op, "get_bind", lambda: DuplicateRevisionConnection())
    monkeypatch.setattr(
        revision.op, "batch_alter_table",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unsafe constraint recreation attempted")),
    )
    with pytest.raises(RuntimeError, match="multiple revisions already exist"):
        revision.downgrade()


def test_workspace_rls_requirement_migration_refuses_unsafe_organization_wide_downgrade():
    import importlib.util
    from pathlib import Path
    import pytest

    path = Path(__file__).parents[1] / "migrations" / "versions" / "q5c3d7e9a1b4_requirement_traceability_workspace_rls.py"
    spec = importlib.util.spec_from_file_location("requirement_workspace_rls_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    with pytest.raises(RuntimeError, match="cross-workspace access"):
        migration.downgrade()
