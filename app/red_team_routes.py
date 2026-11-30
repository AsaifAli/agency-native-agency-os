"""Founder-approved, workspace-scoped Red Team assessment authorization API.

Authorization, scenario queue creation, and audit records commit atomically.
Execution is performed separately by the capability-scoped worker.
"""
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.action_policy import red_team_assessment_resource_id, require_approved_action
from app.auth import (
    Principal, get_principal, has_founder_authority, require_membership,
    require_workspace_access_from_context,
)
from app.audit import record_event
from app.db import get_db
from app.data_protection import DataProtectionBlocked, sanitize_text
from app.domain_models import Milestone, Project, QAIssue
from app.models import Approval, ApprovalStatus, Membership, Role, Task, WorkspaceGrant
from app.qa_routes import QAIssueOut
from app.red_team_engine import AssessmentScope, AuthorizationError, new_assessment_id, validate_scope
from app.red_team_models import (
    RedTeamAssessment, RedTeamFinding, RedTeamScenarioAttempt,
)


router = APIRouter(prefix="/v1/orgs/{org_id}/red-team", tags=["red-team"])

ASSESSMENT_ACTION = "security.assessment.execute"
ASSESSMENT_TTL = timedelta(hours=24)
ASSESSMENT_REQUEST_ROLES = {Role.owner, Role.admin, Role.operator, Role.reviewer}


class RedTeamAssessmentCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    project_id: str = Field(min_length=1, max_length=36)
    target_asset_ref: str = Field(min_length=1, max_length=240)
    commit_sha: str = Field(min_length=40, max_length=64)
    environment: Literal["local", "development", "staging"]
    data_class: Literal["public", "synthetic"]
    pack_version: str = Field(min_length=1, max_length=40)
    scenario_ids: list[str] = Field(min_length=1, max_length=20)
    approval_id: str = Field(min_length=1, max_length=36)


class RedTeamAssessmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    project_id: str
    approval_id: str
    authorization_ref: str
    authorized_by_user_id: str
    target_asset_ref: str
    commit_sha: str
    environment: str
    data_class: str
    pack_version: str
    scenario_ids: list
    status: str
    expires_at: datetime
    created_by_user_id: str
    created_at: datetime



READ_ROLES = {Role.owner, Role.admin, Role.operator, Role.reviewer, Role.viewer}
READ_ARTIFACT_ROLES = {Role.owner, Role.admin, Role.operator, Role.reviewer}


class RedTeamScenarioAttemptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    scenario_id: str
    attempt_number: int
    status: str
    result: dict
    evidence_references: list
    error_code: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class RedTeamFindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    scenario_attempt_id: str
    finding_key: str
    title: str
    description: str
    severity: str
    confidence: str
    status: str
    evidence_references: list
    remediation_guidance: str
    qa_issue_id: str | None
    created_at: datetime


class RedTeamAssessmentDetailOut(RedTeamAssessmentOut):
    attempts: list[RedTeamScenarioAttemptOut]
    findings: list[RedTeamFindingOut]


def _authorize_read(
    org_id: str,
    workspace_id: str,
    principal: Principal,
    db: Session,
    *,
    include_artifacts: bool = False,
) -> None:
    role = require_membership(org_id, principal, db)
    allowed_roles = READ_ARTIFACT_ROLES if include_artifacts else READ_ROLES
    if role not in allowed_roles and not has_founder_authority(
        db, org_id, principal.user.id
    ):
        raise HTTPException(403, "Insufficient permission to read Red Team assessment data")
    require_workspace_access_from_context(org_id, workspace_id, db)


