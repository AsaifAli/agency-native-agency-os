from datetime import datetime, timedelta, timezone
import json
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, EmailStr, Field, computed_field, model_validator
from app.models import DataClass, Role, ApprovalStatus, ExecutionStatus
from app.evaluation.reporting import build_verification_report

class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    org_id: str
    name: str
    created_at: datetime

class AgentCreate(BaseModel):
    workspace_id: str
    name: str = Field(min_length=2, max_length=200)
    department: str = "Engineering"
    instructions: str = ""
    runtime: str = "claude_managed_agents"
    data_class: DataClass = DataClass.synthetic
class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    name: str
    department: str
    runtime: str
    data_class: DataClass
    enabled: bool

class TaskCreate(BaseModel):
    workspace_id: str
    title: str = Field(min_length=2, max_length=300)
    description: str = ""
    milestone_id: str | None = None
class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    title: str
    description: str
    status: str
    milestone_id: str | None = None
    created_at: datetime
    completed_at: datetime | None = None

class ApprovalDecision(BaseModel):
    decision: ApprovalStatus
    note: str = ""
class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    event_type: str
    resource_type: str
    resource_id: str
    actor_user_id: str | None
    payload: dict
    created_at: datetime

class ApprovalCreate(BaseModel):
    workspace_id: str
    action_type: str = Field(min_length=3, max_length=100)
    resource_id: str = Field(min_length=1, max_length=36)
    idempotency_key: str = Field(min_length=8, max_length=160)
    request_payload: dict = Field(default_factory=dict)

class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    action_type: str
    resource_id: str
    status: ApprovalStatus
    request_payload: dict
    requested_by: str
    decision_note: str
    created_at: datetime
    consumed_at: datetime | None = None


class EvaluationRunnerManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: UUID
    commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    environment: Literal["local", "development", "staging"]
    data_class: Literal["synthetic", "public"]
    suite_revision: str = Field(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9._-]+$")
    dataset_revision: str = Field(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9._-]+$")
    started_at: datetime
    finished_at: datetime
    evidence_references: list[str] = Field(min_length=1, max_length=20)
    attestation: dict

    @model_validator(mode="after")
    def validate_window_and_evidence(self):
        for value in (self.started_at, self.finished_at):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("Runner timestamps must be timezone-aware")
        if self.started_at > self.finished_at:
            raise ValueError("Runner start time must not follow finish time")
        now = datetime.now(timezone.utc)
        if self.finished_at > now or self.finished_at < now - timedelta(hours=24):
            raise ValueError("Runner evidence must be recent and cannot be future-dated")
        try:
            if len(json.dumps(self.attestation, separators=(",", ":"), allow_nan=False)) > 16384:
                raise ValueError("Runner attestation exceeds the allowed size")
        except (TypeError, ValueError) as exc:
            raise ValueError("Runner attestation must be bounded JSON") from exc
        if any(not isinstance(ref, str) or not ref.startswith("evidence://") or len(ref) > 512 for ref in self.evidence_references):
            raise ValueError("Runner evidence references must be bounded evidence:// identifiers")
        if len(set(self.evidence_references)) != len(self.evidence_references):
            raise ValueError("Runner evidence references must be unique")
        return self


class EvaluationCreate(BaseModel):
    workspace_id: str
    pack_name: str = Field(min_length=2, max_length=100)
    expected: dict = Field(default_factory=dict)
    actual: dict = Field(default_factory=dict)
    task_id: str | None = None
    runner_manifest: EvaluationRunnerManifest | None = None

class EvaluationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    task_id: str | None
    pack_name: str
    score: float
    passed: bool
    metrics: dict
    gate_results: dict
    evidence_trust: str = "self_reported"
    runner_manifest: dict | None = None
    release_eligible: bool = False
    created_at: datetime

    @computed_field(return_type=dict)
    @property
    def verification_report(self) -> dict:
        return build_verification_report(
            pack_name=self.pack_name,
            score=self.score,
            passed=self.passed,
            gate_results=self.gate_results,
            evidence_trust=self.evidence_trust,
        )


class ProviderOutcomeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=10, max_length=3000)
    rubric: str = Field(min_length=20, max_length=8000)
    max_iterations: int = Field(default=2, ge=1, le=3)


class ExecutionCreate(BaseModel):
    workspace_id: str
    task_id: str
    agent_id: str
    client_runtime_authorization_id: str | None = None
    idempotency_key: str = Field(min_length=8, max_length=160)
    max_attempts: int = Field(default=3, ge=1, le=10)
    provider_outcome: ProviderOutcomeCreate | None = None
    sandbox_code: str | None = Field(default=None, min_length=1, max_length=20000)


class ExecutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workspace_id: str
    task_id: str
    agent_id: str
    runtime: str
    data_class: DataClass
    status: ExecutionStatus
    attempt_count: int
    max_attempts: int
    error_code: str | None
    error_message: str | None
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime
    provider_usage: dict | None = None
