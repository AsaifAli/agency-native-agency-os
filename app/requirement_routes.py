"""Workspace-scoped requirement registry and Delivery traceability APIs.

Requirement revisions are append-only. Task, QA and evaluation links are
references only; they do not establish verification or release approval.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import (
    Principal, get_principal, has_founder_authority, require_membership,
    require_role, require_workspace_access_from_context,
)
from app.audit import record_event
from app.data_protection import DataProtectionBlocked, sanitize_text
from app.db import get_db
from app.domain_models import (
    Milestone, Project, ProjectRequirement, ProjectRequirementRevision,
    QAIssue, RequirementTaskLink, RequirementQAIssueLink,
    RequirementEvaluationLink,
)
from app.models import AuditEvent, EvaluationRun, Role, Task

router = APIRouter(prefix="/v1/orgs/{org_id}", tags=["requirement-traceability"])
WRITERS = {Role.owner, Role.admin, Role.operator}


class RequirementCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    requirement_key: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    title: str = Field(min_length=3, max_length=240)
    description: str = Field(default="", max_length=12000)
    priority: str = Field(default="normal", pattern="^(low|normal|high|critical)$")
    category: str = Field(default="functional", min_length=2, max_length=80)
    acceptance_criteria: list[str] = Field(min_length=1, max_length=50)
    change_reason: str = Field(default="Initial requirement creation", min_length=3, max_length=2000)


class RequirementRevisionCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    title: str = Field(min_length=3, max_length=240)
    description: str = Field(default="", max_length=12000)
    priority: str = Field(default="normal", pattern="^(low|normal|high|critical)$")
    category: str = Field(default="functional", min_length=2, max_length=80)
    acceptance_criteria: list[str] = Field(min_length=1, max_length=50)
    change_reason: str = Field(min_length=3, max_length=2000)


class RequirementTaskLinkCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    task_id: str = Field(min_length=1, max_length=36)


class RequirementQAIssueLinkCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    qa_issue_id: str = Field(min_length=1, max_length=36)


class RequirementEvaluationLinkCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    evaluation_run_id: str = Field(min_length=1, max_length=36)


def _authorize(org_id: str, workspace_id: str, p: Principal, db: Session, *, write: bool) -> None:
    role = require_membership(org_id, p, db)
    if write and role not in WRITERS and not has_founder_authority(db, org_id, p.user.id):
        require_role(role, WRITERS)
    require_workspace_access_from_context(org_id, workspace_id, db)


def _safe(value: str) -> str:
    try:
        cleaned, _ = sanitize_text(value)
        if not cleaned.strip():
            raise HTTPException(422, "Requirement text must not be empty")
        return cleaned
    except DataProtectionBlocked as exc:
        raise HTTPException(422, "Requirement content blocked by data-protection policy") from exc


def _safe_criteria(values: list[str]) -> list[str]:
    if not values:
        raise HTTPException(422, "At least one acceptance criterion is required")
    return [_safe(value) for value in values]


def _event(db: Session, org_id: str, actor_id: str, event_type: str,
           resource_type: str, resource_id: str, workspace_id: str, payload: dict) -> None:
    record_event(db, org_id, actor_id, event_type, resource_type, resource_id, workspace_id, payload)


def _project(db: Session, org_id: str, workspace_id: str, project_id: str) -> Project:
    item = db.query(Project).filter_by(
        id=project_id, org_id=org_id, workspace_id=workspace_id,
    ).first()
    if item is None:
        raise HTTPException(404, "Project not found in this workspace")
    return item


def _requirement(db: Session, org_id: str, workspace_id: str, requirement_id: str, *, lock: bool = False) -> ProjectRequirement:
    query = db.query(ProjectRequirement).filter_by(
        id=requirement_id, org_id=org_id, workspace_id=workspace_id,
    )
    if lock:
        query = query.with_for_update()
    item = query.first()
    if item is None:
        raise HTTPException(404, "Requirement not found in this workspace")
    return item


def _commit_or_conflict(db: Session, message: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, message) from exc


@router.post("/projects/{project_id}/requirements", status_code=201)
def create_requirement(
    org_id: str, project_id: str, body: RequirementCreate,
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    _authorize(org_id, body.workspace_id, p, db, write=True)
    project = _project(db, org_id, body.workspace_id, project_id)
    requirement = ProjectRequirement(
        org_id=org_id, workspace_id=body.workspace_id, project_id=project.id,
        requirement_key=_safe(body.requirement_key), current_revision=1,
        status="draft", created_by_user_id=p.user.id,
    )
    db.add(requirement)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Requirement key already exists in this project") from exc
    revision = ProjectRequirementRevision(
        org_id=org_id, workspace_id=body.workspace_id, project_id=project.id,
        requirement_id=requirement.id, revision_number=1,
        title=_safe(body.title), description=_safe(body.description) if body.description else "",
        priority=body.priority, category=_safe(body.category),
        acceptance_criteria=_safe_criteria(body.acceptance_criteria),
        change_reason=_safe(body.change_reason), created_by_user_id=p.user.id,
    )
    db.add(revision)
    _event(db, org_id, p.user.id, "requirement.created", "project_requirement",
           requirement.id, body.workspace_id,
           {"project_id": project.id, "requirement_key": requirement.requirement_key, "revision_number": 1})
    _commit_or_conflict(db, "Requirement key already exists in this project")
    db.refresh(requirement)
    db.refresh(revision)
    return {"requirement": requirement, "current_revision": revision}


@router.get("/projects/{project_id}/requirements")
def list_requirements(
    org_id: str, project_id: str,
    workspace_id: str = Query(min_length=1, max_length=36),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    _authorize(org_id, workspace_id, p, db, write=False)
    _project(db, org_id, workspace_id, project_id)
    requirements = (db.query(ProjectRequirement).filter_by(
        org_id=org_id, workspace_id=workspace_id, project_id=project_id,
    ).order_by(ProjectRequirement.requirement_key.asc()).limit(limit).all())
    if not requirements:
        return []
    ids = [item.id for item in requirements]
    revisions = db.query(ProjectRequirementRevision).join(
        ProjectRequirement,
        (ProjectRequirement.id == ProjectRequirementRevision.requirement_id)
        & (ProjectRequirement.org_id == ProjectRequirementRevision.org_id)
        & (ProjectRequirement.workspace_id == ProjectRequirementRevision.workspace_id),
    ).filter(
        ProjectRequirement.org_id == org_id,
        ProjectRequirement.workspace_id == workspace_id,
        ProjectRequirement.id.in_(ids),
        ProjectRequirementRevision.revision_number == ProjectRequirement.current_revision,
    ).all()
    current = {item.requirement_id: item for item in revisions}
    return [{"requirement": item, "current_revision": current.get(item.id)} for item in requirements]


@router.get("/requirements/{requirement_id}")
def get_requirement(
    org_id: str, requirement_id: str,
    workspace_id: str = Query(min_length=1, max_length=36),
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    _authorize(org_id, workspace_id, p, db, write=False)
    requirement = _requirement(db, org_id, workspace_id, requirement_id)
    revisions = (db.query(ProjectRequirementRevision).filter_by(
        org_id=org_id, workspace_id=workspace_id, requirement_id=requirement.id,
    ).order_by(ProjectRequirementRevision.revision_number.desc()).all())
    current = next((r for r in revisions if r.revision_number == requirement.current_revision), None)
    return {"requirement": requirement, "current_revision": current, "revisions": revisions}


@router.post("/requirements/{requirement_id}/revisions", status_code=201)
def create_requirement_revision(
    org_id: str, requirement_id: str, body: RequirementRevisionCreate,
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    _authorize(org_id, body.workspace_id, p, db, write=True)
    requirement = _requirement(db, org_id, body.workspace_id, requirement_id, lock=True)
    if requirement.status == "waived":
        raise HTTPException(409, "A waived requirement cannot be revised")
    next_number = requirement.current_revision + 1
    revision = ProjectRequirementRevision(
        org_id=org_id, workspace_id=body.workspace_id, project_id=requirement.project_id,
        requirement_id=requirement.id, revision_number=next_number,
        title=_safe(body.title), description=_safe(body.description) if body.description else "",
        priority=body.priority, category=_safe(body.category),
        acceptance_criteria=_safe_criteria(body.acceptance_criteria),
        change_reason=_safe(body.change_reason), created_by_user_id=p.user.id,
    )
    requirement.current_revision = next_number
    # A new normative revision returns the requirement to draft. It cannot
    # inherit an earlier revision's implementation or verification status.
    requirement.status = "draft"
    db.add(revision)
    _event(db, org_id, p.user.id, "requirement.revised", "project_requirement",
           requirement.id, body.workspace_id,
           {"project_id": requirement.project_id, "revision_number": next_number})
    _commit_or_conflict(db, "Requirement revision conflicted; reload and retry")
    db.refresh(requirement)
    db.refresh(revision)
    return {"requirement": requirement, "revision": revision}


@router.post("/requirements/{requirement_id}/tasks", status_code=201)
def link_requirement_task(
    org_id: str, requirement_id: str, body: RequirementTaskLinkCreate,
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    _authorize(org_id, body.workspace_id, p, db, write=True)
    requirement = _requirement(db, org_id, body.workspace_id, requirement_id)
    task = db.query(Task).filter_by(
        id=body.task_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    if task is None:
        raise HTTPException(404, "Task not found in this workspace")
    if not task.milestone_id:
        raise HTTPException(409, "Task must belong to a project milestone before it can be linked")
    milestone = db.query(Milestone).filter_by(
        id=task.milestone_id, org_id=org_id, workspace_id=body.workspace_id,
        project_id=requirement.project_id,
    ).first()
    if milestone is None:
        raise HTTPException(409, "Task milestone does not belong to the requirement project")
    link = RequirementTaskLink(
        org_id=org_id, workspace_id=body.workspace_id, project_id=requirement.project_id,
        requirement_id=requirement.id, milestone_id=milestone.id, task_id=task.id,
        created_by_user_id=p.user.id,
    )
    db.add(link)
    _event(db, org_id, p.user.id, "requirement.task_linked", "project_requirement",
           requirement.id, body.workspace_id, {"task_id": task.id})
    _commit_or_conflict(db, "Task is already linked to this requirement")
    db.refresh(link)
    return link


@router.delete("/requirements/{requirement_id}/tasks/{task_id}", status_code=204)
def unlink_requirement_task(
    org_id: str, requirement_id: str, task_id: str,
    workspace_id: str = Query(min_length=1, max_length=36),
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    _authorize(org_id, workspace_id, p, db, write=True)
    requirement = _requirement(db, org_id, workspace_id, requirement_id)
    link = db.query(RequirementTaskLink).filter_by(
        org_id=org_id, workspace_id=workspace_id,
        requirement_id=requirement.id, task_id=task_id,
    ).first()
    if link is None:
        raise HTTPException(404, "Requirement task link not found")
    # Evaluation links reference this edge. The FK prevents detaching a task
    # while evaluation references remain, preserving the traceability chain.
    _event(db, org_id, p.user.id, "requirement.task_unlinked", "project_requirement",
           requirement.id, workspace_id, {"task_id": task_id})
    db.delete(link)
    _commit_or_conflict(db, "Task link is referenced by evaluation history and cannot be removed")
    return None


@router.post("/requirements/{requirement_id}/qa-issues", status_code=201)
def link_requirement_qa_issue(
    org_id: str, requirement_id: str, body: RequirementQAIssueLinkCreate,
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    _authorize(org_id, body.workspace_id, p, db, write=True)
    requirement = _requirement(db, org_id, body.workspace_id, requirement_id)
    issue = db.query(QAIssue).filter_by(
        id=body.qa_issue_id, org_id=org_id, workspace_id=body.workspace_id,
        project_id=requirement.project_id,
    ).first()
    if issue is None:
        raise HTTPException(404, "QA issue not found in this requirement project")
    link = RequirementQAIssueLink(
        org_id=org_id, workspace_id=body.workspace_id, project_id=requirement.project_id,
        requirement_id=requirement.id, qa_issue_id=issue.id, created_by_user_id=p.user.id,
    )
    db.add(link)
    _event(db, org_id, p.user.id, "requirement.qa_issue_linked", "project_requirement",
           requirement.id, body.workspace_id, {"qa_issue_id": issue.id})
    _commit_or_conflict(db, "QA issue is already linked to this requirement")
    db.refresh(link)
    return link


@router.post("/requirements/{requirement_id}/evaluations", status_code=201)
def link_requirement_evaluation(
    org_id: str, requirement_id: str, body: RequirementEvaluationLinkCreate,
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    _authorize(org_id, body.workspace_id, p, db, write=True)
    requirement = _requirement(db, org_id, body.workspace_id, requirement_id)
    evaluation = db.query(EvaluationRun).filter_by(
        id=body.evaluation_run_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    if evaluation is None:
        raise HTTPException(404, "Evaluation run not found in this workspace")
    if not evaluation.task_id:
        raise HTTPException(409, "Evaluation run is not associated with a task")
    task_link = db.query(RequirementTaskLink).filter_by(
        org_id=org_id, workspace_id=body.workspace_id,
        requirement_id=requirement.id, task_id=evaluation.task_id,
    ).first()
    if task_link is None:
        raise HTTPException(409, "Evaluation task must already be linked to this requirement")
    link = RequirementEvaluationLink(
        org_id=org_id, workspace_id=body.workspace_id, project_id=requirement.project_id,
        requirement_id=requirement.id, task_id=evaluation.task_id,
        evaluation_run_id=evaluation.id, created_by_user_id=p.user.id,
    )
    db.add(link)
    _event(db, org_id, p.user.id, "requirement.evaluation_linked", "project_requirement",
           requirement.id, body.workspace_id,
           {"evaluation_run_id": evaluation.id, "task_id": evaluation.task_id,
            "evidence_trust": "reference_only"})
    _commit_or_conflict(db, "Evaluation run is already linked to this requirement")
    db.refresh(link)
    return link


@router.get("/requirements/{requirement_id}/traceability")
def get_requirement_traceability(
    org_id: str, requirement_id: str,
    workspace_id: str = Query(min_length=1, max_length=36),
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    _authorize(org_id, workspace_id, p, db, write=False)
    requirement = _requirement(db, org_id, workspace_id, requirement_id)
    tasks = db.query(RequirementTaskLink).filter_by(
        org_id=org_id, workspace_id=workspace_id, requirement_id=requirement.id,
    ).order_by(RequirementTaskLink.created_at.asc()).all()
    issues = db.query(RequirementQAIssueLink).filter_by(
        org_id=org_id, workspace_id=workspace_id, requirement_id=requirement.id,
    ).order_by(RequirementQAIssueLink.created_at.asc()).all()
    evaluations = db.query(RequirementEvaluationLink).filter_by(
        org_id=org_id, workspace_id=workspace_id, requirement_id=requirement.id,
    ).order_by(RequirementEvaluationLink.created_at.asc()).all()
    open_issue_count = db.query(QAIssue).join(
        RequirementQAIssueLink,
        (RequirementQAIssueLink.qa_issue_id == QAIssue.id)
        & (RequirementQAIssueLink.org_id == QAIssue.org_id)
        & (RequirementQAIssueLink.workspace_id == QAIssue.workspace_id),
    ).filter(
        RequirementQAIssueLink.org_id == org_id,
        RequirementQAIssueLink.workspace_id == workspace_id,
        RequirementQAIssueLink.requirement_id == requirement.id,
        QAIssue.status != "closed",
    ).count()
    return {
        "requirement_id": requirement.id,
        "revision_number": requirement.current_revision,
        "task_links": tasks,
        "qa_issue_links": issues,
        "evaluation_links": evaluations,
        "summary": {
            "implementation_linked": bool(tasks),
            "open_qa_issue_count": open_issue_count,
            "evaluation_linked": bool(evaluations),
            "verified": False,
            "verification_note": "Evaluation links are references only; no trusted runner attestation is implemented.",
        },
    }
