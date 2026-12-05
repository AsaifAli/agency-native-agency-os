from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.task_lifecycle import mark_task_succeeded


def test_mark_task_succeeded_sets_status_and_aware_completion_timestamp():
    task = SimpleNamespace(status="running", completed_at=None)
    completed_at = datetime(2026, 12, 5, 8, tzinfo=timezone.utc)

    result = mark_task_succeeded(task, completed_at=completed_at)

    assert result is task
    assert task.status == "succeeded"
    assert task.completed_at == completed_at


def test_mark_task_succeeded_preserves_first_completion_time_on_repeated_refresh():
    original = datetime(2026, 12, 5, 8, tzinfo=timezone.utc)
    task = SimpleNamespace(status="succeeded", completed_at=original)

    mark_task_succeeded(task, completed_at=original + timedelta(minutes=5))

    assert task.completed_at == original


def test_mark_task_succeeded_rejects_naive_completion_timestamp():
    task = SimpleNamespace(status="running", completed_at=None)

    with pytest.raises(ValueError, match="timezone-aware"):
        mark_task_succeeded(task, completed_at=datetime(2026, 12, 5, 8))
