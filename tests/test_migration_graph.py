from pathlib import Path
import re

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


def test_final_provider_event_merge_joins_artifact_and_runtime_heads():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    merge = script.get_revision("p1q3r5s7t9u1")
    assert set(_revision_parents(merge)) == {
        "a1b3c5d7e9f1",
        "n9b1d3f5a7c9",
    }
    assert _is_ancestor(script, "z9d4f6a8b0c2", "p1q3r5s7t9u1")
    assert _is_ancestor(script, "m8n0p2r4t6v8", "p1q3r5s7t9u1")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_task_completion_timestamp_migration_extends_the_canonical_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("td20261205a1")
    assert revision.down_revision == "p1q3r5s7t9u1"
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_alembic_migration_graph_has_one_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_operational_alerts_migration_follows_workspace_capability_function():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    operational_alerts = script.get_revision("a1b2c3d4e5f6")

    assert operational_alerts.down_revision == "e1f4a6b8c0d2"
    assert _is_ancestor(script, "e1f4a6b8c0d2", "a1b2c3d4e5f6")
    assert _is_ancestor(script, "a1b2c3d4e5f6", "z9d4f6a8b0c2")
    assert not _is_ancestor(script, "z9d4f6a8b0c2", "a1b2c3d4e5f6")


def test_qa_merge_preserves_both_independent_heads():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    qa_merge = script.get_revision("q1a2b3c4d5e6")
    assert set(_revision_parents(qa_merge)) == {
        "b7e1c3d5f902", "d1e3f5a7b9c2",
    }


def test_final_merge_joins_support_and_application_heads():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    final_merge = script.get_revision("d2e4f6a8b0c1")
    assert set(_revision_parents(final_merge)) == {
        "a7c9e1b3d5f7", "c9e2a4b6d810",
    }


def test_merge_revisions_do_not_repeat_an_ancestor_as_a_parent():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revisions = {
        revision.revision: revision
        for revision in script.revision_map._revision_map.values()
        if revision is not None and revision.revision is not None
    }
    for revision in revisions.values():
        parents = _revision_parents(revision)
        for index, left_parent in enumerate(parents):
            for right_parent in parents[index + 1:]:
                assert not _is_ancestor(script, left_parent, right_parent), (
                    f"Merge revision {revision.revision} redundantly declares "
                    f"ancestor {left_parent} alongside descendant {right_parent}"
                )
                assert not _is_ancestor(script, right_parent, left_parent), (
                    f"Merge revision {revision.revision} redundantly declares "
                    f"ancestor {right_parent} alongside descendant {left_parent}"
                )


def test_tool_invocation_identity_session_constraint_exists_before_binding():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    # r4b8d2f6a103 creates the composite unique key on agent_sessions that
    # c9e2a4b6d810 references from tool_invocations.
    assert _is_ancestor(script, "r4b8d2f6a103", "c9e2a4b6d810")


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
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_agent_session_security_fix_precedes_worker_runtime_grants():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("s1a2b3c4d5e6")
    assert revision.down_revision == "r3d7e9a1c5f2"
    assert _is_ancestor(script, "s1a2b3c4d5e6", "s5e7a9c1d3f6")
    assert _is_ancestor(script, "s5e7a9c1d3f6", "s6f8a0b2c4d6")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_worker_runtime_grants_follow_agent_session_security_fix():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("s4e6f8a0b2c4")
    final_release = script.get_revision("s5e7a9c1d3f6")
    assert revision.down_revision == "s1a2b3c4d5e6"
    assert final_release.down_revision == "s4e6f8a0b2c4"
    assert _is_ancestor(script, "s1a2b3c4d5e6", "s5e7a9c1d3f6")
    assert _is_ancestor(script, "s5e7a9c1d3f6", "s6f8a0b2c4d6")
    assert script.get_heads() == ["x1c4e6a8b0d2"]

