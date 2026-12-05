"""Workspace-scoped QA issue lifecycle with audit-backed transitions."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth import (
    Principal,
    get_principal,
    has_founder_authority,
    require_membership,
    require_workspace_access_from_context,
)
from app.audit import record_event
from app.db import get_db
from app.data_protection import DataProtectionBlocked, sanitize_text
from app.domain_models import Milestone, Project, QAIssue
from app.models import AuditEvent, EvaluationRun, Membership, Role, Task, WorkspaceGrant
from app.user_identity import get_user_by_id
from app.red_team_models import RedTeamFinding, RedTeamFindingVerification


router = APIRouter(prefix="/v1/orgs/{org_id}/qa", tags=["quality-assurance"])

QA_WRITERS = {Role.owner, Role.admin, Role.operator, Role.reviewer}
QA_READERS = {Role.owner, Role.admin, Role.operator, Role.reviewer, Role.viewer}
VALID_SEVERITIES = {"blocker", "critical", "major", "minor", "cosmetic"}
TRANSITIONS = {
    "open": {"triaged"},
    "triaged": {"in_progress"},
    "in_progress": {"fixed"},
    "fixed": {"retest"},
    "retest": {"in_progress", "closed"},
    "closed": set(),
}


class QAIssueCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    project_id: str = Field(min_length=1, max_length=36)
    task_id: str = Field(min_length=1, max_length=36)
    title: str = Field(min_length=3, max_length=240)
    description: str = Field(min_length=3, max_length=12000)
    severity: str = Field(default="major", pattern="^(blocker|critical|major|minor|cosmetic)$")
    reproducible_steps: list[str] = Field(default_factory=list, max_length=100)
    expected_result: str = Field(default="", max_length=8000)
    actual_result: str = Field(default="", max_length=8000)
    evidence_references: list[str] = Field(default_factory=list, max_length=100)
    assigned_to_user_id: str | None = Field(default=None, max_length=36)
    due_at: datetime | None = None


class QAIssueOwnershipUpdate(BaseModel):
    assigned_to_user_id: str | None = Field(default=None, max_length=36)
    due_at: datetime | None = None


class QAIssueTransition(BaseModel):
    status: str = Field(pattern="^(triaged|in_progress|fixed|retest|closed)$")
    retest_evaluation_run_id: str | None = Field(default=None, max_length=36)
    note: str = Field(default="", max_length=2000)


class QAIssueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    project_id: str
    task_id: str
    title: str
    description: str
    severity: str
    status: str
    reproducible_steps: list
    expected_result: str
    actual_result: str
    evidence_references: list
    assigned_to_user_id: str | None
    due_at: datetime | None
    retest_evaluation_run_id: str | None
    retest_evidence_trust: str | None
    fixed_at: datetime | None
    closed_at: datetime | None
    closed_by_user_id: str | None
    created_by_user_id: str
    created_at: datetime
    updated_at: datetime


class QAIssueHistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    event_type: str
    actor_user_id: str | None
    payload: dict
    created_at: datetime


def _authorize(org_id: str, workspace_id: str, p: Principal, db: Session, *, write: bool):
    role = require_membership(org_id, p, db)
    allowed = QA_WRITERS if write else QA_READERS
    if role not in allowed and not has_founder_authority(db, org_id, p.user.id):
        from app.auth import require_role
        require_role(role, allowed)
    require_workspace_access_from_context(org_id, workspace_id, db)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _safe_text(value: str) -> str:
    try:
        return sanitize_text(value)[0]
    except DataProtectionBlocked as exc:
        raise HTTPException(422, "QA content blocked by data-protection policy") from exc


@router.post("/issues", response_model=QAIssueOut, status_code=201)
def create_qa_issue(
    org_id: str,
    body: QAIssueCreate,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    _authorize(org_id, body.workspace_id, p, db, write=True)
    project = db.query(Project).filter_by(
        id=body.project_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    if project is None:
        raise HTTPException(404, "Project not found in this workspace")

    task = db.query(Task).filter_by(
        id=body.task_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    if task is None:
        raise HTTPException(404, "Task not found in this workspace")

    if task.milestone_id:
        milestone = db.query(Milestone).filter_by(
            id=task.milestone_id, org_id=org_id, workspace_id=body.workspace_id,
        ).first()
        if milestone is None or milestone.project_id != body.project_id:
            raise HTTPException(409, "Task milestone does not belong to the selected project")

    if body.due_at is not None and (body.due_at.tzinfo is None or body.due_at.utcoffset() is None):
        raise HTTPException(422, "due_at must include a timezone")

    if body.assigned_to_user_id:
        assigned_member = db.query(Membership).filter_by(
            org_id=org_id, user_id=body.assigned_to_user_id,
        ).first()
        assigned_user = get_user_by_id(db, body.assigned_to_user_id)
        workspace_grant = db.query(WorkspaceGrant).filter_by(
            org_id=org_id, workspace_id=body.workspace_id,
            user_id=body.assigned_to_user_id, revoked_at=None,
        ).first()
        if assigned_member is None or assigned_user is None or workspace_grant is None:
            raise HTTPException(404, "Assignee does not have access to this workspace")

    issue = QAIssue(
        org_id=org_id,
        workspace_id=body.workspace_id,
        project_id=body.project_id,
        task_id=body.task_id,
        title=_safe_text(body.title),
        description=_safe_text(body.description),
        severity=body.severity,
        reproducible_steps=[_safe_text(value) for value in body.reproducible_steps],
        expected_result=_safe_text(body.expected_result),
        actual_result=_safe_text(body.actual_result),
        evidence_references=[_safe_text(value) for value in body.evidence_references],
        assigned_to_user_id=body.assigned_to_user_id,
        due_at=_utc(body.due_at) if body.due_at is not None else None,
        created_by_user_id=p.user.id,
    )
    db.add(issue)
    db.flush()
    record_event(
        db, org_id, p.user.id, "qa_issue.created", "qa_issue",
        issue.id, body.workspace_id,
        {"project_id": issue.project_id, "task_id": issue.task_id,
         "severity": issue.severity, "status": issue.status,
         "assigned_to_user_id": issue.assigned_to_user_id,
         "due_at": issue.due_at.isoformat() if issue.due_at else None},
    )
    db.commit()
    db.refresh(issue)
    return issue


@router.get("/issues", response_model=list[QAIssueOut])
def list_qa_issues(
    org_id: str,
    workspace_id: str = Query(min_length=1),
    status: str | None = None,
    severity: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    _authorize(org_id, workspace_id, p, db, write=False)
    query = db.query(QAIssue).filter_by(org_id=org_id, workspace_id=workspace_id)
    if status:
        if status not in {"open", "triaged", "in_progress", "fixed", "retest", "closed"}:
            raise HTTPException(422, "Invalid QA issue status")
        query = query.filter(QAIssue.status == status)
    if severity:
        if severity not in VALID_SEVERITIES:
            raise HTTPException(422, "Invalid QA issue severity")
        query = query.filter(QAIssue.severity == severity)
    return query.order_by(QAIssue.updated_at.desc()).limit(limit).all()


@router.patch("/issues/{issue_id}/ownership", response_model=QAIssueOut)
def update_qa_issue_ownership(
    org_id: str,
    issue_id: str,
    body: QAIssueOwnershipUpdate,
    workspace_id: str = Query(min_length=1),
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    """Update a QA issue's workspace-scoped owner and due date with audit."""
    _authorize(org_id, workspace_id, p, db, write=True)
    changed_fields = body.model_fields_set.intersection({"assigned_to_user_id", "due_at"})
    if not changed_fields:
        raise HTTPException(422, "At least one ownership or due-date field is required")

    if "due_at" in changed_fields and body.due_at is not None:
        if body.due_at.tzinfo is None or body.due_at.utcoffset() is None:
            raise HTTPException(422, "due_at must include a timezone")

    issue = db.query(QAIssue).filter_by(
        id=issue_id, org_id=org_id, workspace_id=workspace_id,
    ).with_for_update().first()
    if issue is None:
        raise HTTPException(404, "QA issue not found")
    if issue.status == "closed":
        raise HTTPException(409, "Closed QA issues cannot be reassigned or rescheduled")

    if "assigned_to_user_id" in changed_fields:
        assignee_id = body.assigned_to_user_id
        if assignee_id is not None:
            member = db.query(Membership).filter_by(
                org_id=org_id, user_id=assignee_id,
            ).first()
            active_user = get_user_by_id(db, assignee_id)
            grant = db.query(WorkspaceGrant).filter_by(
                org_id=org_id, workspace_id=workspace_id,
                user_id=assignee_id, revoked_at=None,
            ).first()
            if member is None or active_user is None or grant is None:
                raise HTTPException(404, "Assignee does not have active access to this workspace")
        issue.assigned_to_user_id = assignee_id

    if "due_at" in changed_fields:
        issue.due_at = _utc(body.due_at) if body.due_at is not None else None

    issue.updated_at = datetime.now(timezone.utc)
    record_event(
        db, org_id, p.user.id, "qa_issue.ownership_updated", "qa_issue",
        issue.id, workspace_id,
        {
            "assigned_to_user_id": issue.assigned_to_user_id,
            "due_at": issue.due_at.isoformat() if issue.due_at else None,
            "assignment_changed": "assigned_to_user_id" in changed_fields,
            "due_date_changed": "due_at" in changed_fields,
        },
    )
    db.commit()
    db.refresh(issue)
    return issue


