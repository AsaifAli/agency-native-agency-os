"""Revenue and Delivery domain models.

All records are organization- and workspace-scoped. This module is imported by
Alembic's environment so metadata autogeneration sees every model.
"""
import uuid
from decimal import Decimal
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, String, Text,
    UniqueConstraint, CheckConstraint, Numeric,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
import app.security_models  # noqa: F401 — register the machine identity FK target for agent-authored research drafts


def _uid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Client(Base):
    __tablename__ = "clients"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "external_key",
                         name="uq_client_workspace_external_key"),
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_clients_scope_id"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_clients_workspace_scope",
        ),
        Index("ix_clients_scope_status", "org_id", "workspace_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    legal_name: Mapped[str | None] = mapped_column(String(240))
    external_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    industry: Mapped[str] = mapped_column(String(120), default="", server_default="", nullable=False)
    website: Mapped[str] = mapped_column(String(500), default="", server_default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="prospect", server_default="prospect", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)


class Contact(Base):
    __tablename__ = "contacts"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_contacts_scope_id"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_contacts_workspace_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "client_id"],
            ["clients.org_id", "clients.workspace_id", "clients.id"],
            ondelete="RESTRICT", name="fk_contacts_client_scope",
        ),
        Index("ix_contacts_scope_client", "org_id", "workspace_id", "client_id"),
        CheckConstraint("phone_call_consent_status IN ('unknown','pending','granted','withdrawn')", name="ck_contact_phone_call_consent_status"),
        CheckConstraint("phone_call_consent_status != 'granted' OR (length(trim(phone_call_consent_source)) > 0 AND phone_call_consent_recorded_at IS NOT NULL)", name="ck_contact_phone_call_consent_evidence"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    client_id: Mapped[str | None] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    first_name: Mapped[str] = mapped_column(String(120), nullable=False)
    last_name: Mapped[str] = mapped_column(String(120), default="", server_default="", nullable=False)
    email: Mapped[str] = mapped_column(String(320), default="", server_default="", nullable=False)
    phone: Mapped[str] = mapped_column(String(50), default="", server_default="", nullable=False)
    job_title: Mapped[str] = mapped_column(String(160), default="", server_default="", nullable=False)
    source: Mapped[str] = mapped_column(String(120), default="", server_default="", nullable=False)
    consent_status: Mapped[str] = mapped_column(String(32), default="unknown", server_default="unknown", nullable=False)
    phone_call_consent_status: Mapped[str] = mapped_column(String(24), default="unknown", server_default="unknown", nullable=False)
    phone_call_consent_source: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    phone_call_consent_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class ContactActivity(Base):
    """Append-only CRM interaction history; never triggers external communication."""
    __tablename__ = "contact_activities"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_contact_activities_workspace_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "contact_id"],
            ["contacts.org_id", "contacts.workspace_id", "contacts.id"],
            ondelete="CASCADE", name="fk_contact_activities_contact_scope",
        ),
        Index("ix_contact_activities_scope_contact_time", "org_id", "workspace_id", "contact_id", "occurred_at"),
        CheckConstraint("activity_type IN ('note','call','email','meeting','task','status_update')", name="ck_contact_activity_type"),
        CheckConstraint("direction IN ('none','inbound','outbound','internal')", name="ck_contact_activity_direction"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False, index=True)
    activity_type: Mapped[str] = mapped_column(String(24), nullable=False)
    direction: Mapped[str] = mapped_column(String(16), default="none", server_default="none", nullable=False)
    subject: Mapped[str] = mapped_column(String(240), default="", server_default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    outcome: Mapped[str] = mapped_column(String(240), default="", server_default="", nullable=False)
    source_reference: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_leads_scope_id"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_leads_workspace_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "client_id"],
            ["clients.org_id", "clients.workspace_id", "clients.id"],
            ondelete="RESTRICT", name="fk_leads_client_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "contact_id"],
            ["contacts.org_id", "contacts.workspace_id", "contacts.id"],
            ondelete="RESTRICT", name="fk_leads_contact_scope",
        ),
        Index("ix_leads_scope_stage_created", "org_id", "workspace_id", "stage", "created_at"),
        UniqueConstraint("org_id", "workspace_id", "source", "external_key", name="uq_lead_external_source_key"),
        CheckConstraint("score >= 0 AND score <= 100", name="ck_lead_score_range"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    client_id: Mapped[str | None] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    contact_id: Mapped[str | None] = mapped_column(ForeignKey("contacts.id"), nullable=True, index=True)
    company_name: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_name: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    email: Mapped[str] = mapped_column(String(320), default="", server_default="", nullable=False)
    source: Mapped[str] = mapped_column(String(120), default="", server_default="", nullable=False)
    external_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    stage: Mapped[str] = mapped_column(String(32), default="new", server_default="new", nullable=False)
    score: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    qualification_notes: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    suppression_reason: Mapped[str] = mapped_column(String(240), default="", server_default="", nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)


class LeadResearchRecord(Base):
    """Append-only, source-backed research findings prepared by a human or agent."""
    __tablename__ = "lead_research_records"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "lead_id", "id", name="uq_lead_research_scope_lead_id"),
        ForeignKeyConstraint(["org_id", "workspace_id", "lead_id"], ["leads.org_id", "leads.workspace_id", "leads.id"], ondelete="CASCADE", name="fk_lead_research_lead_scope"),
        Index("ix_lead_research_scope_lead_time", "org_id", "workspace_id", "lead_id", "researched_at"),
        CheckConstraint("fit_score BETWEEN 0 AND 100", name="ck_lead_research_fit_score"),
        CheckConstraint("confidence_score BETWEEN 0 AND 100", name="ck_lead_research_confidence_score"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    fit_score: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence_score: Mapped[int] = mapped_column(Integer, nullable=False)
    buying_signals: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    risks: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    source_references: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    researched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)



