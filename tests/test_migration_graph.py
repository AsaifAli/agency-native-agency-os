from alembic.config import Config
from alembic.script import ScriptDirectory


def _revision_parents(revision):
    parents = revision.down_revision
    if parents is None:
        return ()
    return (parents,) if isinstance(parents, str) else tuple(parents)


def _is_ancestor(script, possible_ancestor, revision_id):
    pending = [revision_id]
    visited = set()
    while pending:
        current_id = pending.pop()
        if current_id in visited:
            continue
        visited.add(current_id)
        current = script.get_revision(current_id)
        for parent_id in _revision_parents(current):
            if parent_id == possible_ancestor:
                return True
            pending.append(parent_id)
    return False


def test_alembic_migration_graph_has_one_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    assert len(script.get_heads()) == 1


def test_worker_security_merge_does_not_repeat_ancestor_as_parent():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    merge = script.get_revision("aa1b2c3d4e5f")

    assert merge.down_revision == "m4c8e2a6f913"
    assert _is_ancestor(script, "z6f1b3d8a2c5", "m4c8e2a6f913")


def test_workspace_rls_release_runs_after_merged_application_schema():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    # The RLS restoration creates policies referencing tables contributed by
    # the artifact, workspace-learning, and audit-chain branches. It must run
    # after their merge, not on the earlier artifact-only ancestry.
    rls_release = script.get_revision("ab1c2d3e4f56")
    release_boundary = script.get_revision("ab2c3d4e5f67")
    schema_merge = script.get_revision("c1d2e3f4a5b6")

    assert rls_release.down_revision == "c1d2e3f4a5b6"
    assert release_boundary.down_revision == "ab1c2d3e4f56"
    assert set(schema_merge.down_revision) == {
        "b0c1d2e3f4a5", "b1c2d3e4f5a6", "d0a1b2c3d4e5",
    }


def test_tool_invocation_identity_session_constraint_follows_current_schema_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    integrity_revision = script.get_revision("c9e2a4b6d810")
    assert integrity_revision.down_revision == "ab2c3d4e5f67"
    assert script.get_heads() == ["c9e2a4b6d810"]