def test_machine_identity_rls_case_guard_follows_security_runtime_release():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("s6f8a0b2c4d6")
    assert revision.down_revision == "s5e7a9c1d3f6"
    assert _is_ancestor(script, "s5e7a9c1d3f6", "s6f8a0b2c4d6")
    assert _is_ancestor(script, "s6f8a0b2c4d6", "s7a9c1d3f5b7")
    assert script.get_heads() == ["x1c4e6a8b0d2"]

def test_founder_authority_table_revocation_follows_machine_identity_rls_guard():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("s7a9c1d3f5b7")
    assert revision.down_revision == "s6f8a0b2c4d6"
    assert _is_ancestor(script, "s6f8a0b2c4d6", "s7a9c1d3f5b7")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_founder_authority_predicate_follows_direct_table_access_revocation():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    predicate = script.get_revision("s8b0d2f4a6c8")
    assert predicate.down_revision == "s7a9c1d3f5b7"
    assert _is_ancestor(script, "s7a9c1d3f5b7", "s8b0d2f4a6c8")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_red_team_worker_claim_capability_follows_founder_authority_predicate():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("t1c3e5a7b9d2")
    assert revision.down_revision == "s8b0d2f4a6c8"
    assert _is_ancestor(script, "s8b0d2f4a6c8", "t1c3e5a7b9d2")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_red_team_worker_scope_binding_follows_claim_capability():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("u2d4f6a8c0e1")
    assert revision.down_revision == "t1c3e5a7b9d2"
    assert _is_ancestor(script, "t1c3e5a7b9d2", "u2d4f6a8c0e1")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_red_team_attempt_lease_renewal_follows_workspace_scope_binding():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("v3c5e7a9b1d2")
    assert revision.down_revision == "u2d4f6a8c0e1"
    assert _is_ancestor(script, "u2d4f6a8c0e1", "v3c5e7a9b1d2")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_red_team_initial_lease_workspace_cap_follows_renewal_fencing():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("v4c6e8a0b2d3")
    assert revision.down_revision == "v3c5e7a9b1d2"
    assert _is_ancestor(script, "v3c5e7a9b1d2", "v4c6e8a0b2d3")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_red_team_expired_attempt_recovery_follows_initial_workspace_lease_cap():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("w5d7f9a1c3e4")
    assert revision.down_revision == "v4c6e8a0b2d3"
    assert _is_ancestor(script, "v4c6e8a0b2d3", "w5d7f9a1c3e4")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_red_team_expired_assessment_queue_finalization_follows_recovery():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("x6e8a0b2d4f5")
    assert revision.down_revision == "w5d7f9a1c3e4"
    assert _is_ancestor(script, "w5d7f9a1c3e4", "x6e8a0b2d4f5")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_red_team_attempt_completion_follows_expiry_finalization():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("y7f9b1d3e5a6")
    assert revision.down_revision == "x6e8a0b2d4f5"
    assert _is_ancestor(script, "x6e8a0b2d4f5", "y7f9b1d3e5a6")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_red_team_completion_sql_hardening_follows_completion_rpc():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("a8c0e2f4b6d8")
    assert revision.down_revision == "y7f9b1d3e5a6"
    assert _is_ancestor(script, "y7f9b1d3e5a6", "b3e5f7a9c1d2")
    assert script.get_heads() == ["x1c4e6a8b0d2"]




def test_audit_event_chain_follows_canonical_recording_consent_revision():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    audit_chain = script.get_revision("c5e7a9b1d3f5")
    assert audit_chain.down_revision == "aa2b3c4d5e6f"
    assert _is_ancestor(script, "aa2b3c4d5e6f", "c5e7a9b1d3f5")
    assert _is_ancestor(script, "c5e7a9b1d3f5", "b3e5f7a9c1d2")
    assert script.get_heads() == ["x1c4e6a8b0d2"]

def test_worker_maintenance_migration_has_a_unique_revision_id():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    worker_maintenance = script.get_revision("aa1c3e5f7b9d")
    assert worker_maintenance.down_revision == "z9d4f6a8b0c2"


