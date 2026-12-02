import pytest

from app.action_policy import (
    is_approval_required,
    red_team_assessment_resource_id,
)


def test_red_team_assessment_execution_requires_mandatory_approval():
    assert is_approval_required("security.assessment.execute")


def test_red_team_assessment_approval_resource_is_stable_and_scenario_order_independent():
    common = {
        "workspace_id": "workspace-a",
        "project_id": "project-a",
        "target_asset_ref": "asset:staging-app",
        "commit_sha": "a" * 40,
        "pack_version": "red-team-v1",
    }
    first = red_team_assessment_resource_id(**common, scenario_ids=["s1", "s2"])
    reordered = red_team_assessment_resource_id(**common, scenario_ids=["s2", "s1"])
    changed = red_team_assessment_resource_id(**common, scenario_ids=["s1", "s3"])

    assert first == reordered
    assert first != changed


def test_red_team_assessment_approval_resource_rejects_duplicate_scenarios():
    common = {
        "workspace_id": "workspace-a",
        "project_id": "project-a",
        "target_asset_ref": "asset:staging-app",
        "commit_sha": "a" * 40,
        "pack_version": "red-team-v1",
    }
    with pytest.raises(ValueError, match="unique"):
        red_team_assessment_resource_id(**common, scenario_ids=["s1", "s2", "s1"])


def test_red_team_assessment_approval_resource_rejects_empty_scenarios():
    common = {
        "workspace_id": "workspace-a",
        "project_id": "project-a",
        "target_asset_ref": "asset:staging-app",
        "commit_sha": "a" * 40,
        "pack_version": "red-team-v1",
    }
    with pytest.raises(ValueError, match="at least one"):
        red_team_assessment_resource_id(**common, scenario_ids=[])


def test_red_team_risk_acceptance_approval_resource_binds_commit_rationale_and_expiry():
    from datetime import datetime, timedelta, timezone
    from app.action_policy import red_team_risk_acceptance_resource_id

    expires_at = datetime.now(timezone.utc) + timedelta(days=7)
    common = {
        "workspace_id": "workspace-a",
        "finding_id": "finding-a",
        "accepted_commit_sha": "a" * 40,
        "rationale": "Temporary acceptance with monitoring and remediation tracking.",
        "expires_at": expires_at,
    }
    first = red_team_risk_acceptance_resource_id(**common)
    assert first == red_team_risk_acceptance_resource_id(**common)
    assert first != red_team_risk_acceptance_resource_id(**{**common, "accepted_commit_sha": "b" * 40})
    assert first != red_team_risk_acceptance_resource_id(**{**common, "rationale": "Different compensating controls and review date."})
    assert first != red_team_risk_acceptance_resource_id(**{**common, "expires_at": expires_at + timedelta(days=1)})


def test_red_team_release_approval_resource_binds_exact_assessment_commit_and_key():
    from app.action_policy import red_team_release_resource_id

    common = {
        "workspace_id": "workspace-a",
        "assessment_id": "assessment-a",
        "commit_sha": "a" * 40,
        "environment": "staging",
        "data_class": "synthetic",
        "pack_version": "red-team-v1",
        "scenario_ids": ["scenario-a", "scenario-b"],
        "project_id": "project-a",
        "target_asset_ref": "asset:staging-app",
        "idempotency_key": "release-check-001",
    }
    first = red_team_release_resource_id(**common)
    assert first == red_team_release_resource_id(**common)
    assert first != red_team_release_resource_id(**{**common, "commit_sha": "b" * 40})
    assert first != red_team_release_resource_id(**{**common, "idempotency_key": "release-check-002"})
    assert first != red_team_release_resource_id(**{**common, "target_asset_ref": "asset:other-app"})
    assert first != red_team_release_resource_id(**{**common, "scenario_ids": ["scenario-a"]})


def test_red_team_governance_actions_require_mandatory_founder_approval():
    assert is_approval_required("security.red_team.risk_accept")
    assert is_approval_required("security.red_team.release_clearance")