class LeadAttributionTouchpoint(Base):
    """Immutable, workspace-scoped acquisition and campaign attribution history."""
    __tablename__ = "lead_attribution_touchpoints"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "lead_id"],
            ["leads.org_id", "leads.workspace_id", "leads.id"],
            ondelete="CASCADE",
            name="fk_lead_attribution_lead_scope",
        ),
        UniqueConstraint(
            "org_id", "workspace_id", "lead_id", "idempotency_key",
            name="uq_lead_attribution_idempotency",
        ),
        Index(
            "ix_lead_attribution_scope_lead_time",
            "org_id", "workspace_id", "lead_id", "occurred_at",
        ),
        CheckConstraint("length(trim(source)) > 0", name="ck_lead_attribution_source_nonempty"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    lead_id: Mapped[str] = mapped_column(String(36), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    source: Mapped[str] = mapped_column(String(120), nullable=False)
    medium: Mapped[str] = mapped_column(String(80), nullable=False, default="", server_default="")
    campaign: Mapped[str] = mapped_column(String(160), nullable=False, default="", server_default="")
    campaign_id: Mapped[str] = mapped_column(String(160), nullable=False, default="", server_default="")
    referrer_url: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    landing_page_url: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)

class LeadQualificationAssessment(Base):
    """Evidence-backed lead qualification; founder decision is separate from scoring."""
    __tablename__ = "lead_qualification_assessments"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_lead_qualification_scope_id"),
        UniqueConstraint("org_id", "workspace_id", "lead_id", "id", name="uq_lead_qualification_scope_lead_id"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_lead_qualification_workspace_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "lead_id"],
            ["leads.org_id", "leads.workspace_id", "leads.id"],
            ondelete="CASCADE", name="fk_lead_qualification_lead_scope",
        ),
        CheckConstraint("score BETWEEN 0 AND 100", name="ck_lead_qualification_score"),
        CheckConstraint("confidence_score BETWEEN 0 AND 100", name="ck_lead_qualification_confidence"),
        CheckConstraint(
            "recommendation IN ('qualified','review_required','not_qualified')",
            name="ck_lead_qualification_recommendation",
        ),
        CheckConstraint(
            "decision IS NULL OR decision IN ('accepted','rejected')",
            name="ck_lead_qualification_decision",
        ),
        CheckConstraint(
            "(decision IS NULL AND decided_by_user_id IS NULL AND decided_at IS NULL) OR "
            "(decision IS NOT NULL AND decided_by_user_id IS NOT NULL AND decided_at IS NOT NULL)",
            name="ck_lead_qualification_decision_metadata",
        ),
        Index("ix_lead_qualification_scope_lead_created", "org_id", "workspace_id", "lead_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    lead_id: Mapped[str] = mapped_column(String(36), nullable=False)
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence_score: Mapped[int] = mapped_column(Integer, nullable=False)
    recommendation: Mapped[str] = mapped_column(String(24), nullable=False)
    score_components: Mapped[dict] = mapped_column(JSON, nullable=False)
    decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    rationale: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    decided_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)