def test_final_migration_merge_joins_only_independent_heads():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    merge = script.get_revision("ab2d4f6a8c0e")
    assert set(_revision_parents(merge)) == {
        "aa1c3e5f7b9d",
        "b3e5f7a9c1d2",
    }
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_audit_chain_terminal_revision_is_already_in_application_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    merge = script.get_revision("ab2d4f6a8c0e")
    assert "d0a1b2c3d4e5" not in _revision_parents(merge)
    assert "c5e7a9b1d3f5" not in _revision_parents(merge)
    assert _is_ancestor(script, "c5e7a9b1d3f5", "b3e5f7a9c1d2")
    assert _is_ancestor(script, "d0a1b2c3d4e5", "b3e5f7a9c1d2")


def test_red_team_claim_target_alias_fix_precedes_checkpoint_outbox_producer():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("a1b3c5d7e9f0")
    assert revision.down_revision == "z1a3c5e7f9b2"
    checkpoint_producer = script.get_revision("a2c4e6f8b0d2")
    assert checkpoint_producer.down_revision == "a1b3c5d7e9f0"
    assert _is_ancestor(script, "a1b3c5d7e9f0", "a2c4e6f8b0d2")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_red_team_claim_workspace_cap_execution_fix_follows_restoration_revision():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    restoration = script.get_revision("a3d5f7b9c1e3")
    assert restoration.down_revision == "a2c4e6f8b0d2"
    execution_fix = script.get_revision("a4e6f8a0b2d4")
    assert execution_fix.down_revision == "a3d5f7b9c1e3"
    assert _is_ancestor(script, "v4c6e8a0b2d3", "a4e6f8a0b2d4")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_worker_agent_session_scope_fix_follows_claim_lease_repairs():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("a5b7c9d1e3f5")
    assert revision.down_revision == "a4e6f8a0b2d4"
    assert _is_ancestor(script, "s1a2b3c4d5e6", "a5b7c9d1e3f5")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_worker_agent_session_insert_guard_is_fenced_by_active_session_state():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("a6c8e0f2b4d6")
    assert revision.down_revision == "a5b7c9d1e3f5"
    assert _is_ancestor(script, "s1a2b3c4d5e6", "a6c8e0f2b4d6")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_checkpoint_capability_revocation_trigger_follows_finalization_rpcs():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("d3f5a7b9c1e4")
    assert revision.down_revision == "c3e5f7a9b1d3"
    assert _is_ancestor(script, "c3e5f7a9b1d3", "d3f5a7b9c1e4")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_audit_checkpoint_completion_rpcs_follow_the_capability_foundation():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("c3e5f7a9b1d3")
    assert revision.down_revision == "b2d4f6a8c0e2"
    assert _is_ancestor(script, "b2d4f6a8c0e2", "c3e5f7a9b1d3")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_audit_checkpoint_capability_rpcs_follow_the_current_worker_security_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("b2d4f6a8c0e2")
    assert revision.down_revision == "a6c8e0f2b4d6"
    assert _is_ancestor(script, "a2c4e6f8b0d2", "b2d4f6a8c0e2")
    assert script.get_heads() == ["x1c4e6a8b0d2"]




def test_checkpoint_verified_snapshot_rpc_follows_finalization_idempotency():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("e5a7c9d1f3b5")
    assert revision.down_revision == "d4f6a8b0c2e4"
    assert _is_ancestor(script, "d4f6a8b0c2e4", "e5a7c9d1f3b5")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_checkpoint_created_at_capability_rpc_follows_verified_snapshot():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("f6a8c0e2b4d6")
    assert revision.down_revision == "e5a7c9d1f3b5"
    assert _is_ancestor(script, "e5a7c9d1f3b5", "f6a8c0e2b4d6")
    assert script.get_heads() == ["x1c4e6a8b0d2"]

