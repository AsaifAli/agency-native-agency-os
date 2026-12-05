"""Private AI business workflows: durable OS records, no model/runtime ownership."""
from datetime import datetime, timedelta, timezone
import hashlib
import re
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.auth import Principal, get_principal, has_founder_authority, require_membership, require_workspace_access_from_context
from app.db import get_db
from app.data_protection import DataProtectionBlocked, sanitize_text, protect_untrusted_payload
from app.audit import record_event
from app.models import Role, Approval, Workspace, Execution, ExecutionStatus, Agent, AgentVersion
from app.domain_models import Client, Lead, Opportunity, Project
from app.operations_models import Proposal, InvoiceRecord
from app.private_ops_models import KnowledgeItem, BusinessDraft, LearningCandidate, LearningOutcome, SkillEvolutionProposal
from app.agent_registry_service import create_agent_version, activate_agent_version
from app.business_workflows import verify_business_sources

router = APIRouter(prefix="/v1/orgs/{org_id}", tags=["private-operations"])
WRITERS = {Role.owner, Role.admin, Role.operator}

def _access(db: Session, org_id: str, workspace_id: str, principal: Principal, write: bool = False) -> None:
    role = require_membership(org_id, principal, db)
    if write and role not in WRITERS and not has_founder_authority(db, org_id, principal.user.id):
        raise HTTPException(403, "Workspace writer role required")
    require_workspace_access_from_context(org_id, workspace_id, db)

def _safe(value: str, limit: int = 30000) -> str:
    try:
        clean, _ = sanitize_text(value)
    except DataProtectionBlocked as exc:
        raise HTTPException(422, "Content contains a prohibited secret or invalid data") from exc
    if len(clean) > limit: raise HTTPException(422, "Content exceeds the allowed length")
    return clean

class KnowledgeCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    client_id: str | None = Field(default=None, max_length=36)
    key: str = Field(min_length=2, max_length=160, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/-]*$")
    title: str = Field(min_length=2, max_length=240)
    content: str = Field(min_length=1, max_length=30000)
    source_type: str = Field(pattern=r"^(founder_note|document|meeting|project|crm|policy)$")
    source_reference: str = Field(min_length=2, max_length=240)
    classification: str = Field(default="internal", pattern=r"^(public|internal|confidential|restricted)$")
    effective_from: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    effective_until: datetime | None = None
    retention_policy: str = Field(default="standard", pattern=r"^(standard|contractual|legal_hold)$")
    retention_until: datetime | None = None

    @model_validator(mode="after")
    def validate_effective_window(self):
        if self.effective_from and self.effective_until and self.effective_until < self.effective_from:
            raise ValueError("effective_until must not precede effective_from")
        return self


class LearningCandidateCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    title: str = Field(min_length=3, max_length=240)
    content: str = Field(min_length=10, max_length=12000)
    evidence_summary: str = Field(min_length=10, max_length=6000)
    source_type: str = Field(pattern=r"^execution$")
    source_reference: str = Field(min_length=3, max_length=240)
    confidence: float = Field(ge=0, le=1)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=160)



class LearningOutcomeCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    execution_id: str = Field(min_length=36, max_length=36)
    outcome_key: str = Field(min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9._-]+$")
    score: float = Field(ge=0, le=1)
    evidence_reference: str = Field(min_length=3, max_length=240)
    idempotency_key: str = Field(min_length=8, max_length=160)


class SkillEvolutionProposalCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    candidate_id: str = Field(min_length=36, max_length=36)
    agent_id: str = Field(min_length=36, max_length=36)
    proposed_instructions: str = Field(min_length=20, max_length=50000)
    rationale: str = Field(min_length=10, max_length=2000)
    idempotency_key: str = Field(min_length=8, max_length=160)


