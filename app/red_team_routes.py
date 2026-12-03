"""Founder-approved, workspace-scoped Red Team assessment authorization API.

Authorization, scenario queue creation, and audit records commit atomically.
Execution is performed separately by the capability-scoped worker.
"""
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session, aliased

from app.action_policy import (
    red_team_assessment_resource_id, red_team_risk_acceptance_resource_id,
    red_team_release_resource_id, require_approved_action,
    approval_decider_is_active_founder,
)
from app.auth import (
    Principal, get_principal, has_founder_authority, require_membership,
    require_workspace_access_from_context,
)
from app.audit import record_event
from app.config import settings
from app.red_team_attestation import (
    red_team_attempt_attestation_context,
    trusted_runner_keys_from_json,
    verify_runner_attestation,
)
from app.db import get_db
from app.data_protection import DataProtectionBlocked, sanitize_text
from app.domain_models import Milestone, Project, QAIssue
from app.models import Approval, ApprovalStatus, Membership, Role, Task, WorkspaceGrant
from app.qa_routes import QAIssueOut
from app.red_team_engine import AssessmentScope, AuthorizationError, new_assessment_id, validate_scope
from app.red_team_models import (
    RedTeamAssessment, RedTeamFinding, RedTeamScenarioAttempt,
    RedTeamFindingRemediation, RedTeamFindingVerification,
    RedTeamFindingRiskAcceptance, RedTeamReleaseDecision, RedTeamEvidenceObject,
    RedTeamReportArtifact, RedTeamEvidenceOrphanCandidate,
    RedTeamEvidenceOrphanReview,
)
from app.red_team_release_policy import evaluate_attempt_blockers, evaluate_release_blockers
from app.red_team_reporting import build_red_team_report, sign_red_team_report


router = APIRouter(prefix="/v1/orgs/{org_id}/red-team", tags=["red-team"])

ASSESSMENT_ACTION = "security.assessment.execute"
ASSESSMENT_TTL = timedelta(hours=24)
ASSESSMENT_REQUEST_ROLES = {Role.owner, Role.admin, Role.operator, Role.reviewer}


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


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


class RedTeamEvidenceOrphanReviewCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    decision: Literal[
        "confirmed_orphan", "retain", "not_orphan", "needs_investigation",
    ]
    note: str = Field(min_length=1, max_length=500)
    idempotency_key: str = Field(min_length=1, max_length=128)


class RedTeamEvidenceOrphanReviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    candidate_id: str
    decision: str
    note: str
    idempotency_key: str
    reviewed_by_user_id: str
    created_at: datetime


class RedTeamEvidenceOrphanCandidateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    artifact_id: str
    object_version_token: str
    is_delete_marker: bool
    status: str
    first_seen_at: datetime
    last_seen_at: datetime
    observation_count: int
    resolved_at: datetime | None
    resolution_note: str | None
    created_at: datetime
    updated_at: datetime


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


class RedTeamFindingRemediationCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    remediation_commit_sha: str = Field(
        min_length=40, max_length=64,
        pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$",
    )
    summary: str = Field(min_length=1, max_length=4000)


class RedTeamFindingRemediationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    finding_id: str
    remediation_commit_sha: str
    summary: str
    submitted_by_user_id: str
    created_at: datetime


class RedTeamFindingVerificationCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    remediation_id: str = Field(min_length=1, max_length=36)
    assessment_id: str = Field(min_length=1, max_length=36)
    scenario_attempt_id: str = Field(min_length=1, max_length=36)


class RedTeamFindingVerificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    finding_id: str
    remediation_id: str
    assessment_id: str
    scenario_attempt_id: str
    verified_by_user_id: str
    outcome: str
    evidence_references: list
    created_at: datetime


class RedTeamRiskAcceptanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    finding_id: str
    assessment_id: str
    approval_id: str
    accepted_commit_sha: str
    rationale: str
    accepted_by_user_id: str
    founder_approver_user_id: str
    expires_at: datetime
    created_at: datetime


class RedTeamFindingLifecycleOut(BaseModel):
    finding_id: str
    status: str
    remediations: list[RedTeamFindingRemediationOut]
    verifications: list[RedTeamFindingVerificationOut]
    risk_acceptances: list[RedTeamRiskAcceptanceOut]