def test_checkpoint_claim_conflict_target_fix_follows_requirement_schema_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("q4b2c3d4e5f6")
    assert revision.down_revision == "p3a1b2c3d4e5"
    assert _is_ancestor(script, "b2d4f6a8c0e2", "q4b2c3d4e5f6")
    assert script.get_heads() == ["x1c4e6a8b0d2"]

def test_checkpoint_claim_migration_uses_unambiguous_primary_key_constraint():
    migration = Path(
        "migrations/versions/q4b2c3d4e5f6_audit_checkpoint_claim_conflict_target.py"
    ).read_text()
    assert (
        "ON CONFLICT ON CONSTRAINT audit_checkpoint_capabilities_pkey"
        in migration
    )


def test_red_team_lifecycle_privilege_fix_follows_append_only_tables():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("f1a3c5e7b9d1")
    assert revision.down_revision == "e9b1d3f5a7c2"
    assert _is_ancestor(script, "e9b1d3f5a7c2", "f1a3c5e7b9d1")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_founder_provider_spend_policy_follows_red_team_privilege_fix():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("e2f4a6c8d0b1")
    assert revision.down_revision == "f1a3c5e7b9d1"
    assert _is_ancestor(script, "f1a3c5e7b9d1", "e2f4a6c8d0b1")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_red_team_release_governance_follows_provider_spend_policy_as_single_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("f4a6c8d0e2b3")
    assert revision.down_revision == "e2f4a6c8d0b1"
    assert _is_ancestor(script, "e2f4a6c8d0b1", "f4a6c8d0e2b3")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_final_qa_and_red_team_merge_joins_issue_ownership_branch():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    final_merge = script.get_revision("b7d9f1a3c5e8")
    assert set(_revision_parents(final_merge)) == {
        "a0b2c4d6e8f1",
        "f4a6c8d0e2b3",
    }
    assert _is_ancestor(script, "f4a6c8d0e2b3", "b7d9f1a3c5e8")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_final_merge_unifies_both_parallel_qa_release_merge_revisions():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    final_merge = script.get_revision("c4e6a8b0d2f4")
    assert set(_revision_parents(final_merge)) == {
        "b7d9f1a3c5e8",
        "b5d7f9a1c3e5",
    }
    assert _is_ancestor(script, "a0b2c4d6e8f1", "c4e6a8b0d2f4")
    assert _is_ancestor(script, "f4a6c8d0e2b3", "c4e6a8b0d2f4")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_red_team_runner_attestation_migration_follows_final_schema_merge():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("e0f1a2b3c4d5")
    assert revision.down_revision == "d6f8a0b2c4e6"
    assert _is_ancestor(script, "c4e6a8b0d2f4", "h9i1k3m5n7p2")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_artifact_scan_evidence_migration_follows_artifact_metadata_table():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("z9d4f6a8b0c2")
    assert set(_revision_parents(revision)) == {
        "z8b2d4f6a1c3", "f0a1b2c3d4e5",
    }
    assert _is_ancestor(script, "f0a1b2c3d4e5", "z9d4f6a8b0c2")


def test_red_team_evidence_index_follows_runner_attestation_migration():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("g8h0j2l4n6p8")
    assert revision.down_revision == "e0f1a2b3c4d5"
    assert _is_ancestor(script, "e0f1a2b3c4d5", "g8h0j2l4n6p8")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_final_evidence_merge_preserves_security_and_red_team_histories():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    final_merge = script.get_revision("h9i1k3m5n7p2")
    assert set(_revision_parents(final_merge)) == {
        "c4e6a8b0d2f4",
        "g8h0j2l4n6p8",
    }
    assert _is_ancestor(script, "c4e6a8b0d2f4", "h9i1k3m5n7p2")
    assert _is_ancestor(script, "g8h0j2l4n6p8", "h9i1k3m5n7p2")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_red_team_evidence_reconciliation_follows_trigger_hardening():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("k3l5m7n9p1r3")
    assert revision.down_revision == "j2k4m6n8p0q2"
    assert _is_ancestor(script, "j2k4m6n8p0q2", "k3l5m7n9p1r3")