@router.patch("/issues/{issue_id}/transition", response_model=QAIssueOut)
def transition_qa_issue(
    org_id: str,
    issue_id: str,
    body: QAIssueTransition,
    workspace_id: str = Query(min_length=1),
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    _authorize(org_id, workspace_id, p, db, write=True)
    issue = db.query(QAIssue).filter_by(
        id=issue_id, org_id=org_id, workspace_id=workspace_id,
    ).with_for_update().first()
    if issue is None:
        raise HTTPException(404, "QA issue not found")

    previous = issue.status
    if body.status not in TRANSITIONS.get(previous, set()):
        raise HTTPException(409, f"Invalid QA issue transition: {previous} -> {body.status}")

    evaluation = None
    if body.status == "closed":
        if previous != "retest":
            raise HTTPException(409, "A QA issue must complete the retest stage before closure")
        if not body.retest_evaluation_run_id:
            raise HTTPException(422, "A passing task-linked evaluation run is required to close this issue")
        evaluation = db.query(EvaluationRun).filter_by(
            id=body.retest_evaluation_run_id,
            org_id=org_id,
            workspace_id=workspace_id,
        ).first()
        if evaluation is None:
            raise HTTPException(404, "Retest evaluation not found in this workspace")
        if evaluation.task_id != issue.task_id:
            raise HTTPException(409, "Retest evaluation must reference the QA issue's task")
        if not evaluation.passed:
            raise HTTPException(409, "A failed evaluation cannot close a QA issue")
        if issue.fixed_at is None or _utc(evaluation.created_at) <= _utc(issue.fixed_at):
            raise HTTPException(409, "Retest evaluation must be created after the issue was marked fixed")
        passed_verification_exists = db.query(RedTeamFindingVerification.id).filter(
            RedTeamFindingVerification.org_id == RedTeamFinding.org_id,
            RedTeamFindingVerification.workspace_id == RedTeamFinding.workspace_id,
            RedTeamFindingVerification.finding_id == RedTeamFinding.id,
            RedTeamFindingVerification.outcome == "passed",
        ).exists()
        unresolved_red_team_blocker = db.query(RedTeamFinding.id).filter(
            RedTeamFinding.org_id == org_id,
            RedTeamFinding.workspace_id == workspace_id,
            RedTeamFinding.qa_issue_id == issue.id,
            RedTeamFinding.severity.in_({"critical", "high"}),
        ).filter(
            (RedTeamFinding.status != "remediated") | (~passed_verification_exists)
        ).first()
        if unresolved_red_team_blocker is not None:
            raise HTTPException(
                409,
                "Linked critical/high Red Team findings require an independently verified remediation before QA issue closure",
            )
    elif previous == "retest" and body.status == "in_progress" and body.retest_evaluation_run_id:
        evaluation = db.query(EvaluationRun).filter_by(
            id=body.retest_evaluation_run_id,
            org_id=org_id,
            workspace_id=workspace_id,
        ).first()
        if evaluation is None:
            raise HTTPException(404, "Retest evaluation not found in this workspace")
        if evaluation.task_id != issue.task_id:
            raise HTTPException(409, "Retest evaluation must reference the QA issue's task")
        if evaluation.passed:
            raise HTTPException(409, "A passing retest should close the issue, not reopen it")
        if issue.fixed_at is None or _utc(evaluation.created_at) < _utc(issue.fixed_at):
            raise HTTPException(409, "Retest evaluation must be created after the issue was marked fixed")
    elif body.retest_evaluation_run_id is not None:
        raise HTTPException(422, "Retest evaluation can only be attached during closure or failed-retest rework")

    # Check evidence provenance before timestamp ordering. A self-reported
    # evaluation must never be treated as a valid closure candidate, and the
    # caller receives the actionable attestation requirement even when that
    # evaluation also predates the fixed transition.
    if (
        body.status == "closed"
        and issue.severity in {"blocker", "critical"}
        and evaluation.evidence_trust != "trusted_runner"
    ):
        raise HTTPException(
            409,
            "Blocker and critical QA issues require independently attested runner evidence before closure",
        )

    safe_note = _safe_text(body.note)
    now = datetime.now(timezone.utc)
    issue.status = body.status
    issue.updated_at = now
    if body.status == "fixed":
        issue.fixed_at = now
    elif body.status == "in_progress" and previous == "retest":
        issue.fixed_at = None
    if body.status == "closed":
        issue.retest_evaluation_run_id = evaluation.id
        issue.retest_evidence_trust = evaluation.evidence_trust
        issue.closed_at = now
        issue.closed_by_user_id = p.user.id

    record_event(
        db, org_id, p.user.id, "qa_issue.status_changed", "qa_issue",
        issue.id, workspace_id,
        {"from_status": previous, "to_status": issue.status,
         "retest_evaluation_run_id": evaluation.id if evaluation else None,
         "retest_evidence_trust": evaluation.evidence_trust if evaluation else None,
         "note": safe_note},
    )
    db.commit()
    db.refresh(issue)
    return issue


@router.get("/issues/{issue_id}/history", response_model=list[QAIssueHistoryOut])
def list_qa_issue_history(
    org_id: str,
    issue_id: str,
    workspace_id: str = Query(min_length=1),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    _authorize(org_id, workspace_id, p, db, write=False)
    issue = db.query(QAIssue.id).filter_by(
        id=issue_id, org_id=org_id, workspace_id=workspace_id,
    ).first()
    if issue is None:
        raise HTTPException(404, "QA issue not found")
    events = (
        db.query(AuditEvent)
        .filter_by(
            org_id=org_id,
            workspace_id=workspace_id,
            resource_type="qa_issue",
            resource_id=issue_id,
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit)
        .all()
    )
    return list(reversed(events))