class SkillEvolutionReview(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    decision: str = Field(pattern=r"^(approve|reject)$")


def _skill_evolution_out(item: SkillEvolutionProposal) -> dict:
    return {
        "id": item.id, "candidate_id": item.candidate_id, "agent_id": item.agent_id,
        "base_version_id": item.base_version_id, "resulting_version_id": item.resulting_version_id,
        "status": item.status, "rationale": item.rationale,
        "created_at": item.created_at, "reviewed_at": item.reviewed_at,
    }

class LearningCandidateReview(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    decision: str = Field(pattern=r"^(approve|reject)$")


def _learning_candidate_out(item: LearningCandidate) -> dict:
    return {
        "id": item.id, "workspace_id": item.workspace_id, "title": item.title,
        "content": item.content, "evidence_summary": item.evidence_summary,
        "source_type": item.source_type, "source_reference": item.source_reference,
        "data_class": item.data_class, "confidence": item.confidence,
        "scope": "workspace", "provenance_status": "source_record_verified", "status": item.status,
        "knowledge_item_id": item.knowledge_item_id, "created_by": item.created_by,
        "reviewed_by": item.reviewed_by, "reviewed_at": item.reviewed_at,
        "created_at": item.created_at,
    }


class WorkspaceBody(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)

class DraftCreate(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    kind: str = Field(pattern=r"^(front_desk|meeting_proposal|receivable_followup)$")
    source_refs: list[dict] = Field(min_length=1, max_length=20)
    content: dict

class DraftReview(BaseModel):
    workspace_id: str
    decision: str = Field(pattern=r"^(reviewed|rejected)$")

def _knowledge_out(item):
    return {"id": item.id, "workspace_id": item.workspace_id, "key": item.key, "version": item.version,
        "title": item.title, "content": item.content, "source_type": item.source_type,
        "source_reference": item.source_reference, "classification": item.classification,
        "client_id": item.client_id, "owner_user_id": item.owner_user_id,
        "effective_from": item.effective_from, "effective_until": item.effective_until,
        "retention_policy": item.retention_policy, "retention_until": item.retention_until,
        "status": item.status, "supersedes_id": item.supersedes_id,
        "approved_by": item.approved_by, "approved_at": item.approved_at, "created_at": item.created_at}

@router.post("/knowledge", status_code=201)
def create_knowledge(body: KnowledgeCreate, org_id: str, db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, body.workspace_id, p, write=True)
    if body.client_id and not db.query(Client.id).filter_by(id=body.client_id, org_id=org_id, workspace_id=body.workspace_id).first():
        raise HTTPException(404, "Client not found in this workspace")
    # Serialize version allocation on the workspace row so concurrent writers
    # cannot both allocate the same version for a key.
    db.query(Workspace).filter_by(id=body.workspace_id, org_id=org_id).with_for_update().first()
    latest = db.query(KnowledgeItem).filter_by(org_id=org_id, workspace_id=body.workspace_id, key=body.key).order_by(KnowledgeItem.version.desc()).first()
    item = KnowledgeItem(org_id=org_id, workspace_id=body.workspace_id, key=body.key,
        version=(latest.version + 1 if latest else 1), title=_safe(body.title, 240), content=_safe(body.content),
        source_type=body.source_type, source_reference=_safe(body.source_reference, 240),
        classification=body.classification, client_id=body.client_id, owner_user_id=p.user.id,
        effective_from=body.effective_from, effective_until=body.effective_until,
        retention_policy=body.retention_policy, retention_until=body.retention_until,
        supersedes_id=latest.id if latest else None, created_by=p.user.id)
    db.add(item); db.flush()
    record_event(db, org_id, p.user.id, "knowledge.version_created", "knowledge_item", item.id, body.workspace_id,
                 {"key": item.key, "version": item.version, "classification": item.classification})
    db.commit(); db.refresh(item)
    return _knowledge_out(item)

@router.get("/knowledge")
def list_knowledge(org_id: str, workspace_id: str = Query(min_length=1), key: str | None = None,
                   client_id: str | None = None, approved_only: bool = False,
                   db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, workspace_id, p)
    query = db.query(KnowledgeItem).filter_by(org_id=org_id, workspace_id=workspace_id)
    if key: query = query.filter(KnowledgeItem.key == key)
    if client_id: query = query.filter(KnowledgeItem.client_id == client_id)
    if approved_only: query = query.filter(KnowledgeItem.status == "approved")
    return [_knowledge_out(x) for x in query.order_by(KnowledgeItem.key, KnowledgeItem.version.desc()).limit(500).all()]

@router.post("/knowledge/{item_id}/approve")
def approve_knowledge(item_id: str, body: WorkspaceBody, org_id: str, db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, body.workspace_id, p, write=True)
    if not has_founder_authority(db, org_id, p.user.id):
        raise HTTPException(403, "Founder authority is required to approve canonical knowledge")
    item = db.query(KnowledgeItem).filter_by(id=item_id, org_id=org_id, workspace_id=body.workspace_id).with_for_update().first()
    if item is None: raise HTTPException(404, "Knowledge item not found")
    item.status, item.approved_by, item.approved_at = "approved", p.user.id, datetime.now(timezone.utc)
    record_event(db, org_id, p.user.id, "knowledge.approved", "knowledge_item", item.id, body.workspace_id, {"version": item.version})
    db.commit(); db.refresh(item)
    return _knowledge_out(item)


@router.post("/learning/candidates", status_code=201)
def create_learning_candidate(body: LearningCandidateCreate, org_id: str, db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, body.workspace_id, p, write=True)
    # Learning is workspace-scoped in this first release. Confidential and
    # regulated material cannot enter the learning pipeline.
    safe_title = _safe(body.title, 240)
    safe_content = _safe(body.content, 12000)
    safe_evidence = _safe(body.evidence_summary, 6000)
    safe_reference = _safe(body.source_reference, 240)
    source = db.query(Execution).filter_by(
        id=safe_reference, org_id=org_id, workspace_id=body.workspace_id
    ).first()
    if source is None or source.status != ExecutionStatus.succeeded:
        raise HTTPException(404, "A completed source execution was not found in this workspace")
    source_class = source.data_class.value if hasattr(source.data_class, "value") else str(source.data_class)
    source_classes = [source_class]
    class_rank = {"synthetic": 0, "public": 1, "internal": 2}
    if any(value not in class_rank for value in source_classes):
        raise HTTPException(403, "Learning from commercial, confidential or regulated sources is disabled")
    actual_class = max(source_classes, key=lambda value: class_rank[value])
    effective_data_class = actual_class
    # Serialize duplicate submissions in this workspace before checking the
    # idempotency key; the unique constraint remains the final concurrency guard.
    db.query(Workspace).filter_by(id=body.workspace_id, org_id=org_id).with_for_update().first()
    key = body.idempotency_key or hashlib.sha256(
        f"{body.source_type}:{safe_reference}:{safe_title}".encode("utf-8")
    ).hexdigest()[:64]
    existing = db.query(LearningCandidate).filter_by(
        org_id=org_id, workspace_id=body.workspace_id, idempotency_key=key
    ).first()
    if existing is not None:
        same = (existing.title == safe_title and existing.content == safe_content
                and existing.evidence_summary == safe_evidence
                and existing.source_reference == safe_reference
                and existing.source_type == body.source_type
                and existing.data_class == effective_data_class
                and existing.confidence == body.confidence)
        if not same:
            raise HTTPException(409, "Learning candidate idempotency key conflicts with existing content")
        return _learning_candidate_out(existing)
    candidate = LearningCandidate(
        org_id=org_id, workspace_id=body.workspace_id, title=safe_title,
        content=safe_content, evidence_summary=safe_evidence,
        source_type=body.source_type, source_reference=safe_reference,
        data_class=effective_data_class, confidence=body.confidence,
        idempotency_key=key, created_by=p.user.id,
    )
    db.add(candidate); db.flush()
    record_event(db, org_id, p.user.id, "learning_candidate.created", "learning_candidate", candidate.id,
                 body.workspace_id, {"source_type": candidate.source_type, "data_class": candidate.data_class,
                                     "confidence": candidate.confidence})
    db.commit(); db.refresh(candidate)
    return _learning_candidate_out(candidate)


@router.get("/learning/candidates")
def list_learning_candidates(org_id: str, workspace_id: str = Query(min_length=1),
                             status: str | None = Query(default=None, pattern=r"^(pending_review|promoted|rejected)$"),
                             db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, workspace_id, p)
    query = db.query(LearningCandidate).filter_by(org_id=org_id, workspace_id=workspace_id)
    if status:
        query = query.filter(LearningCandidate.status == status)
    return [_learning_candidate_out(row) for row in query.order_by(LearningCandidate.created_at.desc()).limit(200).all()]


@router.post("/learning/candidates/{candidate_id}/review")
def review_learning_candidate(candidate_id: str, body: LearningCandidateReview, org_id: str,
                              db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, body.workspace_id, p, write=True)
    if body.decision == "approve" and not has_founder_authority(db, org_id, p.user.id):
        raise HTTPException(403, "Founder authority is required to promote reusable learning")
    candidate = db.query(LearningCandidate).filter_by(
        id=candidate_id, org_id=org_id, workspace_id=body.workspace_id
    ).with_for_update().first()
    if candidate is None:
        raise HTTPException(404, "Learning candidate not found")
    if candidate.status != "pending_review":
        raise HTTPException(409, "Learning candidate has already been reviewed")
    now = datetime.now(timezone.utc)
    if body.decision == "reject":
        candidate.status, candidate.reviewed_by, candidate.reviewed_at = "rejected", p.user.id, now
        record_event(db, org_id, p.user.id, "learning_candidate.rejected", "learning_candidate",
                     candidate.id, body.workspace_id, {"source_type": candidate.source_type})
    else:
        # Promotion remains in the same workspace; this endpoint cannot promote
        # client-specific or confidential knowledge into organization scope.
        db.query(Workspace).filter_by(id=body.workspace_id, org_id=org_id).with_for_update().first()
        slug = re.sub(r"[^a-z0-9]+", ".", candidate.title.lower()).strip(".")[:120] or "learning.lesson"
        key = f"learning.{slug}"[:160]
        latest = db.query(KnowledgeItem).filter_by(
            org_id=org_id, workspace_id=body.workspace_id, key=key
        ).order_by(KnowledgeItem.version.desc()).first()
        knowledge = KnowledgeItem(
            org_id=org_id, workspace_id=body.workspace_id, client_id=None, key=key,
            version=(latest.version + 1 if latest else 1), title=candidate.title,
            content=(candidate.content + "\n\nEvidence: " + candidate.evidence_summary),
            source_type=candidate.source_type, source_reference=candidate.source_reference,
            classification="public" if candidate.data_class in {"public", "synthetic"} else "internal",
            owner_user_id=p.user.id, effective_from=now, status="approved",
            approved_by=p.user.id, approved_at=now, created_by=p.user.id,
        )
        db.add(knowledge); db.flush()
        candidate.status, candidate.knowledge_item_id = "promoted", knowledge.id
        candidate.reviewed_by, candidate.reviewed_at = p.user.id, now
        record_event(db, org_id, p.user.id, "learning_candidate.promoted", "learning_candidate",
                     candidate.id, body.workspace_id, {"knowledge_item_id": knowledge.id,
                                                        "classification": knowledge.classification})
    db.commit(); db.refresh(candidate)
    return _learning_candidate_out(candidate)


@router.post("/learning/candidates/{candidate_id}/outcomes", status_code=201)
def record_learning_outcome(candidate_id: str, body: LearningOutcomeCreate, org_id: str,
                            db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, body.workspace_id, p, write=True)
    candidate = db.query(LearningCandidate).filter_by(
        id=candidate_id, org_id=org_id, workspace_id=body.workspace_id).one_or_none()
    if candidate is None:
        raise HTTPException(404, "Learning candidate not found")
    execution = db.query(Execution).filter_by(
        id=body.execution_id, org_id=org_id, workspace_id=body.workspace_id).one_or_none()
    if execution is None or execution.status != ExecutionStatus.succeeded:
        raise HTTPException(409, "Outcome evidence must reference a completed execution in this workspace")
    data_class = execution.data_class.value if hasattr(execution.data_class, "value") else str(execution.data_class)
    if data_class not in {"synthetic", "public", "internal"}:
        raise HTTPException(403, "Outcome evidence from commercial or regulated execution is not admitted")
    safe_evidence = _safe(body.evidence_reference, 240)
    role = require_membership(org_id, p, db)
    if role != Role.reviewer and not has_founder_authority(db, org_id, p.user.id):
        raise HTTPException(403, "Founder or reviewer authority is required to record learning outcomes")
    db.query(Workspace).filter_by(id=body.workspace_id, org_id=org_id).with_for_update().first()
    same_metric = db.query(LearningOutcome).filter_by(
        org_id=org_id, workspace_id=body.workspace_id, candidate_id=candidate_id,
        execution_id=body.execution_id, outcome_key=body.outcome_key,
    ).one_or_none()
    if same_metric is not None and same_metric.idempotency_key != body.idempotency_key:
        raise HTTPException(409, "This execution already has an outcome for the selected metric")
    existing = db.query(LearningOutcome).filter_by(
        org_id=org_id, workspace_id=body.workspace_id, idempotency_key=body.idempotency_key).one_or_none()
    if existing is not None:
        if (existing.candidate_id, existing.execution_id, existing.outcome_key, existing.score,
            existing.evidence_reference) != (candidate_id, body.execution_id, body.outcome_key, body.score, safe_evidence):
            raise HTTPException(409, "Learning outcome idempotency key conflicts with existing evidence")
        return {"id": existing.id, "candidate_id": existing.candidate_id, "score": existing.score}
    item = LearningOutcome(org_id=org_id, workspace_id=body.workspace_id, candidate_id=candidate_id,
        execution_id=execution.id, outcome_key=body.outcome_key, score=body.score,
        evidence_reference=safe_evidence, idempotency_key=body.idempotency_key, created_by=p.user.id)
    db.add(item); db.flush()
    record_event(db, org_id, p.user.id, "learning.outcome.recorded", "learning_candidate",
                 candidate_id, body.workspace_id, {"outcome_id": item.id, "score": item.score})
    db.commit()
    return {"id": item.id, "candidate_id": candidate_id, "score": item.score}


@router.get("/learning/candidates/{candidate_id}/effectiveness")
def get_learning_effectiveness(candidate_id: str, org_id: str,
        workspace_id: str = Query(min_length=1), db: Session = Depends(get_db),
        p: Principal = Depends(get_principal)):
    _access(db, org_id, workspace_id, p)
    if db.query(LearningCandidate.id).filter_by(
        id=candidate_id, org_id=org_id, workspace_id=workspace_id).first() is None:
        raise HTTPException(404, "Learning candidate not found")
    count, average, minimum, maximum = db.query(
        func.count(LearningOutcome.id), func.avg(LearningOutcome.score),
        func.min(LearningOutcome.score), func.max(LearningOutcome.score)).filter_by(
        org_id=org_id, workspace_id=workspace_id, candidate_id=candidate_id).one()
    return {"candidate_id": candidate_id, "sample_count": count,
        "average_score": float(average) if average is not None else None,
        "minimum_score": float(minimum) if minimum is not None else None,
        "maximum_score": float(maximum) if maximum is not None else None,
        "minimum_sample_met": count >= 5,
        "promotion_threshold_met": count >= 5 and average is not None and float(average) >= 0.7}


@router.post("/learning/skill-evolution-proposals", status_code=201)
def create_skill_evolution_proposal(body: SkillEvolutionProposalCreate, org_id: str,
        db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, body.workspace_id, p, write=True)
    candidate = db.query(LearningCandidate).filter_by(
        id=body.candidate_id, org_id=org_id, workspace_id=body.workspace_id).one_or_none()
    if candidate is None or candidate.status != "promoted":
        raise HTTPException(409, "Skill evolution requires founder-promoted learning")
    count, average = db.query(func.count(LearningOutcome.id), func.avg(LearningOutcome.score)).filter_by(
        org_id=org_id, workspace_id=body.workspace_id, candidate_id=body.candidate_id).one()
    if count < 5 or average is None or float(average) < 0.7:
        raise HTTPException(409, "Skill evolution requires five measured outcomes averaging 0.70 or higher")
    agent = db.query(Agent).filter_by(id=body.agent_id, org_id=org_id,
        workspace_id=body.workspace_id).one_or_none()
    if agent is None or not agent.current_version_id:
        raise HTTPException(404, "Agent with active immutable version not found")
    safe_instructions = _safe(body.proposed_instructions, 50000)
    safe_rationale = _safe(body.rationale, 2000)
    db.query(Workspace).filter_by(id=body.workspace_id, org_id=org_id).with_for_update().first()
    existing = db.query(SkillEvolutionProposal).filter_by(org_id=org_id,
        workspace_id=body.workspace_id, idempotency_key=body.idempotency_key).one_or_none()
    if existing is not None:
        if (existing.candidate_id, existing.agent_id, existing.proposed_instructions) != (
            body.candidate_id, body.agent_id, safe_instructions):
            raise HTTPException(409, "Skill evolution idempotency key conflicts with existing proposal")
        return _skill_evolution_out(existing)
    base = db.query(AgentVersion).filter_by(id=agent.current_version_id, org_id=org_id,
        workspace_id=body.workspace_id, agent_id=agent.id).one_or_none()
    if base is None:
        raise HTTPException(409, "Agent active version pointer is invalid")
    proposal = SkillEvolutionProposal(org_id=org_id, workspace_id=body.workspace_id,
        candidate_id=body.candidate_id, agent_id=agent.id, base_version_id=base.id,
        proposed_instructions=safe_instructions, rationale=safe_rationale,
        idempotency_key=body.idempotency_key, created_by=p.user.id)
    db.add(proposal); db.flush()
    record_event(db, org_id, p.user.id, "agent.skill_evolution.proposed", "agent", agent.id,
        body.workspace_id, {"proposal_id": proposal.id, "base_version_id": base.id})
    db.commit()
    return _skill_evolution_out(proposal)


@router.post("/learning/skill-evolution-proposals/{proposal_id}/review")
def review_skill_evolution_proposal(proposal_id: str, body: SkillEvolutionReview, org_id: str,
        db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, body.workspace_id, p, write=True)
    if not has_founder_authority(db, org_id, p.user.id):
        raise HTTPException(403, "Founder authority is required to approve skill evolution")
    proposal = db.query(SkillEvolutionProposal).filter_by(id=proposal_id, org_id=org_id,
        workspace_id=body.workspace_id).with_for_update().one_or_none()
    if proposal is None:
        raise HTTPException(404, "Skill evolution proposal not found")
    if proposal.status != "pending_review":
        raise HTTPException(409, "Skill evolution proposal has already been reviewed")
    now = datetime.now(timezone.utc)
    if body.decision == "reject":
        proposal.status = "rejected"
        record_event(db, org_id, p.user.id, "agent.skill_evolution.rejected", "agent",
            proposal.agent_id, body.workspace_id, {"proposal_id": proposal.id})
    else:
        agent = db.query(Agent).filter_by(id=proposal.agent_id, org_id=org_id,
            workspace_id=body.workspace_id).with_for_update().one_or_none()
        if agent is None or agent.current_version_id != proposal.base_version_id:
            raise HTTPException(409, "Agent version changed since proposal; submit a new proposal")
        base = db.query(AgentVersion).filter_by(id=proposal.base_version_id, org_id=org_id,
            workspace_id=body.workspace_id, agent_id=proposal.agent_id).one()
        version = create_agent_version(db, org_id=org_id, workspace_id=body.workspace_id,
            agent_id=agent.id, name=base.name, department=base.department,
            instructions=proposal.proposed_instructions, runtime=base.runtime,
            data_class=base.data_class, runtime_config=base.runtime_config or {},
            change_reason=f"Founder-approved measured skill evolution: {proposal.rationale[:400]}",
            created_by=p.user.id)
        activate_agent_version(db, org_id=org_id, workspace_id=body.workspace_id,
            agent_id=agent.id, version_id=version.id, actor_user_id=p.user.id,
            operation="skill_evolution")
        proposal.status = "approved"
        proposal.resulting_version_id = version.id
        record_event(db, org_id, p.user.id, "agent.skill_evolution.approved", "agent", agent.id,
            body.workspace_id, {"proposal_id": proposal.id, "version_id": version.id})
    proposal.reviewed_by, proposal.reviewed_at = p.user.id, now
    db.commit()
    return _skill_evolution_out(proposal)


def _verify_sources(db: Session, org_id: str, workspace_id: str, kind: str, refs: list[dict]) -> None:
    verify_business_sources(db, org_id, workspace_id, kind, refs)

def _draft_out(d):
    return {"id": d.id, "workspace_id": d.workspace_id, "kind": d.kind, "source_refs": d.source_refs,
        "content": d.content, "status": d.status, "reviewed_by": d.reviewed_by,
        "reviewed_at": d.reviewed_at, "created_at": d.created_at}

@router.post("/business-drafts", status_code=201)
def create_business_draft(body: DraftCreate, org_id: str, db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, body.workspace_id, p, write=True)
    _verify_sources(db, org_id, body.workspace_id, body.kind, body.source_refs)
    if body.kind == "front_desk" and not any(x["type"] == "lead" for x in body.source_refs):
        raise HTTPException(422, "Front-desk drafts must reference a lead")
    if body.kind == "meeting_proposal" and not any(x["type"] in {"opportunity", "project"} for x in body.source_refs):
        raise HTTPException(422, "Meeting-to-proposal drafts must reference an opportunity or project")
    if body.kind == "receivable_followup" and not any(x["type"] == "invoice" for x in body.source_refs):
        raise HTTPException(422, "Receivables drafts must reference an invoice")
    if any(not isinstance(key, str) or len(key) > 80 for key in body.content):
        raise HTTPException(422, "Draft content keys must be short strings")
    try:
        safe_content, _report = protect_untrusted_payload(body.content)
    except DataProtectionBlocked as exc:
        raise HTTPException(422, "Draft content contains prohibited or oversized data") from exc
    draft = BusinessDraft(org_id=org_id, workspace_id=body.workspace_id, kind=body.kind,
        source_refs=body.source_refs, content=safe_content, created_by=p.user.id)
    db.add(draft); db.flush()
    record_event(db, org_id, p.user.id, "business_draft.created", "business_draft", draft.id, body.workspace_id,
                 {"kind": draft.kind, "source_count": len(draft.source_refs)})
    db.commit(); db.refresh(draft)
    return _draft_out(draft)

@router.get("/business-drafts")
def list_business_drafts(org_id: str, workspace_id: str = Query(min_length=1), kind: str | None = None,
                         db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, workspace_id, p)
    query = db.query(BusinessDraft).filter_by(org_id=org_id, workspace_id=workspace_id)
    if kind: query = query.filter(BusinessDraft.kind == kind)
    return [_draft_out(x) for x in query.order_by(BusinessDraft.created_at.desc()).limit(200).all()]

@router.post("/business-drafts/{draft_id}/review")
def review_business_draft(draft_id: str, body: DraftReview, org_id: str, db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, body.workspace_id, p, write=True)
    draft = db.query(BusinessDraft).filter_by(id=draft_id, org_id=org_id, workspace_id=body.workspace_id).with_for_update().first()
    if draft is None: raise HTTPException(404, "Business draft not found")
    draft.status, draft.reviewed_by, draft.reviewed_at = body.decision, p.user.id, datetime.now(timezone.utc)
    record_event(db, org_id, p.user.id, f"business_draft.{body.decision}", "business_draft", draft.id, body.workspace_id, {"kind": draft.kind})
    db.commit(); db.refresh(draft)
    return _draft_out(draft)

@router.get("/receivables/aging")
def receivables_aging(org_id: str, workspace_id: str = Query(min_length=1), as_of: datetime | None = None,
                      db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    _access(db, org_id, workspace_id, p)
    now = as_of or datetime.now(timezone.utc)
    invoices = db.query(InvoiceRecord).filter(InvoiceRecord.org_id == org_id, InvoiceRecord.workspace_id == workspace_id,
        InvoiceRecord.status.in_(["issued", "partially_paid"])).all()
    bucket_names = ("current", "1_30", "31_60", "61_90", "over_90")
    buckets_by_currency: dict[str, dict[str, int]] = {}
    rows = []
    for inv in invoices:
        outstanding = inv.amount_minor - inv.paid_minor
        if outstanding <= 0: continue
        due = inv.due_date
        if due.tzinfo is None: due = due.replace(tzinfo=timezone.utc)
        days = max(0, (now - due).days)
        bucket = "current" if days == 0 else "1_30" if days <= 30 else "31_60" if days <= 60 else "61_90" if days <= 90 else "over_90"
        currency_buckets = buckets_by_currency.setdefault(inv.currency, {name: 0 for name in bucket_names})
        currency_buckets[bucket] += outstanding
        rows.append({"invoice_id": inv.id, "invoice_number": inv.invoice_number, "client_id": inv.client_id,
            "amount_minor": inv.amount_minor, "paid_minor": inv.paid_minor, "outstanding_minor": outstanding,
            "currency": inv.currency, "due_date": inv.due_date, "days_overdue": days, "bucket": bucket})
    return {"as_of": now, "currency_note": "Amounts remain grouped by invoice currency; do not sum across currencies.",
        "buckets_by_currency_minor": buckets_by_currency, "invoices": rows}

@router.get("/founder-brief")
def founder_brief(org_id: str, workspace_id: str = Query(min_length=1),
                  db: Session = Depends(get_db), p: Principal = Depends(get_principal)):
    """Read-only source-backed founder snapshot; it never executes the suggested actions."""
    _access(db, org_id, workspace_id, p)
    today = datetime.now(timezone.utc)
    overdue_filter = (
        InvoiceRecord.org_id == org_id,
        InvoiceRecord.workspace_id == workspace_id,
        InvoiceRecord.status.in_(["issued", "partially_paid"]),
        InvoiceRecord.due_date < today,
        InvoiceRecord.paid_minor < InvoiceRecord.amount_minor,
    )
    overdue_count = db.query(InvoiceRecord.id).filter(*overdue_filter).count()
    currency_totals = db.query(
        InvoiceRecord.currency,
        func.sum(InvoiceRecord.amount_minor - InvoiceRecord.paid_minor),
    ).filter(*overdue_filter).group_by(InvoiceRecord.currency).all()
    overdue_by_currency = {currency: int(total or 0) for currency, total in currency_totals}
    overdue_rows = db.query(InvoiceRecord).filter(*overdue_filter).order_by(
        InvoiceRecord.due_date.asc()
    ).limit(25).all()
    overdue_actions = []
    for invoice in overdue_rows:
        outstanding = max(0, invoice.amount_minor - invoice.paid_minor)
        due = invoice.due_date
        if due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        client = db.query(Client).filter_by(
            id=invoice.client_id, org_id=org_id, workspace_id=workspace_id
        ).first()
        overdue_actions.append({
            "type": "invoice", "resource_id": invoice.id,
            "label": f"{invoice.invoice_number} · {client.name if client else 'Client'}",
            "priority": "high", "amount_minor": outstanding,
            "currency": invoice.currency, "due_at": invoice.due_date.isoformat(),
            "days_overdue": max(1, (today - due).days),
        })

    pending_proposal_filter = {
        "org_id": org_id, "workspace_id": workspace_id, "status": "pending_approval"
    }
    pending_proposal_count = db.query(Proposal.id).filter_by(**pending_proposal_filter).count()
    pending_proposal_rows = db.query(Proposal).filter_by(**pending_proposal_filter).order_by(
        Proposal.created_at.asc()
    ).limit(20).all()
    proposal_actions = [{
        "type": "proposal", "resource_id": item.id,
        "label": item.title, "priority": "normal",
        "amount_minor": item.amount_minor, "currency": item.currency,
        "created_at": item.created_at.isoformat(),
    } for item in pending_proposal_rows]

    pending_approval_filter = {
        "org_id": org_id, "workspace_id": workspace_id, "status": "pending"
    }
    pending_approval_count = db.query(Approval.id).filter_by(**pending_approval_filter).count()
    approval_rows = db.query(Approval).filter_by(**pending_approval_filter).order_by(
        Approval.created_at.asc()
    ).limit(20).all()
    approval_actions = [{
        "type": "approval", "resource_id": item.id,
        "label": item.action_type, "priority": "normal",
        "created_at": item.created_at.isoformat(),
    } for item in approval_rows]

    overdue_project_filter = (
        Project.org_id == org_id, Project.workspace_id == workspace_id,
        Project.status.in_(["active", "in_progress"]),
        Project.due_date.is_not(None), Project.due_date < today,
    )
    overdue_project_count = db.query(Project.id).filter(*overdue_project_filter).count()
    overdue_projects = db.query(Project).filter(*overdue_project_filter).order_by(
        Project.due_date.asc()
    ).limit(20).all()
    project_actions = [{
        "type": "project", "resource_id": item.id,
        "label": item.name, "priority": "high",
        "due_at": item.due_date.isoformat() if item.due_date else None,
    } for item in overdue_projects]

    stale_cutoff = today - timedelta(days=7)
    stale_lead_filter = (
        Lead.org_id == org_id, Lead.workspace_id == workspace_id,
        Lead.stage == "new", Lead.created_at <= stale_cutoff,
    )
    stale_lead_count = db.query(Lead.id).filter(*stale_lead_filter).count()
    stale_leads = db.query(Lead).filter(*stale_lead_filter).order_by(
        Lead.created_at.asc()
    ).limit(20).all()
    lead_actions = [{
        "type": "lead", "resource_id": item.id,
        "label": item.company_name, "priority": "normal",
        "created_at": item.created_at.isoformat(),
    } for item in stale_leads]

    active_project_count = db.query(Project.id).filter(
        Project.org_id == org_id, Project.workspace_id == workspace_id,
        Project.status.in_(["active", "in_progress"]),
    ).count()
    action_items = (
        overdue_actions + project_actions + proposal_actions + approval_actions + lead_actions
    )[:50]
    signals = {
        "new_leads": db.query(Lead).filter_by(
            org_id=org_id, workspace_id=workspace_id, stage="new"
        ).count(),
        "open_opportunities": db.query(Opportunity).filter(
            Opportunity.org_id == org_id, Opportunity.workspace_id == workspace_id,
            Opportunity.stage.notin_(["won", "lost"]),
        ).count(),
        "proposals_pending": pending_proposal_count,
        "overdue_invoices": overdue_count,
        "active_projects": active_project_count,
        "overdue_projects": overdue_project_count,
        "stale_new_leads": stale_lead_count,
        "pending_approvals": pending_approval_count,
    }
    return {
        "generated_at": today,
        "workspace_id": workspace_id,
        "signals": signals,
        "receivables_outstanding_by_currency_minor": overdue_by_currency,
        "action_items": action_items,
        "note": (
            "Read-only operational snapshot derived from current OS records. "
            "Action items link to source records and are recommendations for founder review; "
            "no model-generated claims, communications, approvals or external actions are performed."
        ),
    }