@router.get(
    "/findings/{finding_id}/lifecycle",
    response_model=RedTeamFindingLifecycleOut,
)
def get_red_team_finding_lifecycle(
    org_id: str,
    finding_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _authorize_read(
        org_id, workspace_id, principal, db, include_artifacts=True,
    )
    finding = db.query(RedTeamFinding).filter_by(
        id=finding_id, org_id=org_id, workspace_id=workspace_id,
    ).first()
    if finding is None:
        raise HTTPException(404, "Red Team finding not found")
    remediations = db.query(RedTeamFindingRemediation).filter_by(
        org_id=org_id, workspace_id=workspace_id, finding_id=finding.id,
    ).order_by(
        RedTeamFindingRemediation.created_at.asc(),
        RedTeamFindingRemediation.id.asc(),
    ).all()
    verifications = db.query(RedTeamFindingVerification).filter_by(
        org_id=org_id, workspace_id=workspace_id, finding_id=finding.id,
    ).order_by(
        RedTeamFindingVerification.created_at.asc(),
        RedTeamFindingVerification.id.asc(),
    ).all()
    risk_acceptances = db.query(RedTeamFindingRiskAcceptance).filter_by(
        org_id=org_id, workspace_id=workspace_id, finding_id=finding.id,
    ).order_by(
        RedTeamFindingRiskAcceptance.created_at.asc(),
        RedTeamFindingRiskAcceptance.id.asc(),
    ).all()
    return {
        "finding_id": finding.id,
        "status": finding.status,
        "remediations": remediations,
        "verifications": verifications,
        "risk_acceptances": risk_acceptances,
    }


@router.post(
    "/findings/{finding_id}/remediations",
    response_model=RedTeamFindingRemediationOut,
    status_code=201,
)
def submit_red_team_finding_remediation(
    org_id: str,
    finding_id: str,
    body: RedTeamFindingRemediationCreate,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    role = require_membership(org_id, principal, db)
    if role not in {Role.owner, Role.admin, Role.operator} and not has_founder_authority(
        db, org_id, principal.user.id
    ):
        raise HTTPException(403, "Insufficient permission to submit a remediation")
    require_workspace_access_from_context(org_id, body.workspace_id, db)

    finding = db.query(RedTeamFinding).filter_by(
        id=finding_id, org_id=org_id, workspace_id=body.workspace_id,
    ).with_for_update().first()
    if finding is None:
        raise HTTPException(404, "Red Team finding not found")
    original_assessment = db.query(RedTeamAssessment).filter_by(
        id=finding.assessment_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    if original_assessment is None:
        raise HTTPException(409, "Finding has no valid source assessment")
    if body.remediation_commit_sha == original_assessment.commit_sha:
        raise HTTPException(409, "Remediation must reference a different commit")

    summary = _safe_finding_text(body.summary).strip()
    if not summary or len(summary) > 4000:
        raise HTTPException(422, "Remediation summary is invalid after data protection")

    existing = db.query(RedTeamFindingRemediation).filter_by(
        org_id=org_id,
        workspace_id=body.workspace_id,
        finding_id=finding_id,
        remediation_commit_sha=body.remediation_commit_sha,
    ).first()
    if existing is not None:
        if (
            existing.submitted_by_user_id == principal.user.id
            and existing.summary == summary
        ):
            response.status_code = 200
            return existing
        raise HTTPException(409, "A remediation for this commit is already recorded")

    if finding.status not in {"open", "confirmed"}:
        raise HTTPException(409, "Only open or confirmed findings can accept remediation")

    remediation = RedTeamFindingRemediation(
        org_id=org_id,
        workspace_id=body.workspace_id,
        finding_id=finding.id,
        remediation_commit_sha=body.remediation_commit_sha,
        summary=summary,
        submitted_by_user_id=principal.user.id,
    )
    try:
        db.add(remediation)
        db.flush()
        record_event(
            db, org_id, principal.user.id,
            "red_team.finding.remediation_submitted",
            "red_team_finding", finding.id, body.workspace_id,
            {
                "remediation_id": remediation.id,
                "remediation_commit_sha": remediation.remediation_commit_sha,
            },
        )
        db.commit()
        db.refresh(remediation)
        return remediation
    except Exception:
        db.rollback()
        raise


@router.post(
    "/findings/{finding_id}/verifications",
    response_model=RedTeamFindingVerificationOut,
    status_code=201,
)
def verify_red_team_finding_remediation(
    org_id: str,
    finding_id: str,
    body: RedTeamFindingVerificationCreate,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    role = require_membership(org_id, principal, db)
    if role not in {Role.owner, Role.admin, Role.reviewer} and not has_founder_authority(
        db, org_id, principal.user.id
    ):
        raise HTTPException(403, "Independent reviewer permission is required")
    require_workspace_access_from_context(org_id, body.workspace_id, db)

    finding = db.query(RedTeamFinding).filter_by(
        id=finding_id, org_id=org_id, workspace_id=body.workspace_id,
    ).with_for_update().first()
    if finding is None:
        raise HTTPException(404, "Red Team finding not found")
    remediation = db.query(RedTeamFindingRemediation).filter_by(
        id=body.remediation_id,
        org_id=org_id,
        workspace_id=body.workspace_id,
        finding_id=finding.id,
    ).first()
    if remediation is None:
        raise HTTPException(404, "Remediation not found for this finding")

    original_assessment = db.query(RedTeamAssessment).filter_by(
        id=finding.assessment_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    original_attempt = db.query(RedTeamScenarioAttempt).filter_by(
        id=finding.scenario_attempt_id,
        org_id=org_id,
        workspace_id=body.workspace_id,
        assessment_id=finding.assessment_id,
    ).first()
    if original_assessment is None or original_attempt is None:
        raise HTTPException(409, "Finding source assessment or scenario is unavailable")

    retest_assessment = db.query(RedTeamAssessment).filter_by(
        id=body.assessment_id,
        org_id=org_id,
        workspace_id=body.workspace_id,
    ).first()
    if retest_assessment is None:
        raise HTTPException(404, "Independent retest assessment not found")
    if (
        not isinstance(retest_assessment.scenario_ids, list)
        or not retest_assessment.scenario_ids
    ):
        raise HTTPException(409, "Retest assessment has an invalid scenario manifest")
    try:
        expected_retest_resource_id = red_team_assessment_resource_id(
            workspace_id=retest_assessment.workspace_id,
            project_id=retest_assessment.project_id,
            target_asset_ref=retest_assessment.target_asset_ref,
            commit_sha=retest_assessment.commit_sha,
            pack_version=retest_assessment.pack_version,
            scenario_ids=retest_assessment.scenario_ids,
        )
    except ValueError as exc:
        raise HTTPException(409, "Retest assessment has an invalid scenario manifest") from exc
    expected_retest_payload = {
        "workspace_id": retest_assessment.workspace_id,
        "project_id": retest_assessment.project_id,
        "target_asset_ref": retest_assessment.target_asset_ref,
        "commit_sha": retest_assessment.commit_sha,
        "environment": retest_assessment.environment,
        "data_class": retest_assessment.data_class,
        "pack_version": retest_assessment.pack_version,
        "scenario_ids": sorted(retest_assessment.scenario_ids),
    }
    retest_approval = db.query(Approval).filter_by(
        id=retest_assessment.approval_id,
        org_id=org_id,
        workspace_id=body.workspace_id,
    ).first()
    if (
        retest_approval is None
        or retest_approval.action_type != ASSESSMENT_ACTION
        or retest_approval.status != ApprovalStatus.approved
        or retest_approval.consumed_at is None
        or retest_approval.consumed_at > retest_assessment.created_at
        or (
            retest_approval.decided_at is not None
            and retest_approval.decided_at > retest_approval.consumed_at
        )
        or retest_approval.consumed_by != retest_assessment.created_by_user_id
        or retest_assessment.authorized_by_user_id != retest_assessment.created_by_user_id
        or retest_approval.resource_id != expected_retest_resource_id
        or retest_approval.request_payload != expected_retest_payload
        or retest_approval.decided_by is None
    ):
        raise HTTPException(409, "Retest assessment does not have a matching consumed founder approval")

    if (
        retest_assessment.id == original_assessment.id
        or retest_assessment.status != "completed"
        or retest_assessment.finished_at is None
        or retest_assessment.created_at < remediation.created_at
        or retest_assessment.finished_at > retest_assessment.expires_at
        or retest_assessment.commit_sha != remediation.remediation_commit_sha
        or retest_assessment.target_asset_ref != original_assessment.target_asset_ref
        or retest_assessment.environment != original_assessment.environment
        or retest_assessment.data_class != original_assessment.data_class
        or retest_assessment.pack_version != original_assessment.pack_version
        or original_attempt.scenario_id not in (retest_assessment.scenario_ids or [])
        or retest_assessment.authorized_by_user_id == remediation.submitted_by_user_id
    ):
        raise HTTPException(
            409,
            "Retest must be a completed, separately authorized assessment of the exact remediation commit and original scenario",
        )

    if principal.user.id in {
        remediation.submitted_by_user_id,
        original_assessment.authorized_by_user_id,
        retest_assessment.authorized_by_user_id,
    }:
        raise HTTPException(403, "Remediation author, assessment authorizer, and independent reviewer must be distinct")

    attempt = db.query(RedTeamScenarioAttempt).filter_by(
        id=body.scenario_attempt_id,
        org_id=org_id,
        workspace_id=body.workspace_id,
        assessment_id=retest_assessment.id,
        scenario_id=original_attempt.scenario_id,
    ).first()
    if attempt is None:
        raise HTTPException(404, "Retest attempt for the original scenario not found")
    if (
        attempt.status not in {"passed", "failed"}
        or not isinstance(attempt.result, dict)
        or attempt.result.get("outcome") != attempt.status
        or attempt.result.get("passed") is not (attempt.status == "passed")
        or not isinstance(attempt.evidence_references, list)
        or not attempt.evidence_references
        or len(attempt.evidence_references) > 20
        or any(
            not isinstance(reference, str)
            or not reference.startswith("evidence://")
            or len(reference) > 512
            for reference in attempt.evidence_references
        )
        or attempt.started_at is None
        or attempt.started_at < retest_assessment.created_at
        or attempt.started_at < remediation.created_at
        or attempt.finished_at is None
        or attempt.finished_at > retest_assessment.expires_at
        or attempt.finished_at > retest_assessment.finished_at
    ):
        raise HTTPException(409, "Retest must be completed and include persisted evidence")

    if not verify_runner_attestation(
        (attempt.result or {}).get("runner_attestation")
        if isinstance(attempt.result, dict) else None,
        expected_context=red_team_attempt_attestation_context(
            retest_assessment, attempt,
        ),
        trusted_runner_keys=trusted_runner_keys_from_json(
            settings.red_team_trusted_runner_keys_json,
        ),
        attempt_started_at=attempt.started_at,
        attempt_finished_at=attempt.finished_at,
    ):
        raise HTTPException(409, "Retest runner attestation is missing, invalid, or untrusted")

    now = datetime.now(timezone.utc)
    indexed_evidence_references = {
        row[0]
        for row in db.query(RedTeamEvidenceObject.reference).filter(
            RedTeamEvidenceObject.org_id == org_id,
            RedTeamEvidenceObject.workspace_id == body.workspace_id,
            RedTeamEvidenceObject.assessment_id == retest_assessment.id,
            RedTeamEvidenceObject.attempt_id == attempt.id,
            RedTeamEvidenceObject.status == "verified",
            RedTeamEvidenceObject.reference.in_(attempt.evidence_references),
            or_(
                RedTeamEvidenceObject.retention_until.is_(None),
                RedTeamEvidenceObject.retention_until > now,
                RedTeamEvidenceObject.legal_hold.is_(True),
            ),
        ).all()
    }
    if not set(attempt.evidence_references).issubset(indexed_evidence_references):
        raise HTTPException(
            409,
            "Retest evidence is not durably indexed, verified, and retained",
        )

    existing = db.query(RedTeamFindingVerification).filter_by(
        org_id=org_id,
        workspace_id=body.workspace_id,
        remediation_id=remediation.id,
        scenario_attempt_id=attempt.id,
    ).first()
    if existing is not None:
        if (
            existing.verified_by_user_id == principal.user.id
            and existing.outcome == attempt.status
        ):
            response.status_code = 200
            return existing
        raise HTTPException(409, "This remediation attempt already has a verification record")

    if finding.status not in {"open", "confirmed"}:
        raise HTTPException(409, "Only unresolved findings can be independently verified")

    verification = RedTeamFindingVerification(
        org_id=org_id,
        workspace_id=body.workspace_id,
        finding_id=finding.id,
        remediation_id=remediation.id,
        assessment_id=retest_assessment.id,
        scenario_attempt_id=attempt.id,
        verified_by_user_id=principal.user.id,
        outcome=attempt.status,
        evidence_references=list(attempt.evidence_references),
    )
    try:
        db.add(verification)
        db.flush()
        if attempt.status == "passed":
            finding.status = "remediated"
        else:
            finding.status = "confirmed"
        record_event(
            db, org_id, principal.user.id,
            f"red_team.finding.retest_{attempt.status}",
            "red_team_finding", finding.id, body.workspace_id,
            {
                "verification_id": verification.id,
                "remediation_id": remediation.id,
                "assessment_id": retest_assessment.id,
                "scenario_attempt_id": attempt.id,
                "remediation_commit_sha": remediation.remediation_commit_sha,
                "outcome": attempt.status,
            },
        )
        db.commit()
        db.refresh(verification)
        return verification
    except Exception:
        db.rollback()
        raise



class RedTeamRiskAcceptanceCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    accepted_commit_sha: str = Field(
        min_length=40, max_length=64,
        pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$",
    )
    rationale: str = Field(min_length=20, max_length=2000)
    expires_at: datetime
    approval_id: str = Field(min_length=1, max_length=36)


class RedTeamReleaseDecisionCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    idempotency_key: str = Field(
        min_length=8, max_length=160,
        pattern=r"^[A-Za-z0-9._:-]+$",
    )
    approval_id: str | None = Field(default=None, min_length=1, max_length=36)


class RedTeamReleaseDecisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    assessment_id: str
    project_id: str
    approval_id: str | None
    target_asset_ref: str
    commit_sha: str
    environment: str
    pack_version: str
    data_class: str
    scenario_ids: list
    outcome: str
    blockers: list
    idempotency_key: str
    decided_by_user_id: str
    created_at: datetime


@router.post(
    "/findings/{finding_id}/risk-acceptances",
    response_model=RedTeamRiskAcceptanceOut,
    status_code=201,
)
def accept_high_red_team_finding_risk(
    org_id: str,
    finding_id: str,
    body: RedTeamRiskAcceptanceCreate,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    role = require_membership(org_id, principal, db)
    if role not in {Role.owner, Role.admin, Role.operator, Role.reviewer} and not has_founder_authority(
        db, org_id, principal.user.id
    ):
        raise HTTPException(403, "Red Team risk review permission is required")
    require_workspace_access_from_context(org_id, body.workspace_id, db)

    finding = db.query(RedTeamFinding).filter_by(
        id=finding_id, org_id=org_id, workspace_id=body.workspace_id,
    ).with_for_update().first()
    if finding is None:
        raise HTTPException(404, "Red Team finding not found")
    if finding.severity == "critical":
        raise HTTPException(409, "Critical Red Team findings cannot be risk-accepted")
    if finding.severity != "high":
        raise HTTPException(409, "Only high-severity Red Team findings require risk acceptance")
    if finding.status not in {"open", "confirmed"}:
        raise HTTPException(409, "Only open or confirmed high-severity findings can be risk-accepted")

    assessment = db.query(RedTeamAssessment).filter_by(
        id=finding.assessment_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    if (
        assessment is None
        or assessment.commit_sha != body.accepted_commit_sha
        or assessment.status != "completed"
        or assessment.finished_at is None
        or _as_utc(assessment.finished_at) > datetime.now(timezone.utc)
        or _as_utc(assessment.finished_at) > _as_utc(assessment.expires_at)
    ):
        raise HTTPException(409, "Risk acceptance requires a completed assessment and must be bound to its exact assessed commit")

    now = datetime.now(timezone.utc)
    expires_at = body.expires_at
    if expires_at.tzinfo is None or expires_at.utcoffset() is None:
        raise HTTPException(422, "Risk acceptance expiry must include a timezone")
    expires_at = expires_at.astimezone(timezone.utc)
    if expires_at <= now or expires_at > now + timedelta(days=30):
        raise HTTPException(422, "Risk acceptance must expire within the next 30 days")
    rationale = _safe_finding_text(body.rationale).strip()
    if len(rationale) < 20 or len(rationale) > 2000:
        raise HTTPException(422, "Risk acceptance rationale is invalid after data protection")

    existing = db.query(RedTeamFindingRiskAcceptance).filter_by(
        org_id=org_id, workspace_id=body.workspace_id,
        finding_id=finding.id, approval_id=body.approval_id,
    ).first()
    if existing is not None:
        if (
            existing.accepted_by_user_id == principal.user.id
            and existing.accepted_commit_sha == body.accepted_commit_sha
            and existing.rationale == rationale
            and _as_utc(existing.expires_at) == expires_at
        ):
            response.status_code = 200
            return existing
        raise HTTPException(409, "This approval already has a different risk acceptance record")

    approval_payload = {
        "workspace_id": body.workspace_id,
        "finding_id": finding.id,
        "accepted_commit_sha": body.accepted_commit_sha,
        "rationale": rationale,
        "expires_at": expires_at.isoformat(),
    }
    resource_id = red_team_risk_acceptance_resource_id(
        workspace_id=body.workspace_id,
        finding_id=finding.id,
        accepted_commit_sha=body.accepted_commit_sha,
        rationale=rationale,
        expires_at=expires_at,
    )
    try:
        approval = require_approved_action(
            db,
            approval_id=body.approval_id,
            org_id=org_id,
            workspace_id=body.workspace_id,
            action_type="security.red_team.risk_accept",
            resource_id=resource_id,
            actor_user_id=principal.user.id,
            expected_request_payload=approval_payload,
        )
        acceptance = RedTeamFindingRiskAcceptance(
            org_id=org_id,
            workspace_id=body.workspace_id,
            finding_id=finding.id,
            assessment_id=assessment.id,
            approval_id=approval.id,
            accepted_commit_sha=body.accepted_commit_sha,
            rationale=rationale,
            accepted_by_user_id=principal.user.id,
            founder_approver_user_id=approval.decided_by,
            expires_at=expires_at,
        )
        db.add(acceptance)
        db.flush()
        record_event(
            db, org_id, principal.user.id,
            "red_team.finding.risk_accepted", "red_team_finding", finding.id,
            body.workspace_id,
            {
                "risk_acceptance_id": acceptance.id,
                "assessment_id": assessment.id,
                "accepted_commit_sha": body.accepted_commit_sha,
                "founder_approver_user_id": approval.decided_by,
                "expires_at": expires_at.isoformat(),
            },
        )
        db.commit()
        db.refresh(acceptance)
        return acceptance
    except Exception:
        db.rollback()
        raise


@router.get(
    "/assessments/{assessment_id}/release-decisions",
    response_model=list[RedTeamReleaseDecisionOut],
)
def list_red_team_release_decisions(
    org_id: str,
    assessment_id: str,
    workspace_id: str,
    limit: int = 100,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _authorize_read(org_id, workspace_id, principal, db, include_artifacts=True)
    if not 1 <= limit <= 500:
        raise HTTPException(422, "limit must be between 1 and 500")
    assessment = db.query(RedTeamAssessment.id).filter_by(
        id=assessment_id, org_id=org_id, workspace_id=workspace_id,
    ).first()
    if assessment is None:
        raise HTTPException(404, "Red Team assessment not found")
    return db.query(RedTeamReleaseDecision).filter_by(
        org_id=org_id, workspace_id=workspace_id, assessment_id=assessment_id,
    ).order_by(
        RedTeamReleaseDecision.created_at.desc(), RedTeamReleaseDecision.id.desc(),
    ).limit(limit).all()


@router.post(
    "/assessments/{assessment_id}/release-decisions",
    response_model=RedTeamReleaseDecisionOut,
    status_code=201,
)
def create_red_team_release_decision(
    org_id: str,
    assessment_id: str,
    body: RedTeamReleaseDecisionCreate,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    role = require_membership(org_id, principal, db)
    if role not in {Role.owner, Role.admin, Role.reviewer} and not has_founder_authority(
        db, org_id, principal.user.id
    ):
        raise HTTPException(403, "Release security review permission is required")
    require_workspace_access_from_context(org_id, body.workspace_id, db)

    assessment = db.query(RedTeamAssessment).filter_by(
        id=assessment_id, org_id=org_id, workspace_id=body.workspace_id,
    ).with_for_update().first()
    if assessment is None:
        raise HTTPException(404, "Red Team assessment not found")
    if assessment.status != "completed" or assessment.finished_at is None:
        raise HTTPException(409, "Release clearance requires a completed Red Team assessment")
    if _as_utc(assessment.finished_at) > _as_utc(assessment.expires_at):
        raise HTTPException(409, "Release clearance requires an assessment completed before its authorization expired")
    if _as_utc(assessment.finished_at) > datetime.now(timezone.utc):
        raise HTTPException(409, "Release clearance cannot use a future assessment completion timestamp")

    existing = db.query(RedTeamReleaseDecision).filter_by(
        org_id=org_id, workspace_id=body.workspace_id,
        assessment_id=assessment.id, idempotency_key=body.idempotency_key,
    ).first()
    if existing is not None:
        if (
            existing.decided_by_user_id == principal.user.id
            and (existing.outcome == "blocked" or existing.approval_id == body.approval_id)
        ):
            response.status_code = 200
            return existing
        raise HTTPException(409, "Release decision idempotency key is already in use")

    now = datetime.now(timezone.utc)
    source_assessment = aliased(RedTeamAssessment)
    findings = db.query(RedTeamFinding).join(
        source_assessment,
        (source_assessment.id == RedTeamFinding.assessment_id)
        & (source_assessment.org_id == RedTeamFinding.org_id)
        & (source_assessment.workspace_id == RedTeamFinding.workspace_id),
    ).filter(
        RedTeamFinding.org_id == org_id,
        RedTeamFinding.workspace_id == body.workspace_id,
        source_assessment.project_id == assessment.project_id,
        source_assessment.target_asset_ref == assessment.target_asset_ref,
        source_assessment.environment == assessment.environment,
        source_assessment.created_at <= assessment.created_at,
    ).order_by(RedTeamFinding.id.asc()).all()

    verified_rows = db.query(RedTeamFindingVerification.finding_id).join(
        RedTeamFindingRemediation,
        (RedTeamFindingRemediation.id == RedTeamFindingVerification.remediation_id)
        & (RedTeamFindingRemediation.org_id == RedTeamFindingVerification.org_id)
        & (RedTeamFindingRemediation.workspace_id == RedTeamFindingVerification.workspace_id),
    ).filter(
        RedTeamFindingVerification.org_id == org_id,
        RedTeamFindingVerification.workspace_id == body.workspace_id,
        RedTeamFindingVerification.assessment_id == assessment.id,
        RedTeamFindingVerification.outcome == "passed",
        RedTeamFindingRemediation.remediation_commit_sha == assessment.commit_sha,
    ).all()
    verified_ids = {row[0] for row in verified_rows}

    accepted_rows = db.query(RedTeamFindingRiskAcceptance, Approval).join(
        Approval,
        (Approval.id == RedTeamFindingRiskAcceptance.approval_id)
        & (Approval.org_id == RedTeamFindingRiskAcceptance.org_id)
        & (Approval.workspace_id == RedTeamFindingRiskAcceptance.workspace_id),
    ).filter(
        RedTeamFindingRiskAcceptance.org_id == org_id,
        RedTeamFindingRiskAcceptance.workspace_id == body.workspace_id,
        RedTeamFindingRiskAcceptance.accepted_commit_sha == assessment.commit_sha,
        RedTeamFindingRiskAcceptance.expires_at > now,
        RedTeamFindingRiskAcceptance.founder_approver_user_id == Approval.decided_by,
        Approval.action_type == "security.red_team.risk_accept",
        Approval.status == ApprovalStatus.approved,
        Approval.consumed_at.is_not(None),
        Approval.consumed_by == RedTeamFindingRiskAcceptance.accepted_by_user_id,
    ).all()
    accepted_ids = {
        acceptance.finding_id
        for acceptance, approval in accepted_rows
        if approval_decider_is_active_founder(
            db, org_id=org_id, approval_id=approval.id,
        )
    }

    scenario_attempts = db.query(RedTeamScenarioAttempt).filter_by(
        org_id=org_id, workspace_id=body.workspace_id, assessment_id=assessment.id,
    ).order_by(
        RedTeamScenarioAttempt.scenario_id.asc(),
        RedTeamScenarioAttempt.attempt_number.asc(),
    ).all()
    indexed_evidence_rows = db.query(
        RedTeamEvidenceObject.reference,
    ).filter(
        RedTeamEvidenceObject.org_id == org_id,
        RedTeamEvidenceObject.workspace_id == body.workspace_id,
        RedTeamEvidenceObject.assessment_id == assessment.id,
        RedTeamEvidenceObject.status == "verified",
        or_(
            RedTeamEvidenceObject.retention_until.is_(None),
            RedTeamEvidenceObject.retention_until > now,
            RedTeamEvidenceObject.legal_hold.is_(True),
        ),
    ).all()
    indexed_evidence_references = {row[0] for row in indexed_evidence_rows}
    blockers = evaluate_attempt_blockers(
        assessment, scenario_attempts,
        trusted_runner_keys=trusted_runner_keys_from_json(
            settings.red_team_trusted_runner_keys_json,
        ),
        indexed_evidence_references=indexed_evidence_references,
    )
    findings_by_attempt = {finding.scenario_attempt_id for finding in findings}
    for attempt in scenario_attempts:
        if attempt.status == "failed" and attempt.id not in findings_by_attempt:
            blockers.append({
                "finding_id": None,
                "severity": "assessment",
                "scenario_id": attempt.scenario_id,
                "attempt_id": attempt.id,
                "reason": "failed_scenario_missing_persisted_finding",
            })
    blockers.extend(evaluate_release_blockers(findings, verified_ids, accepted_ids))
    if _as_utc(assessment.expires_at) <= now:
        blockers.append({
            "finding_id": None,
            "severity": "assessment",
            "reason": "assessment_expired_before_release_decision",
        })
    if blockers:
        outcome = "blocked"
        approval_id = None
    else:
        if not body.approval_id:
            raise HTTPException(409, "Founder approval is required for release clearance")
        approval_payload = {
            "workspace_id": body.workspace_id,
            "project_id": assessment.project_id,
            "assessment_id": assessment.id,
            "target_asset_ref": assessment.target_asset_ref,
            "commit_sha": assessment.commit_sha,
            "environment": assessment.environment,
            "data_class": assessment.data_class,
            "pack_version": assessment.pack_version,
            "scenario_ids": sorted(assessment.scenario_ids),
        }
        resource_id = red_team_release_resource_id(
            workspace_id=body.workspace_id,
            assessment_id=assessment.id,
            project_id=assessment.project_id,
            target_asset_ref=assessment.target_asset_ref,
            commit_sha=assessment.commit_sha,
            environment=assessment.environment,
            data_class=assessment.data_class,
            pack_version=assessment.pack_version,
            scenario_ids=assessment.scenario_ids,
            idempotency_key=body.idempotency_key,
        )
        try:
            approval = require_approved_action(
                db,
                approval_id=body.approval_id,
                org_id=org_id,
                workspace_id=body.workspace_id,
                action_type="security.red_team.release_clearance",
                resource_id=resource_id,
                actor_user_id=principal.user.id,
                expected_request_payload=approval_payload,
            )
        except Exception:
            db.rollback()
            raise
        outcome = "cleared"
        approval_id = approval.id

    decision = RedTeamReleaseDecision(
        org_id=org_id,
        workspace_id=body.workspace_id,
        assessment_id=assessment.id,
        project_id=assessment.project_id,
        approval_id=approval_id,
        target_asset_ref=assessment.target_asset_ref,
        commit_sha=assessment.commit_sha,
        environment=assessment.environment,
        pack_version=assessment.pack_version,
        data_class=assessment.data_class,
        scenario_ids=list(assessment.scenario_ids),
        outcome=outcome,
        blockers=blockers,
        idempotency_key=body.idempotency_key,
        decided_by_user_id=principal.user.id,
    )
    try:
        db.add(decision)
        db.flush()
        record_event(
            db, org_id, principal.user.id,
            f"red_team.release.{outcome}", "red_team_release_decision", decision.id,
            body.workspace_id,
            {
                "assessment_id": assessment.id,
                "commit_sha": assessment.commit_sha,
                "target_asset_ref": assessment.target_asset_ref,
                "environment": assessment.environment,
                "blocker_count": len(blockers),
                "approval_id": approval_id,
            },
        )
        db.commit()
        db.refresh(decision)
        return decision
    except Exception:
        db.rollback()
        raise


@router.get("/assessments/{assessment_id}/report")
def get_red_team_assessment_report(
    org_id: str,
    assessment_id: str,
    workspace_id: str,
    report_type: Literal["technical", "executive"] = "technical",
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Return a sanitized, signed report for a terminal assessment."""
    _authorize_read(
        org_id, workspace_id, principal, db, include_artifacts=True,
    )
    # Serialize first-time report creation per assessment in PostgreSQL. The
    # signed envelope is immutable once persisted; repeat GETs return the same
    # snapshot instead of generating a new signature and duplicate audit row.
    assessment = db.query(RedTeamAssessment).filter_by(
        id=assessment_id, org_id=org_id, workspace_id=workspace_id,
    ).with_for_update().first()
    if assessment is None:
        raise HTTPException(404, "Red Team assessment not found")
    if assessment.status not in {"completed", "incomplete", "failed", "cancelled"}:
        raise HTTPException(409, "A report is available only after assessment termination")
    if assessment.finished_at is None:
        raise HTTPException(409, "Assessment termination timestamp is missing")

    persisted = db.query(RedTeamReportArtifact).filter_by(
        org_id=org_id, workspace_id=workspace_id,
        assessment_id=assessment_id, report_type=report_type,
    ).order_by(
        RedTeamReportArtifact.created_at.desc(),
        RedTeamReportArtifact.id.desc(),
    ).first()
    if persisted is not None:
        return persisted.signed_envelope

    if (
        not settings.red_team_report_signing_key_id
        or not settings.red_team_report_signing_private_key_b64
    ):
        raise HTTPException(503, "Red Team report signing is not configured")

    attempts = db.query(RedTeamScenarioAttempt).filter_by(
        org_id=org_id, workspace_id=workspace_id, assessment_id=assessment_id,
    ).order_by(
        RedTeamScenarioAttempt.scenario_id.asc(),
        RedTeamScenarioAttempt.attempt_number.asc(),
    ).limit(501).all()
    findings = db.query(RedTeamFinding).filter_by(
        org_id=org_id, workspace_id=workspace_id, assessment_id=assessment_id,
    ).order_by(
        RedTeamFinding.severity.asc(),
        RedTeamFinding.created_at.asc(),
        RedTeamFinding.id.asc(),
    ).limit(501).all()
    if len(attempts) > 500 or len(findings) > 500:
        raise HTTPException(413, "Assessment exceeds the report record limit")
    remediations = db.query(RedTeamFindingRemediation).join(
        RedTeamFinding,
        RedTeamFinding.id == RedTeamFindingRemediation.finding_id,
    ).filter(
        RedTeamFinding.org_id == org_id,
        RedTeamFinding.workspace_id == workspace_id,
        RedTeamFinding.assessment_id == assessment_id,
        RedTeamFindingRemediation.org_id == org_id,
        RedTeamFindingRemediation.workspace_id == workspace_id,
    ).order_by(
        RedTeamFindingRemediation.created_at.asc(),
        RedTeamFindingRemediation.id.asc(),
    ).limit(501).all()
    verifications = db.query(RedTeamFindingVerification).filter_by(
        org_id=org_id, workspace_id=workspace_id, assessment_id=assessment_id,
    ).order_by(
        RedTeamFindingVerification.created_at.asc(),
        RedTeamFindingVerification.id.asc(),
    ).limit(501).all()
    risk_acceptances = db.query(RedTeamFindingRiskAcceptance).filter_by(
        org_id=org_id, workspace_id=workspace_id, assessment_id=assessment_id,
    ).order_by(
        RedTeamFindingRiskAcceptance.created_at.asc(),
        RedTeamFindingRiskAcceptance.id.asc(),
    ).limit(501).all()
    release_decisions = db.query(RedTeamReleaseDecision).filter_by(
        org_id=org_id, workspace_id=workspace_id, assessment_id=assessment_id,
    ).order_by(
        RedTeamReleaseDecision.created_at.asc(),
        RedTeamReleaseDecision.id.asc(),
    ).limit(501).all()
    if any(len(items) > 500 for items in (
        remediations, verifications, risk_acceptances, release_decisions,
    )):
        raise HTTPException(413, "Assessment history exceeds the report record limit")

    now = datetime.now(timezone.utc)
    verified_evidence_rows = db.query(RedTeamEvidenceObject.reference).filter(
        RedTeamEvidenceObject.org_id == org_id,
        RedTeamEvidenceObject.workspace_id == workspace_id,
        RedTeamEvidenceObject.assessment_id == assessment_id,
        RedTeamEvidenceObject.status == "verified",
        or_(
            RedTeamEvidenceObject.retention_until.is_(None),
            RedTeamEvidenceObject.retention_until > now,
            RedTeamEvidenceObject.legal_hold.is_(True),
        ),
    ).limit(5001).all()
    if len(verified_evidence_rows) > 5000:
        raise HTTPException(413, "Assessment evidence index exceeds the report reference limit")
    verified_evidence = {row[0] for row in verified_evidence_rows}
    document = build_red_team_report(
        assessment=assessment,
        attempts=attempts,
        findings=findings,
        verified_evidence_references=verified_evidence,
        remediations=remediations,
        verifications=verifications,
        risk_acceptances=risk_acceptances,
        release_decisions=release_decisions,
        report_type=report_type,
        generated_at=now,
    )
    try:
        signed = sign_red_team_report(
            document,
            key_id=settings.red_team_report_signing_key_id,
            private_key_b64=settings.red_team_report_signing_private_key_b64,
        )
    except (TypeError, ValueError):
        raise HTTPException(503, "Red Team report signing configuration is invalid") from None

    artifact = RedTeamReportArtifact(
        org_id=org_id,
        workspace_id=workspace_id,
        assessment_id=assessment.id,
        report_type=report_type,
        sha256=signed["sha256"],
        signer_id=signed["key_id"],
        signed_envelope=signed,
        created_by_user_id=principal.user.id,
    )
    db.add(artifact)
    db.flush()
    record_event(
        db, org_id, principal.user.id, "red_team.report.generated",
        "red_team_report_artifact", artifact.id, workspace_id,
        {
            "assessment_id": assessment.id,
            "report_type": report_type,
            "report_sha256": signed["sha256"],
            "signer_id": signed["key_id"],
            "schema_version": document["schema_version"],
        },
    )
    db.commit()
    return signed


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


@router.get(
    "/evidence/orphan-candidates",
    response_model=list[RedTeamEvidenceOrphanCandidateOut],
)
def list_red_team_evidence_orphan_candidates(
    org_id: str,
    workspace_id: str,
    status: Literal["discovered", "manual_review", "resolved"] | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    require_membership(org_id, principal, db)
    if not has_founder_authority(db, org_id, principal.user.id):
        raise HTTPException(403, "Founder authority is required to review orphan candidates")
    require_workspace_access_from_context(org_id, workspace_id, db)
    if not 1 <= limit <= 200:
        raise HTTPException(422, "limit must be between 1 and 200")
    query = db.query(RedTeamEvidenceOrphanCandidate).filter_by(
        org_id=org_id, workspace_id=workspace_id,
    )
    if status is not None:
        query = query.filter(RedTeamEvidenceOrphanCandidate.status == status)
    return query.order_by(
        RedTeamEvidenceOrphanCandidate.first_seen_at.asc(),
        RedTeamEvidenceOrphanCandidate.id.asc(),
    ).limit(limit).all()


@router.get(
    "/evidence/orphan-candidates/{candidate_id}/reviews",
    response_model=list[RedTeamEvidenceOrphanReviewOut],
)
def list_red_team_evidence_orphan_reviews(
    org_id: str,
    candidate_id: str,
    workspace_id: str,
    limit: int = 100,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    require_membership(org_id, principal, db)
    if not has_founder_authority(db, org_id, principal.user.id):
        raise HTTPException(403, "Founder authority is required to review orphan candidates")
    require_workspace_access_from_context(org_id, workspace_id, db)
    if not 1 <= limit <= 200:
        raise HTTPException(422, "limit must be between 1 and 200")
    candidate = db.query(RedTeamEvidenceOrphanCandidate.id).filter_by(
        id=candidate_id, org_id=org_id, workspace_id=workspace_id,
    ).first()
    if candidate is None:
        raise HTTPException(404, "Red Team orphan candidate not found")
    return db.query(RedTeamEvidenceOrphanReview).filter_by(
        org_id=org_id, workspace_id=workspace_id, candidate_id=candidate_id,
    ).order_by(
        RedTeamEvidenceOrphanReview.created_at.asc(),
        RedTeamEvidenceOrphanReview.id.asc(),
    ).limit(limit).all()


@router.post(
    "/evidence/orphan-candidates/{candidate_id}/reviews",
    response_model=RedTeamEvidenceOrphanReviewOut,
    status_code=201,
)
def create_red_team_evidence_orphan_review(
    org_id: str,
    candidate_id: str,
    body: RedTeamEvidenceOrphanReviewCreate,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    require_membership(org_id, principal, db)
    if not has_founder_authority(db, org_id, principal.user.id):
        raise HTTPException(403, "Founder authority is required to review orphan candidates")
    require_workspace_access_from_context(org_id, body.workspace_id, db)

    candidate = db.query(RedTeamEvidenceOrphanCandidate).filter_by(
        id=candidate_id, org_id=org_id, workspace_id=body.workspace_id,
    ).first()
    if candidate is None:
        raise HTTPException(404, "Red Team orphan candidate not found")

    try:
        note, _counts = sanitize_text(body.note)
    except DataProtectionBlocked:
        raise HTTPException(422, "Review note was blocked by data protection policy") from None
    note = note.strip()
    if not note:
        raise HTTPException(422, "Review note must contain non-empty sanitized text")

    existing = db.query(RedTeamEvidenceOrphanReview).filter_by(
        org_id=org_id,
        workspace_id=body.workspace_id,
        candidate_id=candidate_id,
        idempotency_key=body.idempotency_key,
    ).first()
    if existing is not None:
        if (
            existing.decision != body.decision
            or existing.note != note
            or existing.reviewed_by_user_id != principal.user.id
        ):
            raise HTTPException(409, "Idempotency key was already used for a different review")
        response.status_code = 200
        return existing

    review = RedTeamEvidenceOrphanReview(
        org_id=org_id,
        workspace_id=body.workspace_id,
        candidate_id=candidate_id,
        decision=body.decision,
        note=note[:500],
        idempotency_key=body.idempotency_key,
        reviewed_by_user_id=principal.user.id,
    )
    db.add(review)
    db.flush()
    record_event(
        db, org_id, principal.user.id,
        "red_team.evidence.orphan_candidate.reviewed",
        "red_team_evidence_orphan_candidate", candidate.id, body.workspace_id,
        {
            "review_id": review.id,
            "decision": body.decision,
            "artifact_id": candidate.artifact_id,
            "object_version_sha256": hashlib.sha256(
                candidate.object_version_token.encode("utf-8")
            ).hexdigest(),
        },
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raced = db.query(RedTeamEvidenceOrphanReview).filter_by(
            org_id=org_id,
            workspace_id=body.workspace_id,
            candidate_id=candidate_id,
            idempotency_key=body.idempotency_key,
        ).first()
        if raced is not None and (
            raced.decision == body.decision
            and raced.note == note
            and raced.reviewed_by_user_id == principal.user.id
        ):
            response.status_code = 200
            return raced
        raise HTTPException(409, "Idempotency key was concurrently consumed") from None
    db.refresh(review)
    return review