def test_red_team_evidence_scenario_column_repair_precedes_scope_digest_repair():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("l4m6n8p0q2s4")
    assert revision.down_revision == "k3l5m7n9p1r3"
    assert _is_ancestor(script, "k3l5m7n9p1r3", "l4m6n8p0q2s4")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_red_team_evidence_scope_digest_repair_precedes_worker_scope_read_rpc():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("m5n7p9q1r3t5")
    assert revision.down_revision == "l4m6n8p0q2s4"
    assert _is_ancestor(script, "l4m6n8p0q2s4", "m5n7p9q1r3t5")
    scope_rpc = script.get_revision("n7p9r1t3v5x7")
    assert scope_rpc.down_revision == "m5n7p9q1r3t5"
    assert _is_ancestor(script, "m5n7p9q1r3t5", "n7p9r1t3v5x7")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_migration_revision_ids_are_unique():
    seen = {}
    revision_pattern = re.compile(
        r"""(?m)^revision(?:[ \t]*:[ \t]*[^=]+)?[ \t]*=[ \t]*["']([^"']+)["']"""
    )
    for migration_path in sorted(Path("migrations/versions").glob("*.py")):
        source = migration_path.read_text(encoding="utf-8")
        match = revision_pattern.search(source)
        if match is None:
            continue
        revision_id = match.group(1)
        assert revision_id not in seen, (
            f"Duplicate Alembic revision {revision_id}: "
            f"{seen.get(revision_id)} and {migration_path.name}"
        )
        seen[revision_id] = migration_path.name



def test_removed_duplicate_merge_revision_ids_remain_upgrade_compatible():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    # These no-op revisions were previously committed and may already be
    # present in deployed databases' alembic_version table. Keep them resolvable.
    assert script.get_revision("f4a8c0e2b6d4") is not None
    legacy_merge = script.get_revision("f5b9d1e3a7c2")
    assert legacy_merge is not None
    assert set(legacy_merge.down_revision) == {
        "f4a8c0e2b6d4", "d4f6a8c0e2b4",
    }
    assert _is_ancestor(script, "e5a7c9d1f3b5", "f4a8c0e2b6d4")
    assert _is_ancestor(script, "f4a8c0e2b6d4", "u6b8d0f2a4c6")
    assert _is_ancestor(script, "f5b9d1e3a7c2", "u6b8d0f2a4c6")
    assert script.get_heads() == ["x1c4e6a8b0d2"]


def test_red_team_orphan_review_migration_follows_persisted_report_artifacts():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("u6b8d0f2a4c6")
    assert revision.down_revision == "u5a7c9e1b3d5"
    assert _is_ancestor(script, "u5a7c9e1b3d5", "u6b8d0f2a4c6")
    assert script.get_heads() == ["x1c4e6a8b0d2"]



def test_execution_deadline_migration_follows_current_schema_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    revision = script.get_revision("v9e1c3a5b7d2")
    assert revision.down_revision == "u6b8d0f2a4c6"
    assert script.get_heads() == ["x1c4e6a8b0d2"]
    migration = Path(
        "migrations/versions/v9e1c3a5b7d2_execution_deadlines.py"
    ).read_text(encoding="utf-8")
    assert "deadline_at" in migration
    assert "e.deadline_at > clock_timestamp()" in migration


def test_checkpoint_identity_and_red_team_history_have_a_nonredundant_release_head():
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    identity = script.get_revision("r5c6d7e8f9a0")
    release = script.get_revision("m8n0p2r4t6v8")
    artifact_completion = script.get_revision("n9b1d3f5a7c9")
    assert identity.down_revision == "f2a4c6e8b0d1"
    assert _is_ancestor(script, "q4b2c3d4e5f6", "r5c6d7e8f9a0")
    assert release.down_revision == "r5c6d7e8f9a0"
    assert artifact_completion.down_revision == "m8n0p2r4t6v8"
    assert script.get_heads() == ["x1c4e6a8b0d2"]
