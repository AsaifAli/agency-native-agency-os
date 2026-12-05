"""Automatic, idempotent second-pass completion review task creation.

The watchdog never marks a source task complete, approves a release, or executes
provider work itself. It creates one workspace-scoped QA delegation after the
source task is terminal and has no live executions. The normal OS worker queues
the review through the existing execution path and all founder review gates
remain in force.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.audit import record_event
from app.models import Execution, ExecutionStatus, Task
from app.workforce_models import Delegation, WorkforceMember

WATCHDOG_MARKER = "[agency-os-watchdog-review:v1:"
_SUCCESS_STATUSES = ("completed", "succeeded", "done")
_LIVE_EXECUTION_STATUSES = (
    ExecutionStatus.queued,
    ExecutionStatus.claimed,
    ExecutionStatus.running,
    ExecutionStatus.retry_wait,
    ExecutionStatus.paused,
)


def completion_fingerprint(task: Task) -> str:
    """Stable digest for one source-task completion snapshot."""
    created_at = task.created_at
    if created_at is not None and created_at.tzinfo is not None:
        created_at = created_at.astimezone(timezone.utc)
    completed_at = task.completed_at
    if completed_at is not None and completed_at.tzinfo is not None:
        completed_at = completed_at.astimezone(timezone.utc)
    material = "\n".join((
        task.org_id,
        task.workspace_id,
        task.id,
        task.title,
        task.description or "",
        created_at.isoformat() if created_at else "",
        completed_at.isoformat() if completed_at else "",
        task.status,
    ))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def build_review_description(task: Task, fingerprint: str) -> str:
    """Keep the review request bounded; source data is fetched through OS scope."""
    return (
        f"{WATCHDOG_MARKER}{fingerprint}]\n"
        f"Source task ID: {task.id}\n"
        f"Source task title: {task.title}\n\n"
        "Perform an independent second-pass completion review in this workspace. "
        "Inspect the source task and its linked requirements, acceptance criteria, "
        "execution history, blockers, and attached artifact receipts using "
        "authorized Agency OS tools. Verify artifact ownership and content digests; "
        "do not trust claims copied into this task. Record each check as pass, fail, "
        "or unverifiable and cite the exact OS evidence IDs. Do not modify the "
        "source task, accept risk, approve a release, send communications, spend "
        "money, change permissions, or deploy. Escalate missing evidence and "
        "uncertain results for founder review."
    )


def _active_reviewer(db: Session, org_id: str, workspace_id: str) -> WorkforceMember | None:
    return (
        db.query(WorkforceMember)
        .filter_by(
            org_id=org_id,
            workspace_id=workspace_id,
            department_key="quality_assurance_security",
            status="active",
            is_founder_reserved=False,
        )
        .filter(WorkforceMember.agent_id.is_not(None))
        .order_by(WorkforceMember.created_at.asc(), WorkforceMember.id.asc())
        .first()
    )


def _active_delegator(db: Session, org_id: str, workspace_id: str) -> WorkforceMember | None:
    return (
        db.query(WorkforceMember)
        .filter_by(
            org_id=org_id,
            workspace_id=workspace_id,
            department_key="office_chief_of_staff",
            status="active",
            is_founder_reserved=False,
        )
        .filter(WorkforceMember.agent_id.is_not(None))
        .order_by(WorkforceMember.created_at.asc(), WorkforceMember.id.asc())
        .first()
    )


def create_completion_review_tasks(
    db: Session,
    *,
    org_id: str,
    workspace_id: str,
    limit: int = 20,
    lookback_hours: int = 24,
    now: datetime | None = None,
) -> int:
    """Create at most one QA review child per successful task snapshot.

    The caller must supply a transaction already scoped to exactly one
    organization/workspace and commit or roll back the returned changes.
    """
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    if (not isinstance(lookback_hours, int) or isinstance(lookback_hours, bool)
            or not 1 <= lookback_hours <= 168):
        raise ValueError("lookback_hours must be an integer between 1 and 168")
    current = datetime.now(timezone.utc) if now is None else now
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    cutoff = current - timedelta(hours=lookback_hours)

    reviewer = _active_reviewer(db, org_id, workspace_id)
    delegator = _active_delegator(db, org_id, workspace_id)
    if reviewer is None or delegator is None:
        return 0

    candidates = (
        db.query(Task)
        .filter(
            Task.org_id == org_id,
            Task.workspace_id == workspace_id,
            Task.status.in_(_SUCCESS_STATUSES),
            Task.completed_at.is_not(None),
            Task.completed_at >= cutoff,
            ~Task.description.like(f"%{WATCHDOG_MARKER}%"),
        )
        .order_by(Task.completed_at.asc(), Task.id.asc())
        .with_for_update(skip_locked=True)
        .limit(limit)
        .all()
    )

    created = 0
    for task in candidates:
        # The row lock serializes concurrent watchdogs for the same task.
        fingerprint = completion_fingerprint(task)
        marker = f"{WATCHDOG_MARKER}{fingerprint}]"

        already_reviewed = (
            db.query(Delegation.id)
            .join(Task, Task.id == Delegation.child_task_id)
            .filter(
                Delegation.org_id == org_id,
                Delegation.workspace_id == workspace_id,
                Delegation.parent_task_id == task.id,
                Task.org_id == org_id,
                Task.workspace_id == workspace_id,
                Task.description.like(f"%{marker}%"),
            )
            .first()
        )
        if already_reviewed:
            continue

        has_live_execution = (
            db.query(Execution.id)
            .filter(
                Execution.org_id == org_id,
                Execution.workspace_id == workspace_id,
                Execution.task_id == task.id,
                Execution.status.in_(_LIVE_EXECUTION_STATUSES),
            )
            .first()
        )
        if has_live_execution:
            continue

        # Existing human/agent review delegations take precedence; the watchdog
        # must not create a competing reviewer or duplicate the approval chain.
        existing_review = (
            db.query(Delegation.id)
            .filter(
                Delegation.org_id == org_id,
                Delegation.workspace_id == workspace_id,
                Delegation.parent_task_id == task.id,
                Delegation.review_required.is_(True),
            )
            .first()
        )
        if existing_review:
            continue

        child = Task(
            org_id=org_id,
            workspace_id=workspace_id,
            title=f"Independent completion review: {task.title}"[:300],
            description=build_review_description(task, fingerprint),
            status="queued",
            milestone_id=task.milestone_id,
            created_by=task.created_by,
        )
        db.add(child)
        db.flush()

        delegation = Delegation(
            org_id=org_id,
            workspace_id=workspace_id,
            parent_task_id=task.id,
            child_task_id=child.id,
            delegated_by_member_id=delegator.id,
            assigned_to_member_id=reviewer.id,
            dependency_task_id=task.id,
            review_required=True,
            review_status="pending",
            status="ready",
            sequence_no=1,
        )
        db.add(delegation)
        db.flush()

        record_event(
            db,
            org_id,
            None,
            "workforce.task_completion_review_created",
            "task",
            task.id,
            workspace_id,
            {
                "review_task_id": child.id,
                "delegation_id": delegation.id,
                "reviewer_member_id": reviewer.id,
                "fingerprint": fingerprint,
            },
        )
        created += 1

    if created:
        db.flush()
    return created