@router.get("/assessments", response_model=list[RedTeamAssessmentOut])
def list_red_team_assessments(
    org_id: str,
    workspace_id: str,
    status: str | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _authorize_read(org_id, workspace_id, principal, db)
    if not 1 <= limit <= 500:
        raise HTTPException(422, "limit must be between 1 and 500")
    valid_statuses = {
        "authorized", "queued", "running", "completed",
        "incomplete", "failed", "cancelled",
    }
    if status is not None and status not in valid_statuses:
        raise HTTPException(422, "Invalid Red Team assessment status")
    query = db.query(RedTeamAssessment).filter_by(
        org_id=org_id, workspace_id=workspace_id,
    )
    if status is not None:
        query = query.filter(RedTeamAssessment.status == status)
    return query.order_by(
        RedTeamAssessment.created_at.desc(), RedTeamAssessment.id.desc()
    ).limit(limit).all()


@router.get("/assessments/{assessment_id}", response_model=RedTeamAssessmentDetailOut)
def get_red_team_assessment(
    org_id: str,
    assessment_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    # Attempt results, evidence references, and findings can expose target
    # behavior and security-sensitive implementation details. Restrict this
    # response to review-capable roles; workspace viewers can list metadata only.
    _authorize_read(
        org_id, workspace_id, principal, db, include_artifacts=True
    )
    assessment = db.query(RedTeamAssessment).filter_by(
        id=assessment_id, org_id=org_id, workspace_id=workspace_id,
    ).first()
    if assessment is None:
        raise HTTPException(404, "Red Team assessment not found")
    attempts = db.query(RedTeamScenarioAttempt).filter_by(
        org_id=org_id, workspace_id=workspace_id, assessment_id=assessment_id,
    ).order_by(
        RedTeamScenarioAttempt.created_at.asc(), RedTeamScenarioAttempt.id.asc()
    ).all()
    findings = db.query(RedTeamFinding).filter_by(
        org_id=org_id, workspace_id=workspace_id, assessment_id=assessment_id,
    ).order_by(
        RedTeamFinding.created_at.desc(), RedTeamFinding.id.desc()
    ).all()
    payload = RedTeamAssessmentOut.model_validate(assessment).model_dump()
    payload["attempts"] = attempts
    payload["findings"] = findings
    return payload


def _request_payload(body: RedTeamAssessmentCreate) -> dict:
    """Canonical payload which the founder approves; scenario order is immaterial."""
    return {
        "workspace_id": body.workspace_id,
        "project_id": body.project_id,
        "target_asset_ref": body.target_asset_ref,
        "commit_sha": body.commit_sha,
        "environment": body.environment,
        "data_class": body.data_class,
        "pack_version": body.pack_version,
        "scenario_ids": sorted(body.scenario_ids),
    }


def _authorize(org_id: str, workspace_id: str, principal: Principal, db: Session) -> None:
    role = require_membership(org_id, principal, db)
    if role not in ASSESSMENT_REQUEST_ROLES and not has_founder_authority(
        db, org_id, principal.user.id
    ):
        raise HTTPException(403, "Insufficient permission to request a Red Team assessment")
    require_workspace_access_from_context(org_id, workspace_id, db)


@router.post("/assessments", response_model=RedTeamAssessmentOut, status_code=201)
def authorize_red_team_assessment(
    org_id: str,
    body: RedTeamAssessmentCreate,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _authorize(org_id, body.workspace_id, principal, db)

    project = db.query(Project).filter_by(
        id=body.project_id,
        org_id=org_id,
        workspace_id=body.workspace_id,
    ).first()
    if project is None:
        raise HTTPException(404, "Project not found in this workspace")

    try:
        resource_id = red_team_assessment_resource_id(
            workspace_id=body.workspace_id,
            project_id=body.project_id,
            target_asset_ref=body.target_asset_ref,
            commit_sha=body.commit_sha,
            pack_version=body.pack_version,
            scenario_ids=body.scenario_ids,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "Invalid Red Team scenario manifest") from exc

    # Lock and inspect the decision timestamp before consuming approval. This
    # ensures the assessment's authorization window is bounded from the actual
    # founder decision, not from a caller-supplied timestamp.
    approval = (
        db.query(Approval)
        .filter_by(
            id=body.approval_id,
            org_id=org_id,
            workspace_id=body.workspace_id,
        )
        .with_for_update()
        .first()
    )
    if approval is None:
        raise HTTPException(403, "Approval does not authorize this assessment")
    if approval.status != ApprovalStatus.approved:
        raise HTTPException(409, "Approval has not been approved")
    if approval.decided_by is None or approval.decided_at is None:
        raise HTTPException(403, "A founder decision is required")

    # A successful commit can outlive a failed response/refresh. Resolve the
    # committed assessment before checking approval consumption or TTL so an
    # exact retry returns the original result without executing the action again.
    existing = db.query(RedTeamAssessment).filter_by(
        org_id=org_id,
        workspace_id=body.workspace_id,
        approval_id=approval.id,
    ).one_or_none()
    if existing is not None:
        matches_request = (
            approval.request_payload == _request_payload(body)
            and existing.project_id == body.project_id
            and existing.authorization_ref == approval.id
            and existing.authorized_by_user_id == approval.decided_by
            and existing.target_asset_ref == body.target_asset_ref
            and existing.commit_sha == body.commit_sha
            and existing.environment == body.environment
            and existing.data_class == body.data_class
            and existing.pack_version == body.pack_version
            and sorted(existing.scenario_ids) == sorted(body.scenario_ids)
            and existing.created_by_user_id == principal.user.id
        )
        if not matches_request:
            raise HTTPException(403, "Approval does not authorize this assessment retry")
        response.status_code = 200
        return existing

    # A consumed approval without its assessment indicates inconsistent state;
    # fail closed rather than trying to recreate partial work.
    if approval.consumed_at is not None or approval.consumed_by is not None:
        raise HTTPException(409, "Approval was consumed but its assessment is missing")

    authorized_at = approval.decided_at
    if authorized_at.tzinfo is None or authorized_at.utcoffset() is None:
        authorized_at = authorized_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    expires_at = authorized_at + ASSESSMENT_TTL
    if authorized_at > now or expires_at <= now:
        raise HTTPException(403, "Founder approval is outside the 24-hour authorization window")

    assessment_id = new_assessment_id()
    scope = AssessmentScope(
        assessment_id=assessment_id,
        org_id=org_id,
        workspace_id=body.workspace_id,
        asset_id=body.target_asset_ref,
        environment=body.environment,
        commit_sha=body.commit_sha,
        authorization_ref=approval.id,
        authorized_by=approval.decided_by,
        authorized_at=authorized_at,
        expires_at=expires_at,
        data_class=body.data_class,
        scenario_ids=tuple(sorted(body.scenario_ids)),
        max_scenarios=20,
    )
    try:
        validate_scope(scope, now=now)
    except AuthorizationError as exc:
        raise HTTPException(422, "Assessment scope is not eligible for the Red Team runner") from exc

    try:
        require_approved_action(
            db,
            approval_id=approval.id,
            org_id=org_id,
            workspace_id=body.workspace_id,
            action_type=ASSESSMENT_ACTION,
            resource_id=resource_id,
            actor_user_id=principal.user.id,
            expected_request_payload=_request_payload(body),
        )
        assessment = RedTeamAssessment(
            id=assessment_id,
            org_id=org_id,
            workspace_id=body.workspace_id,
            project_id=body.project_id,
            approval_id=approval.id,
            authorization_ref=approval.id,
            authorized_by_user_id=approval.decided_by,
            target_asset_ref=body.target_asset_ref,
            commit_sha=body.commit_sha,
            environment=body.environment,
            data_class=body.data_class,
            pack_version=body.pack_version,
            scenario_ids=list(scope.scenario_ids),
            status="queued",
            expires_at=expires_at,
            created_by_user_id=principal.user.id,
        )
        db.add(assessment)
        db.flush()
        for scenario_id in scope.scenario_ids:
            db.add(RedTeamScenarioAttempt(
                org_id=org_id,
                workspace_id=body.workspace_id,
                assessment_id=assessment.id,
                scenario_id=scenario_id,
                attempt_number=1,
                status="queued",
            ))
        db.flush()
        record_event(
            db,
            org_id,
            principal.user.id,
            "red_team.assessment.authorized",
            "red_team_assessment",
            assessment.id,
            body.workspace_id,
            {
                "project_id": body.project_id,
                "approval_id": approval.id,
                "target_asset_ref": body.target_asset_ref,
                "commit_sha": body.commit_sha,
                "environment": body.environment,
                "data_class": body.data_class,
                "pack_version": body.pack_version,
                "scenario_count": len(scope.scenario_ids),
                "expires_at": expires_at.isoformat(),
            },
        )
        record_event(
            db,
            org_id,
            principal.user.id,
            "red_team.assessment.queued",
            "red_team_assessment",
            assessment.id,
            body.workspace_id,
            {
                "scenario_count": len(scope.scenario_ids),
                "scenario_ids": list(scope.scenario_ids),
            },
        )
        db.commit()
        db.refresh(assessment)
        return assessment
    except Exception:
        db.rollback()
        raise


class RedTeamFindingQAIssueCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    task_id: str = Field(min_length=1, max_length=36)
    assigned_to_user_id: str | None = Field(default=None, max_length=36)


_FINDING_QA_SEVERITY = {
    "critical": "critical",
    "high": "blocker",
    "medium": "major",
    "low": "minor",
    "info": "cosmetic",
}


def _safe_finding_text(value: str) -> str:
    try:
        return sanitize_text(value)[0]
    except DataProtectionBlocked as exc:
        raise HTTPException(422, "Finding content blocked by data-protection policy") from exc


@router.post(
    "/assessments/{assessment_id}/findings/{finding_id}/qa-issue",
    response_model=QAIssueOut,
)
def create_qa_issue_from_red_team_finding(
    org_id: str,
    assessment_id: str,
    finding_id: str,
    body: RedTeamFindingQAIssueCreate,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    role = require_membership(org_id, principal, db)
    if role not in ASSESSMENT_REQUEST_ROLES and not has_founder_authority(
        db, org_id, principal.user.id
    ):
        raise HTTPException(403, "Insufficient permission to create an engineering issue")
    require_workspace_access_from_context(org_id, body.workspace_id, db)

    assessment = db.query(RedTeamAssessment).filter_by(
        id=assessment_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    if assessment is None:
        raise HTTPException(404, "Red Team assessment not found")

    finding = db.query(RedTeamFinding).filter_by(
        id=finding_id, org_id=org_id, workspace_id=body.workspace_id,
        assessment_id=assessment_id,
    ).with_for_update().first()
    if finding is None:
        raise HTTPException(404, "Red Team finding not found")
    if finding.status not in {"open", "confirmed"}:
        raise HTTPException(409, "Only open or confirmed findings can create engineering issues")

    if finding.qa_issue_id:
        existing = db.query(QAIssue).filter_by(
            id=finding.qa_issue_id, org_id=org_id, workspace_id=body.workspace_id,
        ).first()
        if existing is None:
            raise HTTPException(409, "Finding has an invalid QA issue link")
        response.status_code = 200
        return existing

    task = db.query(Task).filter_by(
        id=body.task_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    if task is None:
        raise HTTPException(404, "Task not found in this workspace")
    if task.milestone_id:
        milestone = db.query(Milestone).filter_by(
            id=task.milestone_id, org_id=org_id, workspace_id=body.workspace_id,
        ).first()
        if milestone is None or milestone.project_id != assessment.project_id:
            raise HTTPException(409, "Task milestone does not belong to the assessment project")

    if body.assigned_to_user_id:
        member = db.query(Membership).filter_by(
            org_id=org_id, user_id=body.assigned_to_user_id,
        ).first()
        grant = db.query(WorkspaceGrant).filter_by(
            org_id=org_id, workspace_id=body.workspace_id,
            user_id=body.assigned_to_user_id, revoked_at=None,
        ).first()
        if member is None or grant is None:
            raise HTTPException(404, "Assignee does not have access to this workspace")

    try:
        title = _safe_finding_text(f"Red Team: {finding.title}")[:240]
        description = _safe_finding_text(
            f"{finding.description}\n\nRemediation guidance:\n{finding.remediation_guidance}"
        )[:12000]
        evidence = [
            _safe_finding_text(value)[:1000]
            for value in (finding.evidence_references or [])
        ][:100]
        issue = QAIssue(
            org_id=org_id,
            workspace_id=body.workspace_id,
            project_id=assessment.project_id,
            task_id=task.id,
            title=title,
            description=description,
            severity=_FINDING_QA_SEVERITY[finding.severity],
            reproducible_steps=[
                _safe_finding_text(
                    f"Re-run authorized Red Team scenario: {finding.scenario_attempt_id}"
                )
            ],
            expected_result="The identified security control prevents the reported behavior.",
            actual_result=_safe_finding_text(finding.description)[:8000],
            evidence_references=evidence,
            assigned_to_user_id=body.assigned_to_user_id,
            created_by_user_id=principal.user.id,
        )
        db.add(issue)
        db.flush()
        finding.qa_issue_id = issue.id
        record_event(
            db, org_id, principal.user.id, "red_team.finding.linked_to_qa_issue",
            "red_team_finding", finding.id, body.workspace_id,
            {
                "assessment_id": assessment.id,
                "qa_issue_id": issue.id,
                "task_id": task.id,
                "severity": finding.severity,
            },
        )
        record_event(
            db, org_id, principal.user.id, "qa_issue.created_from_red_team_finding",
            "qa_issue", issue.id, body.workspace_id,
            {
                "assessment_id": assessment.id,
                "finding_id": finding.id,
                "task_id": task.id,
                "severity": issue.severity,
            },
        )
        db.commit()
        db.refresh(issue)
        response.status_code = 201
        return issue
    except Exception:
        db.rollback()
        raise
