"""Tenant-scoped persistence models for governed Red Team campaigns."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    String, DateTime, Integer, Boolean, ForeignKey, ForeignKeyConstraint, Text, JSON,
    UniqueConstraint, Index, CheckConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def _uid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class RedTeamAssessment(Base):
    __tablename__ = "red_team_assessments"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_assessments_scope_id"),
        UniqueConstraint("org_id", "workspace_id", "approval_id", name="uq_red_team_assessment_approval"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_red_team_assessments_workspace_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id"],
            ondelete="RESTRICT", name="fk_red_team_assessments_project_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "approval_id"],
            ["approvals.org_id", "approvals.workspace_id", "approvals.id"],
            ondelete="RESTRICT", name="fk_red_team_assessments_approval_scope",
        ),
        CheckConstraint("environment IN ('local','development','staging')", name="ck_red_team_assessment_environment"),
        CheckConstraint("data_class IN ('public','synthetic')", name="ck_red_team_assessment_data_class"),
        CheckConstraint("status IN ('authorized','queued','running','completed','incomplete','failed','cancelled')", name="ck_red_team_assessment_status"),
        CheckConstraint("length(commit_sha) IN (40,64)", name="ck_red_team_assessment_commit_sha_length"),
        Index("ix_red_team_assessments_scope_status", "org_id", "workspace_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    approval_id: Mapped[str] = mapped_column(String(36), nullable=False)
    authorization_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    authorized_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    target_asset_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    data_class: Mapped[str] = mapped_column(String(16), nullable=False)
    pack_version: Mapped[str] = mapped_column(String(40), nullable=False)
    scenario_ids: Mapped[list] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="authorized")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RedTeamScenarioAttempt(Base):
    __tablename__ = "red_team_scenario_attempts"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_attempts_scope_id"),
        UniqueConstraint("org_id", "workspace_id", "assessment_id", "scenario_id", "attempt_number", name="uq_red_team_attempt_number"),
        UniqueConstraint("org_id", "workspace_id", "assessment_id", "id", name="uq_red_team_attempt_assessment_id"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="CASCADE", name="fk_red_team_attempt_assessment_scope",
        ),
        CheckConstraint("attempt_number > 0", name="ck_red_team_attempt_number_positive"),
        CheckConstraint("status IN ('queued','claimed','running','passed','failed','not_tested','error','abandoned')", name="ck_red_team_attempt_status"),
        Index("ix_red_team_attempts_assessment_status", "org_id", "workspace_id", "assessment_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assessment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    scenario_id: Mapped[str] = mapped_column(String(120), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    result: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    evidence_references: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RedTeamFinding(Base):
    __tablename__ = "red_team_findings"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_findings_scope_id"),
        UniqueConstraint("org_id", "workspace_id", "assessment_id", "finding_key", name="uq_red_team_finding_key"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="CASCADE", name="fk_red_team_finding_assessment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "scenario_attempt_id"],
            ["red_team_scenario_attempts.org_id", "red_team_scenario_attempts.workspace_id", "red_team_scenario_attempts.id"],
            ondelete="RESTRICT", name="fk_red_team_finding_attempt_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "qa_issue_id"],
            ["qa_issues.org_id", "qa_issues.workspace_id", "qa_issues.id"],
            ondelete="RESTRICT", name="fk_red_team_finding_qa_issue_scope",
        ),
        CheckConstraint("severity IN ('critical','high','medium','low','info')", name="ck_red_team_finding_severity"),
        CheckConstraint("confidence IN ('high','medium','low')", name="ck_red_team_finding_confidence"),
        CheckConstraint("status IN ('open','confirmed','false_positive','remediated')", name="ck_red_team_finding_status"),
        Index("ix_red_team_findings_scope_status_severity", "org_id", "workspace_id", "status", "severity"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assessment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    scenario_attempt_id: Mapped[str] = mapped_column(String(36), nullable=False)
    finding_key: Mapped[str] = mapped_column(String(160), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open")
    evidence_references: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    remediation_guidance: Mapped[str] = mapped_column(Text, nullable=False, default="")
    qa_issue_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)



class RedTeamFindingRemediation(Base):
    """Append-only engineering submission tied to one immutable source commit."""

    __tablename__ = "red_team_finding_remediations"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_remediations_scope_id"),
        UniqueConstraint(
            "org_id", "workspace_id", "finding_id", "id",
            name="uq_red_team_remediation_finding_id",
        ),
        UniqueConstraint(
            "org_id", "workspace_id", "finding_id", "remediation_commit_sha",
            name="uq_red_team_remediation_commit",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "finding_id"],
            ["red_team_findings.org_id", "red_team_findings.workspace_id", "red_team_findings.id"],
            ondelete="RESTRICT", name="fk_red_team_remediation_finding_scope",
        ),
        ForeignKeyConstraint(
            ["submitted_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_remediation_submitter",
        ),
        CheckConstraint(
            "length(remediation_commit_sha) IN (40,64)",
            name="ck_red_team_remediation_commit_sha_length",
        ),
        Index(
            "ix_red_team_remediations_finding_created",
            "org_id", "workspace_id", "finding_id", "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    finding_id: Mapped[str] = mapped_column(String(36), nullable=False)
    remediation_commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    submitted_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RedTeamFindingVerification(Base):
    """Append-only independent retest result for one remediation and scenario attempt."""

    __tablename__ = "red_team_finding_verifications"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_verifications_scope_id"),
        UniqueConstraint(
            "org_id", "workspace_id", "remediation_id", "scenario_attempt_id",
            name="uq_red_team_verification_attempt",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "finding_id"],
            ["red_team_findings.org_id", "red_team_findings.workspace_id", "red_team_findings.id"],
            ondelete="RESTRICT", name="fk_red_team_verification_finding_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "finding_id", "remediation_id"],
            [
                "red_team_finding_remediations.org_id",
                "red_team_finding_remediations.workspace_id",
                "red_team_finding_remediations.finding_id",
                "red_team_finding_remediations.id",
            ],
            ondelete="RESTRICT", name="fk_red_team_verification_remediation_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id", "scenario_attempt_id"],
            [
                "red_team_scenario_attempts.org_id",
                "red_team_scenario_attempts.workspace_id",
                "red_team_scenario_attempts.assessment_id",
                "red_team_scenario_attempts.id",
            ],
            ondelete="RESTRICT", name="fk_red_team_verification_attempt_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="RESTRICT", name="fk_red_team_verification_assessment_scope",
        ),
        ForeignKeyConstraint(
            ["verified_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_verification_reviewer",
        ),
        CheckConstraint("outcome IN ('passed','failed')", name="ck_red_team_verification_outcome"),
        Index(
            "ix_red_team_verifications_finding_created",
            "org_id", "workspace_id", "finding_id", "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    finding_id: Mapped[str] = mapped_column(String(36), nullable=False)
    remediation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assessment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    scenario_attempt_id: Mapped[str] = mapped_column(String(36), nullable=False)
    verified_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_references: Mapped[list] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RedTeamFindingRiskAcceptance(Base):
    """Append-only founder-approved, expiring acceptance for one high finding."""

    __tablename__ = "red_team_finding_risk_acceptances"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_risk_acceptances_scope_id"),
        UniqueConstraint(
            "org_id", "workspace_id", "finding_id", "approval_id",
            name="uq_red_team_risk_acceptance_approval",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "finding_id"],
            ["red_team_findings.org_id", "red_team_findings.workspace_id", "red_team_findings.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_finding_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_assessment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "approval_id"],
            ["approvals.org_id", "approvals.workspace_id", "approvals.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_approval_scope",
        ),
        ForeignKeyConstraint(
            ["accepted_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_actor",
        ),
        ForeignKeyConstraint(
            ["founder_approver_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_founder",
        ),
        CheckConstraint("length(accepted_commit_sha) IN (40,64)", name="ck_red_team_risk_acceptance_commit_length"),
        CheckConstraint("expires_at > created_at", name="ck_red_team_risk_acceptance_expiry"),
        Index(
            "ix_red_team_risk_acceptances_finding_commit_expiry",
            "org_id", "workspace_id", "finding_id", "accepted_commit_sha", "expires_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    finding_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assessment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    approval_id: Mapped[str] = mapped_column(String(36), nullable=False)
    accepted_commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    founder_approver_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RedTeamReleaseDecision(Base):
    """Append-only release decision bound to one completed assessment and commit."""

    __tablename__ = "red_team_release_decisions"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_release_decisions_scope_id"),
        UniqueConstraint(
            "org_id", "workspace_id", "assessment_id", "idempotency_key",
            name="uq_red_team_release_decision_idempotency",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="RESTRICT", name="fk_red_team_release_decision_assessment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id"],
            ondelete="RESTRICT", name="fk_red_team_release_decision_project_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "approval_id"],
            ["approvals.org_id", "approvals.workspace_id", "approvals.id"],
            ondelete="RESTRICT", name="fk_red_team_release_decision_approval_scope",
        ),
        ForeignKeyConstraint(
            ["decided_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_release_decision_actor",
        ),
        CheckConstraint("environment IN ('local','development','staging')", name="ck_red_team_release_decision_environment"),
        CheckConstraint("data_class IN ('public','synthetic')", name="ck_red_team_release_decision_data_class"),
        CheckConstraint("length(commit_sha) IN (40,64)", name="ck_red_team_release_decision_commit_length"),
        CheckConstraint("outcome IN ('cleared','blocked')", name="ck_red_team_release_decision_outcome"),
        CheckConstraint(
            "(outcome = 'cleared' AND approval_id IS NOT NULL) OR (outcome = 'blocked' AND approval_id IS NULL)",
            name="ck_red_team_release_decision_approval_outcome",
        ),
        Index("ix_red_team_release_decisions_scope_created", "org_id", "workspace_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assessment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    approval_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_asset_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    pack_version: Mapped[str] = mapped_column(String(40), nullable=False)
    data_class: Mapped[str] = mapped_column(String(16), nullable=False)
    scenario_ids: Mapped[list] = mapped_column(JSON, nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    blockers: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    decided_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)



class RedTeamEvidenceObject(Base):
    """Durable index of an exact private evidence object version.

    The database trigger creates rows only when a fenced worker completion
    commits evidence references. A NULL retention deadline means retain until
    an explicit policy is configured; legal holds always override expiry.
    """

    __tablename__ = "red_team_evidence_objects"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "reference",
            name="uq_red_team_evidence_reference",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            [
                "red_team_assessments.org_id",
                "red_team_assessments.workspace_id",
                "red_team_assessments.id",
            ],
            ondelete="RESTRICT",
            name="fk_red_team_evidence_assessment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id", "attempt_id"],
            [
                "red_team_scenario_attempts.org_id",
                "red_team_scenario_attempts.workspace_id",
                "red_team_scenario_attempts.assessment_id",
                "red_team_scenario_attempts.id",
            ],
            ondelete="RESTRICT",
            name="fk_red_team_evidence_attempt_scope",
        ),
        CheckConstraint(
            "status IN ('verified','unverified','missing','delete_pending','deleted','orphaned')",
            name="ck_red_team_evidence_status",
        ),
        CheckConstraint("length(artifact_id) = 36", name="ck_red_team_evidence_artifact_id_length"),
        CheckConstraint("length(scope_sha256) = 64", name="ck_red_team_evidence_scope_sha256_length"),
        CheckConstraint("data_class IN ('synthetic','public')", name="ck_red_team_evidence_data_class"),
        CheckConstraint("length(scenario_id) BETWEEN 1 AND 120", name="ck_red_team_evidence_scenario_id_length"),
        CheckConstraint(
            "length(object_version_token) BETWEEN 1 AND 342",
            name="ck_red_team_evidence_version_token_length",
        ),
        CheckConstraint("length(sha256) = 64", name="ck_red_team_evidence_sha256_length"),
        CheckConstraint("byte_size BETWEEN 1 AND 65536", name="ck_red_team_evidence_byte_size"),
        CheckConstraint(
            "retention_until IS NULL OR retention_until > created_at",
            name="ck_red_team_evidence_retention_after_creation",
        ),
        Index(
            "ix_red_team_evidence_scope_status_retention",
            "org_id", "workspace_id", "status", "retention_until",
        ),
        Index(
            "ix_red_team_evidence_assessment_attempt",
            "org_id", "workspace_id", "assessment_id", "attempt_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assessment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    attempt_id: Mapped[str] = mapped_column(String(36), nullable=False)
    scenario_id: Mapped[str] = mapped_column(String(120), nullable=False)
    data_class: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_id: Mapped[str] = mapped_column(String(36), nullable=False)
    object_version_token: Mapped[str] = mapped_column(String(342), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    reference: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="verified")
    retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    legal_hold: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False,
    )
    last_verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RedTeamEvidenceOrphanCandidate(Base):
    """Non-destructive record of an exact provider version absent from the evidence index.

    Candidate status is intentionally limited to discovery and manual review.
    It is not a deletion queue and cannot authorize provider-side mutation.
    """

    __tablename__ = "red_team_evidence_orphan_candidates"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "id",
            name="uq_red_team_evidence_orphan_candidates_scope_id",
        ),
        UniqueConstraint(
            "org_id", "workspace_id", "artifact_id", "object_version_token",
            name="uq_red_team_evidence_orphan_exact_version",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"],
            ["workspaces.org_id", "workspaces.id"],
            ondelete="RESTRICT",
            name="fk_red_team_evidence_orphan_workspace_scope",
        ),
        CheckConstraint(
            "status IN ('discovered','manual_review','resolved')",
            name="ck_red_team_evidence_orphan_candidate_status",
        ),
        CheckConstraint("length(artifact_id) = 36", name="ck_red_team_evidence_orphan_artifact_id_length"),
        CheckConstraint(
            "length(object_version_token) BETWEEN 1 AND 256",
            name="ck_red_team_evidence_orphan_version_token_length",
        ),
        CheckConstraint("observation_count BETWEEN 1 AND 1000000", name="ck_red_team_evidence_orphan_observations"),
        Index(
            "ix_red_team_evidence_orphan_scope_status_seen",
            "org_id", "workspace_id", "status", "last_seen_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    artifact_id: Mapped[str] = mapped_column(String(36), nullable=False)
    object_version_token: Mapped[str] = mapped_column(String(256), nullable=False)
    is_delete_marker: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="discovered")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RedTeamEvidenceInventoryScan(Base):
    """Durable workspace-scoped provider inventory continuation state."""

    __tablename__ = "red_team_evidence_inventory_scans"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id",
            name="uq_red_team_evidence_inventory_scan_workspace",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="RESTRICT", name="fk_red_team_evidence_inventory_scan_workspace_scope",
        ),
        CheckConstraint(
            "status IN ('ready','scanning','complete','failed')",
            name="ck_red_team_evidence_inventory_scan_status",
        ),
        CheckConstraint("next_offset >= 0", name="ck_red_team_evidence_inventory_scan_offset"),
        CheckConstraint("page_count >= 0", name="ck_red_team_evidence_inventory_scan_page_count"),
        CheckConstraint("version_count >= 0", name="ck_red_team_evidence_inventory_scan_version_count"),
        Index(
            "ix_red_team_evidence_inventory_scan_status_updated",
            "status", "updated_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    key_marker: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    version_marker: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    next_offset: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ready")
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)



class RedTeamReportArtifact(Base):
    """Immutable, workspace-scoped signed report snapshot persisted in PostgreSQL."""

    __tablename__ = "red_team_report_artifacts"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "id",
            name="uq_red_team_report_artifacts_scope_id",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            [
                "red_team_assessments.org_id",
                "red_team_assessments.workspace_id",
                "red_team_assessments.id",
            ],
            ondelete="RESTRICT",
            name="fk_red_team_report_artifact_assessment_scope",
        ),
        ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"],
            ondelete="RESTRICT",
            name="fk_red_team_report_artifact_creator",
        ),
        UniqueConstraint(
            "org_id", "workspace_id", "assessment_id", "report_type", "sha256",
            name="uq_red_team_report_artifact_snapshot",
        ),
        CheckConstraint(
            "report_type IN ('technical','executive')",
            name="ck_red_team_report_artifact_type",
        ),
        CheckConstraint(
            "length(sha256) = 64",
            name="ck_red_team_report_artifact_sha256_length",
        ),
        CheckConstraint(
            "length(signer_id) BETWEEN 1 AND 64",
            name="ck_red_team_report_artifact_signer",
        ),
        Index(
            "ix_red_team_report_artifact_scope_created",
            "org_id", "workspace_id", "assessment_id", "report_type", "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assessment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    report_type: Mapped[str] = mapped_column(String(16), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    signer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    signed_envelope: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RedTeamEvidenceOrphanReview(Base):
    """Append-only founder decision on one exact private object-version candidate."""

    __tablename__ = "red_team_evidence_orphan_reviews"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "candidate_id", "idempotency_key",
            name="uq_red_team_evidence_orphan_review_idempotency",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "candidate_id"],
            [
                "red_team_evidence_orphan_candidates.org_id",
                "red_team_evidence_orphan_candidates.workspace_id",
                "red_team_evidence_orphan_candidates.id",
            ],
            ondelete="RESTRICT",
            name="fk_red_team_evidence_orphan_review_candidate_scope",
        ),
        ForeignKeyConstraint(
            ["reviewed_by_user_id"], ["users.id"],
            ondelete="RESTRICT",
            name="fk_red_team_evidence_orphan_review_actor",
        ),
        CheckConstraint(
            "decision IN ('confirmed_orphan','retain','not_orphan','needs_investigation')",
            name="ck_red_team_evidence_orphan_review_decision",
        ),
        CheckConstraint(
            "length(idempotency_key) BETWEEN 1 AND 128",
            name="ck_red_team_evidence_orphan_review_idempotency",
        ),
        Index(
            "ix_red_team_evidence_orphan_review_candidate_created",
            "org_id", "workspace_id", "candidate_id", "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    candidate_id: Mapped[str] = mapped_column(String(36), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str] = mapped_column(String(500), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    reviewed_by_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
