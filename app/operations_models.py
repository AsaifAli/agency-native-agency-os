"""Lightweight delivery operations: playbooks, scope control, time and costs."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON,
    String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def _uid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ServicePlaybook(Base):
    __tablename__ = "service_playbooks"
    __table_args__ = (
        Index("ix_playbooks_scope_status", "org_id", "workspace_id", "status"),
        CheckConstraint("status IN ('draft','active','retired')", name="ck_playbook_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    service_line: Mapped[str] = mapped_column(String(80), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="draft", server_default="draft", nullable=False)
    workflow: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    required_inputs: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    deliverables: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    acceptance_criteria: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    security_checks: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)


class ServiceOffering(Base):
    """Founder-managed service catalogue entry; not a customer contract or commitment."""
    __tablename__ = "service_offerings"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "code", "version", name="uq_service_offering_workspace_code_version"),
        Index("ix_service_offerings_scope_status", "org_id", "workspace_id", "status"),
        CheckConstraint("status IN ('draft','active','retired')", name="ck_service_offering_status"),
        CheckConstraint("pricing_model IN ('fixed','hourly','retainer','custom')", name="ck_service_offering_pricing_model"),
        CheckConstraint("indicative_price_minor IS NULL OR indicative_price_minor >= 0", name="ck_service_offering_price_nonnegative"),
        CheckConstraint("typical_duration_days >= 0 AND typical_duration_days <= 3650", name="ck_service_offering_duration"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(60), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    service_line: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    pricing_model: Mapped[str] = mapped_column(String(24), nullable=False)
    indicative_price_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default="INR", server_default="INR", nullable=False)
    typical_duration_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    target_outcomes: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    deliverables: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    required_inputs: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    exclusions: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="draft", server_default="draft", nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)


class Proposal(Base):
    """Internal proposal draft; approval is required before it can be treated as approved pricing."""
    __tablename__ = "proposals"
    __table_args__ = (
        Index("ix_proposals_scope_status", "org_id", "workspace_id", "status"),
        CheckConstraint("status IN ('draft','pending_approval','approved','rejected','withdrawn')", name="ck_proposal_status"),
        CheckConstraint("amount_minor >= 0", name="ck_proposal_amount_nonnegative"),
        CheckConstraint("validity_days >= 1 AND validity_days <= 180", name="ck_proposal_validity_days"),
        CheckConstraint("engagement_type IN ('one_time','retainer')", name="ck_proposal_engagement_type"),
        CheckConstraint("billing_frequency IN ('one_time','monthly','quarterly','annual')", name="ck_proposal_billing_frequency"),
        CheckConstraint("(engagement_type = 'one_time' AND billing_frequency = 'one_time' AND term_months IS NULL AND included_hours_per_period IS NULL AND rollover_hours = false AND auto_renew = false) OR (engagement_type = 'retainer' AND billing_frequency IN ('monthly','quarterly','annual') AND term_months BETWEEN 1 AND 60 AND included_hours_per_period IS NOT NULL AND included_hours_per_period >= 0)", name="ck_proposal_engagement_terms"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    opportunity_id: Mapped[str] = mapped_column(ForeignKey("opportunities.id", ondelete="RESTRICT"), nullable=False, index=True)
    service_offering_id: Mapped[str | None] = mapped_column(ForeignKey("service_offerings.id", ondelete="RESTRICT"), nullable=True, index=True)
    service_offering_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    service_line: Mapped[str] = mapped_column(String(120), nullable=False)
    scope_summary: Mapped[str] = mapped_column(Text, nullable=False)
    deliverables: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    assumptions: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    exclusions: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    validity_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30", nullable=False)
    engagement_type: Mapped[str] = mapped_column(String(24), default="one_time", server_default="one_time", nullable=False)
    billing_frequency: Mapped[str] = mapped_column(String(24), default="one_time", server_default="one_time", nullable=False)
    term_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    included_hours_per_period: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rollover_hours: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    support_response_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft", nullable=False)
    approval_id: Mapped[str | None] = mapped_column(ForeignKey("approvals.id"), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)


class ContractRecord(Base):
    """Internal contract register. Executed status requires recorded signed evidence."""
    __tablename__ = "contract_records"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "contract_number", name="uq_contract_number_workspace"),
        Index("ix_contract_records_scope_status", "org_id", "workspace_id", "status"),
        CheckConstraint("status IN ('draft','pending_approval','executed','rejected','terminated')", name="ck_contract_record_status"),
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_contract_records_scope_id"),
        UniqueConstraint("org_id", "workspace_id", "id", "client_id", name="uq_contract_records_scope_client"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "client_id"],
            ["clients.org_id", "clients.workspace_id", "clients.id"],
            ondelete="RESTRICT", name="fk_contract_records_client_scope",
        ),
        CheckConstraint("amount_minor >= 0", name="ck_contract_record_amount_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False, index=True)
    proposal_id: Mapped[str] = mapped_column(ForeignKey("proposals.id", ondelete="RESTRICT"), nullable=False, index=True)
    contract_number: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    terms_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft", nullable=False)
    approval_id: Mapped[str | None] = mapped_column(ForeignKey("approvals.id"), nullable=True)
    signed_reference: Mapped[str] = mapped_column(String(240), default="", server_default="", nullable=False)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)

class ClientOnboarding(Base):
    """Internal client handoff, gated by an executed contract and delivery approval."""
    __tablename__ = "client_onboardings"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "contract_id", name="uq_onboarding_contract"),
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_client_onboardings_scope_id"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "client_id"],
            ["clients.org_id", "clients.workspace_id", "clients.id"],
            ondelete="RESTRICT", name="fk_onboardings_client_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "contract_id", "client_id"],
            ["contract_records.org_id", "contract_records.workspace_id", "contract_records.id", "contract_records.client_id"],
            ondelete="RESTRICT", name="fk_onboardings_contract_client_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "client_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id", "projects.client_id"],
            ondelete="RESTRICT", name="fk_onboardings_project_client_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "approval_id"],
            ["approvals.org_id", "approvals.workspace_id", "approvals.id"],
            ondelete="RESTRICT", name="fk_onboardings_approval_scope",
        ),
        Index("ix_client_onboardings_scope_status", "org_id", "workspace_id", "status"),
        CheckConstraint("status IN ('preparing','pending_approval','active','paused','completed','cancelled')", name="ck_client_onboarding_status"),
        CheckConstraint("budget_minor >= 0 AND estimated_hours >= 0", name="ck_onboarding_project_plan_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False, index=True)
    contract_id: Mapped[str] = mapped_column(ForeignKey("contract_records.id", ondelete="RESTRICT"), nullable=False, index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(24), default="preparing", server_default="preparing", nullable=False)
    approval_id: Mapped[str | None] = mapped_column(ForeignKey("approvals.id"), nullable=True)
    activation_plan: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    project_name: Mapped[str] = mapped_column(String(240), default="", server_default="", nullable=False)
    budget_minor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    estimated_hours: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activated_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)

class OnboardingChecklistItem(Base):
    __tablename__ = "onboarding_checklist_items"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "onboarding_id", "code", name="uq_onboarding_item_code"),
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_onboarding_checklist_scope_id"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "onboarding_id"],
            ["client_onboardings.org_id", "client_onboardings.workspace_id", "client_onboardings.id"],
            ondelete="CASCADE", name="fk_onboarding_checklist_parent_scope",
        ),
        Index("ix_onboarding_items_scope_status", "org_id", "workspace_id", "onboarding_id", "status"),
        CheckConstraint("status IN ('open','completed','waived')", name="ck_onboarding_item_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    onboarding_id: Mapped[str] = mapped_column(ForeignKey("client_onboardings.id", ondelete="CASCADE"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open", nullable=False)
    completion_note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    completed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    waived_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    waived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)

class InvoiceRecord(Base):
    """Founder-governed invoice register; this model never issues a payment or sends an invoice."""
    __tablename__ = "invoice_records"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "invoice_number", name="uq_invoice_number_workspace"),
        UniqueConstraint("org_id", "workspace_id", "external_reference", name="uq_invoice_external_reference"),
        UniqueConstraint("org_id", "workspace_id", "retainer_period_id", name="uq_invoice_retainer_period"),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "contract_id", "client_id"],
            ["contract_records.org_id", "contract_records.workspace_id", "contract_records.id", "contract_records.client_id"],
            ondelete="RESTRICT", name="fk_invoice_records_contract_client_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "client_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id", "projects.client_id"],
            ondelete="RESTRICT", name="fk_invoice_records_project_client_scope",
        ),
        Index("ix_invoice_records_scope_status", "org_id", "workspace_id", "status"),
        CheckConstraint("status IN ('draft','pending_approval','issued','partially_paid','paid','rejected','cancelled')", name="ck_invoice_record_status"),
        CheckConstraint("amount_minor > 0 AND paid_minor >= 0 AND paid_minor <= amount_minor", name="ck_invoice_amount_paid_range"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False, index=True)
    contract_id: Mapped[str] = mapped_column(ForeignKey("contract_records.id", ondelete="RESTRICT"), nullable=False, index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"), nullable=True, index=True)
    retainer_period_id: Mapped[str | None] = mapped_column(ForeignKey("retainer_service_periods.id", ondelete="RESTRICT"), nullable=True, index=True)
    invoice_number: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    line_items: Mapped[list] = mapped_column(JSON, nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    paid_minor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    due_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft", nullable=False)
    approval_id: Mapped[str | None] = mapped_column(ForeignKey("approvals.id"), nullable=True)
    external_reference: Mapped[str | None] = mapped_column(String(240), nullable=True)
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    issued_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)

    @property
    def outstanding_minor(self) -> int:
        return self.amount_minor - self.paid_minor

class PaymentReceipt(Base):
    """Append-only evidence of funds received; it does not initiate or move money."""
    __tablename__ = "payment_receipts"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "external_reference", name="uq_payment_receipt_reference"),
        Index("ix_payment_receipts_invoice_paid", "org_id", "workspace_id", "invoice_id", "paid_at"),
        CheckConstraint("amount_minor > 0", name="ck_payment_receipt_amount_positive"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoice_records.id", ondelete="RESTRICT"), nullable=False, index=True)
    external_reference: Mapped[str] = mapped_column(String(240), nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    payment_method: Mapped[str] = mapped_column(String(40), nullable=False)
    source: Mapped[str] = mapped_column(String(80), nullable=False)
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    recorded_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class ScopeChangeRequest(Base):
    __tablename__ = "scope_change_requests"
    __table_args__ = (
        Index("ix_scope_changes_project_status", "org_id", "workspace_id", "project_id", "status"),
        CheckConstraint("status IN ('pending_approval','approved','rejected')", name="ck_scope_change_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    impact_summary: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    estimated_hours_delta: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    budget_delta_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    contract_value_delta_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    schedule_days_delta: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending_approval", server_default="pending_approval")
    requested_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    decided_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    approval_id: Mapped[str | None] = mapped_column(ForeignKey("approvals.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))



class RetainerServicePeriod(Base):
    """Immutable commercial-period boundaries with founder-closed usage snapshots."""
    __tablename__ = "retainer_service_periods"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "contract_id", "period_number", name="uq_retainer_period_number"),
        Index("ix_retainer_period_project_window", "org_id", "workspace_id", "project_id", "starts_at", "ends_at"),
        CheckConstraint("period_number BETWEEN 1 AND 60", name="ck_retainer_period_number"),
        CheckConstraint("included_hours >= 0 AND rollover_in_hours >= 0", name="ck_retainer_period_allowance"),
        CheckConstraint("used_minutes >= 0 AND overage_minutes >= 0", name="ck_retainer_period_usage"),
        CheckConstraint("status IN ('open','closed')", name="ck_retainer_period_status"),
        CheckConstraint("ends_at > starts_at", name="ck_retainer_period_dates"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    contract_id: Mapped[str] = mapped_column(ForeignKey("contract_records.id", ondelete="RESTRICT"), nullable=False, index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"), nullable=False, index=True)
    period_number: Mapped[int] = mapped_column(Integer, nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    included_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    rollover_in_hours: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    used_minutes: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    overage_minutes: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open", nullable=False)
    closed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class TimeEntry(Base):
    __tablename__ = "time_entries"
    __table_args__ = (
        Index("ix_time_entries_project_date", "org_id", "workspace_id", "project_id", "started_at"),
        CheckConstraint("duration_minutes > 0 AND duration_minutes <= 1440", name="ck_time_entry_duration"),
        CheckConstraint("hourly_cost_minor >= 0", name="ck_time_entry_cost_rate"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    billable: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1", nullable=False)
    hourly_cost_minor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class ProjectCost(Base):
    __tablename__ = "project_costs"
    __table_args__ = (
        Index("ix_project_costs_project_date", "org_id", "workspace_id", "project_id", "incurred_at"),
        CheckConstraint("amount_minor >= 0", name="ck_project_cost_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), nullable=False, index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    incurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class SupportCase(Base):
    """Workspace-scoped client support case; SLA response time is snapshotted from its executed contract."""
    __tablename__ = "support_cases"
    __table_args__ = (
        UniqueConstraint("org_id", "workspace_id", "id", name="uq_support_cases_scope_id"),
        ForeignKeyConstraint(["org_id", "workspace_id", "client_id"], ["clients.org_id", "clients.workspace_id", "clients.id"], ondelete="RESTRICT", name="fk_support_cases_client_scope"),
        ForeignKeyConstraint(["org_id", "workspace_id", "contract_id", "client_id"], ["contract_records.org_id", "contract_records.workspace_id", "contract_records.id", "contract_records.client_id"], ondelete="RESTRICT", name="fk_support_cases_contract_client_scope"),
        ForeignKeyConstraint(["org_id", "workspace_id", "project_id", "client_id"], ["projects.org_id", "projects.workspace_id", "projects.id", "projects.client_id"], ondelete="RESTRICT", name="fk_support_cases_project_client_scope"),
        ForeignKeyConstraint(["org_id", "workspace_id", "task_id"], ["tasks.org_id", "tasks.workspace_id", "tasks.id"], ondelete="RESTRICT", name="fk_support_cases_task_scope"),
        Index("ix_support_cases_scope_status_priority", "org_id", "workspace_id", "status", "priority"),
        Index("ix_support_cases_scope_response_due", "org_id", "workspace_id", "response_due_at"),
        CheckConstraint("status IN ('open','in_progress','waiting_on_client','resolved','closed')", name="ck_support_case_status"),
        CheckConstraint("priority IN ('low','normal','high','urgent')", name="ck_support_case_priority"),
        CheckConstraint("response_sla_hours IS NULL OR response_sla_hours BETWEEN 1 AND 720", name="ck_support_case_sla_hours"),
        CheckConstraint("escalation_level BETWEEN 0 AND 3", name="ck_support_case_escalation_level"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    contract_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    project_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    task_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), default="normal", server_default="normal", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="open", server_default="open", nullable=False)
    assigned_to_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    escalation_level: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    escalation_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    escalated_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    response_sla_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_response_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)


class SupportCaseMessage(Base):
    """Internal note or recorded/draft client communication; never sends externally."""
    __tablename__ = "support_case_messages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "workspace_id", "case_id"],
            ["support_cases.org_id", "support_cases.workspace_id", "support_cases.id"],
            ondelete="CASCADE", name="fk_support_case_messages_case_scope",
        ),
        Index("ix_support_case_messages_scope_case_created", "org_id", "workspace_id", "case_id", "created_at"),
        CheckConstraint("kind IN ('internal_note','client_inbound','outbound_draft','outbound_sent')", name="ck_support_case_message_kind"),
        CheckConstraint("delivery_status IN ('recorded','draft')", name="ck_support_case_message_delivery_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    case_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_status: Mapped[str] = mapped_column(String(16), default="recorded", server_default="recorded", nullable=False)
    external_reference: Mapped[str | None] = mapped_column(String(240), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)

class OperationalAlert(Base):
    """Durable, deduplicated operational condition; not a client support case."""
    __tablename__ = "operational_alerts"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "workspace_id", "source", "alert_key",
            name="uq_operational_alert_workspace_identity",
        ),
        UniqueConstraint(
            "org_id", "workspace_id", "id",
            name="uq_operational_alert_scope_id",
        ),
        ForeignKeyConstraint(
            ["org_id", "workspace_id"],
            ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE",
            name="fk_operational_alert_workspace_scope",
        ),
        CheckConstraint(
            "source IN ('outbox')",
            name="ck_operational_alert_source",
        ),
        CheckConstraint(
            "alert_key IN ('pending_age_exceeded','expired_leases_detected',"
            "'dead_letter_threshold_exceeded','exhausted_pending_detected')",
            name="ck_operational_alert_key",
        ),
        CheckConstraint(
            "severity IN ('warning','critical')",
            name="ck_operational_alert_severity",
        ),
        CheckConstraint(
            "status IN ('active','acknowledged','resolved')",
            name="ck_operational_alert_status",
        ),
        CheckConstraint(
            "status != 'acknowledged' OR (acknowledged_by_user_id IS NOT NULL AND acknowledged_at IS NOT NULL)",
            name="ck_operational_alert_acknowledgement_evidence",
        ),
        CheckConstraint(
            "(status = 'resolved' AND resolved_at IS NOT NULL) OR "
            "(status IN ('active','acknowledged') AND resolved_at IS NULL)",
            name="ck_operational_alert_resolution_timestamp",
        ),
        CheckConstraint(
            "occurrence_count >= 1",
            name="ck_operational_alert_occurrence_count",
        ),
        Index(
            "ix_operational_alerts_scope_status_last_seen",
            "org_id", "workspace_id", "status", "last_observed_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    alert_key: Mapped[str] = mapped_column(String(80), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="warning", server_default="warning", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active", nullable=False)
    facts: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acknowledged_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now, nullable=False)