class LeadQualificationEvidence(Base):
    """Immutable link from an assessment to same-lead, same-workspace research evidence."""
    __tablename__ = "lead_qualification_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "lead_id", "assessment_id"],
            ["lead_qualification_assessments.org_id",
             "lead_qualification_assessments.workspace_id",
             "lead_qualification_assessments.lead_id",
             "lead_qualification_assessments.id"],
            ondelete="CASCADE", name="fk_lead_qualification_evidence_assessment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "lead_id", "research_record_id"],
            ["lead_research_records.org_id", "lead_research_records.workspace_id",
             "lead_research_records.lead_id", "lead_research_records.id"],
            ondelete="RESTRICT", name="fk_lead_qualification_evidence_research_scope",
        ),
        UniqueConstraint(
            "org_id", "workspace_id", "assessment_id", "research_record_id",
            name="uq_lead_qualification_evidence_pair",
        ),
        UniqueConstraint(
            "org_id", "workspace_id", "assessment_id", "position",
            name="uq_lead_qualification_evidence_position",
        ),
        CheckConstraint("position >= 0", name="ck_lead_qualification_evidence_position"),
        Index("ix_lead_qualification_evidence_research", "org_id", "workspace_id", "research_record_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    lead_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assessment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    research_record_id: Mapped[str] = mapped_column(String(36), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
class OutreachDraft(Base):
    """Agent-prepared communication draft; never sends or schedules a message."""
    __tablename__ = "outreach_drafts"
    __table_args__ = (
        Index("ix_outreach_drafts_scope_status", "org_id", "workspace_id", "status"),
        CheckConstraint("channel IN ('email','linkedin','call_script')", name="ck_outreach_draft_channel"),
        CheckConstraint("status IN ('draft','approved_draft','rejected')", name="ck_outreach_draft_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True)
    contact_id: Mapped[str | None] = mapped_column(ForeignKey("contacts.id", ondelete="SET NULL"), nullable=True, index=True)
    channel: Mapped[str] = mapped_column(String(24), nullable=False)
    subject: Mapped[str] = mapped_column(String(240), default="", server_default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    personalization_basis: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    source_research_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft", nullable=False)
    reviewed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    promoted_lead_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class Opportunity(Base):
    __tablename__ = "opportunities"
    __table_args__ = (
        Index("ix_opportunities_scope_stage", "org_id", "workspace_id", "stage"),
        CheckConstraint("amount_minor >= 0", name="ck_opportunity_amount_nonnegative"),
        CheckConstraint("probability >= 0 AND probability <= 100", name="ck_opportunity_probability_range"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    client_id: Mapped[str | None] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    lead_id: Mapped[str | None] = mapped_column(ForeignKey("leads.id"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), default="qualification", server_default="qualification", nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="INR", server_default="INR", nullable=False)
    probability: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    expected_close_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        Index("ix_projects_scope_status", "org_id", "workspace_id", "status"),
        Index("uq_projects_scope_id", "org_id", "workspace_id", "id", unique=True),
        UniqueConstraint("org_id", "workspace_id", "id", "client_id", name="uq_projects_scope_client"),
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_projects_scope_id_requirement"),
        CheckConstraint("budget_minor >= 0", name="ck_project_budget_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    client_id: Mapped[str | None] = mapped_column(ForeignKey("clients.id"), nullable=True, index=True)
    opportunity_id: Mapped[str | None] = mapped_column(ForeignKey("opportunities.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="planned", server_default="planned", nullable=False)
    priority: Mapped[str] = mapped_column(String(16), default="normal", server_default="normal", nullable=False)
    budget_minor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    contract_value_minor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    estimated_hours: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="INR", server_default="INR", nullable=False)
    start_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)

class Milestone(Base):
    __tablename__ = "milestones"
    __table_args__ = (
        Index("uq_milestones_scope_id", "org_id", "workspace_id", "id", unique=True),
        UniqueConstraint(
            "org_id", "workspace_id", "project_id", "id",
            name="uq_milestones_scope_project_id",
        ),
        Index("ix_milestones_scope_project", "org_id", "workspace_id", "project_id"),
        CheckConstraint("sort_order >= 0", name="ck_milestone_sort_order_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", server_default="pending", nullable=False)
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class ProjectOutcome(Base):
    """Agreed client outcome and delivery-acceptance contract for a project."""
    __tablename__ = "project_outcomes"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_project_outcomes_scope_id"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_project_outcomes_workspace_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id"],
            ondelete="CASCADE", name="fk_project_outcomes_project_scope",
        ),
        Index("ix_project_outcomes_scope_project", "org_id", "workspace_id", "project_id"),
        CheckConstraint("direction IN ('increase','decrease')", name="ck_project_outcome_direction"),
        CheckConstraint("delivery_acceptance_status IN ('pending','accepted','rejected')",
                        name="ck_project_outcome_acceptance_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    problem_statement: Mapped[str] = mapped_column(Text, nullable=False)
    desired_outcome: Mapped[str] = mapped_column(Text, nullable=False)
    metric_name: Mapped[str] = mapped_column(String(160), nullable=False)
    metric_unit: Mapped[str] = mapped_column(String(64), nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    baseline_value: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    target_value: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    target_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    measurement_method: Mapped[str] = mapped_column(Text, nullable=False)
    acceptance_criteria: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    delivery_acceptance_status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending", nullable=False)
    acceptance_results: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    acceptance_note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    decided_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)


class OutcomeMeasurement(Base):
    """Append-only, source-backed observation of a client outcome metric."""
    __tablename__ = "outcome_measurements"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_outcome_measurements_scope_id"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_outcome_measurements_workspace_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "outcome_id"],
            ["project_outcomes.org_id", "project_outcomes.workspace_id", "project_outcomes.id"],
            ondelete="CASCADE", name="fk_outcome_measurements_outcome_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "supporting_evaluation_run_id"],
            ["evaluation_runs.org_id", "evaluation_runs.workspace_id", "evaluation_runs.id"],
            ondelete="RESTRICT", name="fk_outcome_measurements_evaluation_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "milestone_id"],
            ["milestones.org_id", "milestones.workspace_id", "milestones.id"],
            ondelete="RESTRICT", name="fk_outcome_measurements_milestone_scope",
        ),
        Index("ix_outcome_measurements_scope_outcome_time", "org_id", "workspace_id", "outcome_id", "measured_at"),
        CheckConstraint("source_type IN ('agency_measured','client_reported','system_measured')",
                        name="ck_outcome_measurement_source_type"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    outcome_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    value: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_reference: Mapped[str] = mapped_column(String(240), nullable=False)
    evidence_summary: Mapped[str] = mapped_column(Text, nullable=False)
    supporting_evaluation_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    milestone_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class LeadResearchDraft(Base):
    """Public-source lead research captured by agents for founder review."""
    __tablename__ = "lead_research_drafts"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_lead_research_drafts_scope_id"),
        UniqueConstraint("org_id", "workspace_id", "idempotency_key", name="uq_lead_research_draft_idempotency"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"],
            ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE",
            name="fk_lead_research_drafts_workspace_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "machine_identity_id"],
            ["machine_identities.org_id", "machine_identities.workspace_id", "machine_identities.id"],
            ondelete="RESTRICT",
            name="fk_lead_research_drafts_machine_identity_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "promoted_lead_id"],
            ["leads.org_id", "leads.workspace_id", "leads.id"],
            ondelete="RESTRICT",
            name="fk_lead_research_drafts_promoted_lead_scope",
        ),
        CheckConstraint("fit_score BETWEEN 0 AND 100", name="ck_lead_research_draft_fit_score"),
        CheckConstraint("confidence_score BETWEEN 0 AND 100", name="ck_lead_research_draft_confidence_score"),
        CheckConstraint("status IN ('pending_review','approved','rejected','promoted')", name="ck_lead_research_draft_status"),
        Index("ix_lead_research_drafts_scope_status_created", "org_id", "workspace_id", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    machine_identity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    company_name: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    source_references: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    fit_score: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence_score: Mapped[int] = mapped_column(Integer, nullable=False)
    buying_signals: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    risks: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending_review", server_default="pending_review", nullable=False)
    review_note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    reviewed_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    promoted_lead_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class QAIssue(Base):
    """Workspace-scoped QA defect; lifecycle changes are recorded in audit_events."""
    __tablename__ = "qa_issues"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_qa_issues_scope_id"),
        UniqueConstraint(
            "org_id", "workspace_id", "project_id", "id",
            name="uq_qa_issues_scope_project_id",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_qa_issues_workspace_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id"],
            ondelete="CASCADE", name="fk_qa_issues_project_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "task_id"],
            ["tasks.org_id", "tasks.workspace_id", "tasks.id"],
            ondelete="RESTRICT", name="fk_qa_issues_task_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "retest_evaluation_run_id"],
            ["evaluation_runs.org_id", "evaluation_runs.workspace_id", "evaluation_runs.id"],
            ondelete="RESTRICT", name="fk_qa_issues_retest_evaluation_scope",
        ),
        Index("ix_qa_issues_scope_status_severity", "org_id", "workspace_id", "status", "severity"),
        Index("ix_qa_issues_scope_project", "org_id", "workspace_id", "project_id"),
        CheckConstraint(
            "severity IN ('blocker','critical','major','minor','cosmetic')",
            name="ck_qa_issue_severity",
        ),
        CheckConstraint(
            "status IN ('open','triaged','in_progress','fixed','retest','closed')",
            name="ck_qa_issue_status",
        ),
        CheckConstraint(
            "status != 'closed' OR (retest_evaluation_run_id IS NOT NULL AND retest_evidence_trust IS NOT NULL)",
            name="ck_qa_issue_closed_requires_retest",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="major", server_default="major", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="open", server_default="open", nullable=False)
    reproducible_steps: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    expected_result: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    actual_result: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    evidence_references: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    assigned_to_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retest_evaluation_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    retest_evidence_trust: Mapped[str | None] = mapped_column(String(32), nullable=True)
    fixed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)

class ProjectRequirement(Base):
    """Current requirement registry entry; normative history lives in revisions."""
    __tablename__ = "project_requirements"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "project_id", "id",
            name="uq_project_requirements_scope_project_id",
        ),
        UniqueConstraint(
            "org_id", "workspace_id", "project_id", "requirement_key",
            name="uq_project_requirements_project_key",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id"],
            ondelete="CASCADE", name="fk_project_requirements_project_scope",
        ),
        CheckConstraint(
            "status IN ('draft','approved','implemented','verified','waived')",
            name="ck_project_requirement_status",
        ),
        CheckConstraint("current_revision >= 1", name="ck_project_requirement_revision_positive"),
        CheckConstraint("length(trim(requirement_key)) > 0", name="ck_project_requirement_key_nonempty"),
        Index("ix_project_requirements_scope_status", "org_id", "workspace_id", "project_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    requirement_key: Mapped[str] = mapped_column(String(80), nullable=False)
    current_revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft", nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)


class ProjectRequirementRevision(Base):
    """Append-only snapshot of normative requirement content."""
    __tablename__ = "project_requirement_revisions"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "requirement_id", "revision_number",
            name="uq_project_requirement_revision_number",
        ),
        UniqueConstraint(
            "org_id", "workspace_id", "project_id", "requirement_id",
            name="uq_project_requirement_revision_scope_id",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "requirement_id"],
            [
                "project_requirements.org_id", "project_requirements.workspace_id",
                "project_requirements.project_id", "project_requirements.id",
            ],
            ondelete="RESTRICT", name="fk_project_requirement_revision_requirement_scope",
        ),
        CheckConstraint("revision_number >= 1", name="ck_project_requirement_revision_positive"),
        CheckConstraint("priority IN ('low','normal','high','critical')", name="ck_project_requirement_revision_priority"),
        Index("ix_project_requirement_revisions_history", "org_id", "workspace_id", "requirement_id", "revision_number"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    requirement_id: Mapped[str] = mapped_column(String(36), nullable=False)
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    priority: Mapped[str] = mapped_column(String(16), default="normal", server_default="normal", nullable=False)
    category: Mapped[str] = mapped_column(String(80), default="functional", server_default="functional", nullable=False)
    acceptance_criteria: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    change_reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RequirementTaskLink(Base):
    """Project-consistent requirement-to-task edge, via the task's project milestone."""
    __tablename__ = "requirement_task_links"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "requirement_id", "task_id",
            name="uq_requirement_task_link_pair",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "requirement_id"],
            [
                "project_requirements.org_id", "project_requirements.workspace_id",
                "project_requirements.project_id", "project_requirements.id",
            ],
            ondelete="CASCADE", name="fk_requirement_task_link_requirement_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "milestone_id"],
            ["milestones.org_id", "milestones.workspace_id", "milestones.project_id", "milestones.id"],
            ondelete="RESTRICT", name="fk_requirement_task_link_milestone_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "milestone_id", "task_id"],
            ["tasks.org_id", "tasks.workspace_id", "tasks.milestone_id", "tasks.id"],
            ondelete="RESTRICT", name="fk_requirement_task_link_task_milestone_scope",
        ),
        Index("ix_requirement_task_links_scope_task", "org_id", "workspace_id", "task_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    requirement_id: Mapped[str] = mapped_column(String(36), nullable=False)
    milestone_id: Mapped[str] = mapped_column(String(36), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RequirementQAIssueLink(Base):
    """Traceability edge to a QA defect; QA remains lifecycle authority."""
    __tablename__ = "requirement_qa_issue_links"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "requirement_id", "qa_issue_id",
            name="uq_requirement_qa_issue_link_pair",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "requirement_id"],
            [
                "project_requirements.org_id", "project_requirements.workspace_id",
                "project_requirements.project_id", "project_requirements.id",
            ],
            ondelete="CASCADE", name="fk_requirement_qa_link_requirement_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "qa_issue_id"],
            ["qa_issues.org_id", "qa_issues.workspace_id", "qa_issues.project_id", "qa_issues.id"],
            ondelete="RESTRICT", name="fk_requirement_qa_link_issue_scope",
        ),
        Index("ix_requirement_qa_issue_links_scope_issue", "org_id", "workspace_id", "qa_issue_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    requirement_id: Mapped[str] = mapped_column(String(36), nullable=False)
    qa_issue_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class RequirementEvaluationLink(Base):
    """Traceability edge only; does not confer trusted-evidence status."""
    __tablename__ = "requirement_evaluation_links"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "requirement_id", "evaluation_run_id",
            name="uq_requirement_evaluation_link_pair",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "requirement_id"],
            [
                "project_requirements.org_id", "project_requirements.workspace_id",
                "project_requirements.project_id", "project_requirements.id",
            ],
            ondelete="CASCADE", name="fk_requirement_eval_link_requirement_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "requirement_id", "task_id"],
            [
                "requirement_task_links.org_id", "requirement_task_links.workspace_id",
                "requirement_task_links.requirement_id", "requirement_task_links.task_id",
            ],
            ondelete="RESTRICT", name="fk_requirement_eval_link_task_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "evaluation_run_id", "task_id"],
            ["evaluation_runs.org_id", "evaluation_runs.workspace_id", "evaluation_runs.id", "evaluation_runs.task_id"],
            ondelete="RESTRICT", name="fk_requirement_eval_link_evaluation_task_scope",
        ),
        Index("ix_requirement_evaluation_links_scope_eval", "org_id", "workspace_id", "evaluation_run_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    requirement_id: Mapped[str] = mapped_column(String(36), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), nullable=False)
    evaluation_run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)

