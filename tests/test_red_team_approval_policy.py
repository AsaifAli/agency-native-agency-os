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
