from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.task_watchdog import (
    WATCHDOG_MARKER,
    build_review_description,
    completion_fingerprint,
    create_completion_review_tasks,
)


def make_task(**overrides):
    values = {
        "id": "task-1",
        "org_id": "org-1",
        "workspace_id": "workspace-1",
        "title": "Implement delivery feature",
        "description": "Acceptance criteria: API responds with validated output.",
        "status": "succeeded",
        "created_at": datetime(2026, 12, 5, tzinfo=timezone.utc),
        "completed_at": datetime(2026, 12, 5, 1, tzinfo=timezone.utc),
        "milestone_id": "milestone-1",
        "created_by": "user-1",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_completion_fingerprint_is_stable_for_same_task_snapshot():
    task = make_task()
    assert completion_fingerprint(task) == completion_fingerprint(task)


def test_completion_fingerprint_changes_when_source_task_content_changes():
    original = make_task()
    changed = make_task(description="Acceptance criteria: different output.")
    assert completion_fingerprint(original) != completion_fingerprint(changed)


def test_completion_fingerprint_changes_when_completion_timestamp_changes():
    original = make_task()
    changed = make_task(completed_at=original.completed_at + timedelta(seconds=1))
    assert completion_fingerprint(original) != completion_fingerprint(changed)


def test_review_description_is_scoped_and_does_not_copy_untrusted_source_body():
    task = make_task(description="PRIVATE CLIENT PROMPT MUST NOT BE COPIED")
    fingerprint = completion_fingerprint(task)

    description = build_review_description(task, fingerprint)

    assert description.startswith(f"{WATCHDOG_MARKER}{fingerprint}]")
    assert task.id in description
    assert "PRIVATE CLIENT PROMPT MUST NOT BE COPIED" not in description
    assert "Do not modify the source task" in description
    assert "founder review" in description


@pytest.mark.parametrize("limit", [0, -1, 101, True, 1.5, "5"])
def test_watchdog_rejects_invalid_batch_limit_before_database_access(limit):
    with pytest.raises(ValueError, match="between 1 and 100"):
        create_completion_review_tasks(
            None,
            org_id="org-1",
            workspace_id="workspace-1",
            limit=limit,
        )


@pytest.mark.parametrize("lookback_hours", [0, -1, 169, True, 1.5, "24"])
def test_watchdog_rejects_invalid_lookback_before_database_access(lookback_hours):
    with pytest.raises(ValueError, match="lookback_hours"):
        create_completion_review_tasks(
            None,
            org_id="org-1",
            workspace_id="workspace-1",
            lookback_hours=lookback_hours,
        )


def test_watchdog_requires_timezone_aware_clock_before_database_access():
    with pytest.raises(ValueError, match="timezone-aware"):
        create_completion_review_tasks(
            None,
            org_id="org-1",
            workspace_id="workspace-1",
            now=datetime(2026, 12, 5),
        )
