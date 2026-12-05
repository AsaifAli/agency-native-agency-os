"""Small deterministic helpers for task terminal-state timestamps."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

_SUCCESS_STATUSES = frozenset({"completed", "succeeded", "done"})


def mark_task_succeeded(task: Any, *, completed_at: datetime | None = None) -> Any:
    """Mark a task successful and persist its first authoritative completion time.

    Repeated plan refreshes are idempotent: an existing completion timestamp is
    preserved. A later transition out of a successful state must clear the
    timestamp before this helper is called again.
    """
    timestamp = datetime.now(timezone.utc) if completed_at is None else completed_at
    if not isinstance(timestamp, datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("completed_at must be timezone-aware")
    if getattr(task, "status", None) not in _SUCCESS_STATUSES or getattr(task, "completed_at", None) is None:
        task.completed_at = timestamp.astimezone(timezone.utc)
    task.status = "succeeded"
    return task
