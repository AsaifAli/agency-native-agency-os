"""Durable, founder-governed LLM Council orchestration."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import Principal, get_principal, require_founder_authority, require_membership, require_workspace_access_from_context
from app.audit import record_event
from app.data_protection import DataProtectionBlocked, sanitize_text
from app.db import get_db
from app.execution_service import create_execution, ExecutionServiceError
from app.execution_controls import request_execution_cancel, ExecutionNotFound, InvalidExecutionState
from app.models import Agent, CouncilParticipant, CouncilSession, Execution, Task
from app.domain_models import Milestone, Project

router = APIRouter(prefix="/v1/orgs/{org_id}/council", tags=["council"])
LENSES = ("contrarian", "first_principles", "expansionist", "outsider", "executor")
ANON_LABELS = ("A", "B", "C", "D", "E")


class CouncilAdvisor(BaseModel):
    agent_id: str = Field(min_length=36, max_length=36)
    lens: str


class CouncilStart(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    source_task_id: str = Field(min_length=36, max_length=36)
    question: str = Field(min_length=20, max_length=3000)
    source_references: list[str] = Field(default_factory=list, max_length=10)
    advisors: list[CouncilAdvisor] = Field(min_length=5, max_length=5)
    chairman_agent_id: str = Field(min_length=36, max_length=36)
    client_runtime_authorizations: dict[str, str] = Field(default_factory=dict)
    provider_budget_limit_minor: int = Field(default=1500, ge=1, le=1000000)


def _status(value) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _safe_text(value: str, *, minimum: int, maximum: int) -> str:
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise HTTPException(422, "Council text is outside the permitted length")
    try:
        safe, _ = sanitize_text(value.strip())
    except DataProtectionBlocked as exc:
        raise HTTPException(422, "Council content was blocked by data-protection policy") from exc
    if not minimum <= len(safe) <= maximum:
        raise HTTPException(422, "Council content is empty or invalid after data protection")
    return safe


def _new_execution(
    db: Session, *, session: CouncilSession, source_task: Task,
    agent_id: str, wave: str, lens: str, description: str,
    requested_by: str, client_runtime_authorization_id: str | None,
    label: str | None = None,
) -> CouncilParticipant:
    title = f"Council {wave.replace('_', ' ').title()}: {lens.replace('_', ' ').title()}"
    task = Task(
        org_id=session.org_id, workspace_id=session.workspace_id,
        title=title[:300], description=description,
        status="queued", milestone_id=source_task.milestone_id,
        created_by=requested_by,
    )
    db.add(task)
    db.flush()
    execution = create_execution(
        db, org_id=session.org_id, workspace_id=session.workspace_id,
        task_id=task.id, agent_id=agent_id, requested_by=requested_by,
        idempotency_key=f"council:{session.id}:{wave}:{agent_id}",
        max_attempts=1, required_capability_action="task.execute",
        client_runtime_authorization_id=client_runtime_authorization_id,
    )
    participant = CouncilParticipant(
        org_id=session.org_id, workspace_id=session.workspace_id,
        council_session_id=session.id, wave=wave, agent_id=agent_id,
        agent_version_id=execution.agent_version_id, task_id=task.id,
        execution_id=execution.id, anonymous_label=label, lens=lens,
        client_id=session.client_id,
        client_runtime_authorization_id=client_runtime_authorization_id,
        status="queued",
    )
    db.add(participant)
    db.flush()
    return participant


def _execution_detail(execution: Execution, *, maximum: int) -> str:
    result = execution.result if isinstance(execution.result, dict) else {}
    detail = result.get("detail")
    if not isinstance(detail, str) or not detail.strip():
        raise HTTPException(409, "A Council execution completed without a usable result")
    safe, _ = sanitize_text(detail.strip()[:maximum])
    if not safe:
        raise HTTPException(409, "Council execution result is empty after data protection")
    return safe


def _refresh_wave(db: Session, participants: list[CouncilParticipant]) -> tuple[bool, bool]:
    all_done = True
    failed = False
    for participant in participants:
        execution = db.query(Execution).filter_by(
            id=participant.execution_id, org_id=participant.org_id,
            workspace_id=participant.workspace_id,
        ).with_for_update().one_or_none()
        if execution is None:
            raise HTTPException(409, "Council participant execution is missing")
        state = _status(execution.status)
        participant.status = state if state in {"queued", "claimed", "running", "retry_wait", "paused", "succeeded", "failed", "cancelled"} else "failed"
        if participant.status != "succeeded":
            all_done = False
        # Unknown provider/OS states fail closed. Mapping the participant to
        # failed must also trigger the cancellation path for the rest of the wave;
        # otherwise the Council can remain permanently stuck in a non-terminal state.
        if participant.status in {"failed", "cancelled"}:
            failed = True
        if state == "succeeded":
            try:
                detail = _execution_detail(execution, maximum=12000)
            except HTTPException:
                # A provider success without a usable persisted result is not a
                # successful Council contribution. Fail the wave closed so the
                # existing cancellation path stops the other participants.
                participant.status = "failed"
                participant.result_sha256 = None
                all_done = False
                failed = True
                continue
            participant.result_sha256 = hashlib.sha256(detail.encode("utf-8")).hexdigest()
    return all_done, failed


def _ordered_outputs(db: Session, session: CouncilSession, wave: str) -> list[tuple[CouncilParticipant, str]]:
    participants = db.query(CouncilParticipant).filter_by(
        org_id=session.org_id, workspace_id=session.workspace_id,
        council_session_id=session.id, wave=wave,
    ).order_by(CouncilParticipant.anonymous_label.asc(), CouncilParticipant.created_at.asc()).all()
    values = []
    for participant in participants:
        execution = db.query(Execution).filter_by(
            id=participant.execution_id, org_id=session.org_id,
            workspace_id=session.workspace_id,
        ).one()
        values.append((participant, _execution_detail(execution, maximum=5000)))
    return values


@router.post("/sessions", status_code=201)
def start_council(
    org_id: str, body: CouncilStart,
    db: Session = Depends(get_db), principal: Principal = Depends(get_principal),
):
    require_membership(org_id, principal, db)
    require_founder_authority(db, org_id, principal.user.id)
    require_workspace_access_from_context(org_id, body.workspace_id, db)
    if len({item.agent_id for item in body.advisors}) != 5:
        raise HTTPException(422, "Council requires five distinct advisor agents")
    if {item.lens for item in body.advisors} != set(LENSES):
        raise HTTPException(422, "Council requires each of the five defined thinking lenses exactly once")
    if body.chairman_agent_id in {item.agent_id for item in body.advisors}:
        raise HTTPException(422, "Chairman must be a distinct agent from the five advisors")
    source_task = db.query(Task).filter_by(
        id=body.source_task_id, org_id=org_id, workspace_id=body.workspace_id,
    ).with_for_update().one_or_none()
    if source_task is None:
        raise HTTPException(404, "Source task not found in this workspace")
    question = _safe_text(body.question, minimum=20, maximum=3000)
    references = []
    for reference in body.source_references:
        references.append(_safe_text(reference, minimum=3, maximum=500))
    roster = list(body.advisors) + [CouncilAdvisor(agent_id=body.chairman_agent_id, lens="chairman")]
    agents = db.query(Agent).filter(
        Agent.org_id == org_id, Agent.workspace_id == body.workspace_id,
        Agent.id.in_([item.agent_id for item in roster]),
    ).all()
    by_id = {agent.id: agent for agent in agents}
    if len(by_id) != 6:
        raise HTTPException(422, "Every Council agent must exist in this workspace")
    data_classes = set()
    for item in roster:
        agent = by_id[item.agent_id]
        if not agent.enabled or agent.runtime != "claude_managed_agents":
            raise HTTPException(409, "Council agents must be enabled Claude Managed Agents")
        data_classes.add(_status(agent.data_class))
    if len(data_classes) != 1:
        raise HTTPException(422, "All Council agents must use the same data classification")
    milestone = db.query(Milestone).filter_by(
        id=source_task.milestone_id, org_id=org_id, workspace_id=body.workspace_id,
    ).one_or_none() if source_task.milestone_id else None
    project = db.query(Project).filter_by(
        id=milestone.project_id, org_id=org_id, workspace_id=body.workspace_id,
    ).one_or_none() if milestone else None
    client_id = project.client_id if project else None
    data_class = next(iter(data_classes))
    agent_ids = {item.agent_id for item in body.advisors} | {body.chairman_agent_id}
    auth_map = body.client_runtime_authorizations
    if len(auth_map) > 6 or any(
        not isinstance(agent_id, str) or not isinstance(auth_id, str)
        or len(auth_id) != 36 for agent_id, auth_id in auth_map.items()
    ):
        raise HTTPException(422, "Client authorization map is invalid")
    if data_class == "commercial":
        if not client_id or set(auth_map) != agent_ids:
            raise HTTPException(422, "Commercial Council requires one founder-approved client grant per participating agent")
    elif auth_map or client_id is not None:
        raise HTTPException(422, "Client-owned Council tasks require commercial agents and separate client-scoped grants")
    council = CouncilSession(
        org_id=org_id, workspace_id=body.workspace_id,
        source_task_id=source_task.id, created_by=principal.user.id,
        chairman_agent_id=body.chairman_agent_id,
        provider_budget_limit_minor=body.provider_budget_limit_minor,
        stage="advisor", status="running", question_sha256=hashlib.sha256(question.encode("utf-8")).hexdigest(),
        decision_question=question, source_references=references,
        client_id=client_id, chairman_client_runtime_authorization_id=auth_map.get(body.chairman_agent_id),
    )
    db.add(council)
    db.flush()
    # The execution service independently resolves and revalidates client scope.
    first_execution = None
    try:
        for item in body.advisors:
            label = ANON_LABELS[sorted(body.advisors, key=lambda x: hashlib.sha256(
                f"{council.id}:{x.agent_id}".encode()
            ).hexdigest()).index(item)]
            prompt = (
                f"Decision question:\n{question}\n\nThinking lens: {item.lens}.\n"
                f"Authorized source references (identifiers only): {json.dumps(references)}\n\n"
                "Reason independently. Do not assume other advisors' views. Separate verified facts, "
                "assumptions, estimates and unknowns. Identify risks, reversibility and evidence that "
                "would change your view. Return a concise, structured recommendation."
            )
            participant = _new_execution(
                db, session=council, source_task=source_task,
                agent_id=item.agent_id, wave="advisor", lens=item.lens,
                description=prompt, requested_by=principal.user.id,
                client_runtime_authorization_id=auth_map.get(item.agent_id), label=label,
            )
            if first_execution is None:
                first_execution = db.query(Execution).filter_by(id=participant.execution_id).one()
        record_event(
            db, org_id, principal.user.id, "council.session.started",
            "council_session", council.id, body.workspace_id,
            {"advisor_count": 5, "chairman_agent_id": body.chairman_agent_id,
             "data_class": _status(first_execution.data_class) if first_execution else None,
             "client_scoped": client_id is not None},
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        if isinstance(exc, HTTPException):
            raise
        if isinstance(exc, ExecutionServiceError):
            raise HTTPException(409, "Council agent is not currently authorized for execution") from exc
        raise
    return {"session_id": council.id, "stage": council.stage, "status": council.status,
            "advisor_executions": [p.execution_id for p in db.query(CouncilParticipant).filter_by(
                org_id=org_id, workspace_id=body.workspace_id, council_session_id=council.id, wave="advisor"
            ).order_by(CouncilParticipant.anonymous_label).all()]}


@router.post("/sessions/{session_id}/advance")
def advance_council(
    org_id: str, session_id: str, workspace_id: str,
    db: Session = Depends(get_db), principal: Principal = Depends(get_principal),
):
    require_membership(org_id, principal, db)
    require_founder_authority(db, org_id, principal.user.id)
    require_workspace_access_from_context(org_id, workspace_id, db)
    council = db.query(CouncilSession).filter_by(
        id=session_id, org_id=org_id, workspace_id=workspace_id,
    ).with_for_update().one_or_none()
    if council is None:
        raise HTTPException(404, "Council session not found")
    if council.status in {"completed", "cancelled", "failed", "partial"}:
        return {"session_id": council.id, "stage": council.stage, "status": council.status}
    if council.status == "cancelling":
        all_participants = db.query(CouncilParticipant).filter_by(
            org_id=org_id, workspace_id=workspace_id, council_session_id=council.id,
        ).with_for_update().all()
        terminal = True
        for participant in all_participants:
            execution = db.query(Execution).filter_by(
                id=participant.execution_id, org_id=org_id, workspace_id=workspace_id,
            ).with_for_update().one_or_none()
            if execution is None:
                terminal = False
                continue
            participant.status = _status(execution.status)
            if _status(execution.status) not in {"succeeded", "failed", "cancelled"}:
                terminal = False
        if terminal:
            has_failure = any(
                _status(db.query(Execution).filter_by(
                    id=participant.execution_id, org_id=org_id, workspace_id=workspace_id,
                ).one().status) == "failed"
                for participant in all_participants
            )
            council.status = "partial" if has_failure else "cancelled"
            council.completed_at = datetime.now(timezone.utc)
            record_event(
                db, org_id, principal.user.id,
                "council.session.partial" if has_failure else "council.session.cancelled",
                "council_session", council.id, workspace_id,
                {"participant_count": len(all_participants)},
            )
        db.commit()
        return {"session_id": council.id, "stage": council.stage, "status": council.status}
    source_task = db.query(Task).filter_by(
        id=council.source_task_id, org_id=org_id, workspace_id=workspace_id,
    ).one_or_none()
    if source_task is None:
        raise HTTPException(409, "Council source task is no longer available")
    current = db.query(CouncilParticipant).filter_by(
        org_id=org_id, workspace_id=workspace_id,
        council_session_id=council.id, wave=council.stage,
    ).with_for_update().all()
    expected = 1 if council.stage == "chairman" else 5
    if len(current) != expected:
        raise HTTPException(409, "Council wave is incomplete or inconsistent")
    all_done, failed = _refresh_wave(db, current)
    if failed:
        cancellation_requests = 0
        for participant in current:
            if participant.status in {"queued", "claimed", "running", "retry_wait", "paused"}:
                try:
                    execution = request_execution_cancel(
                        db, execution_id=participant.execution_id, org_id=org_id,
                        workspace_id=workspace_id, actor_user_id=principal.user.id,
                    )
                    participant.status = _status(execution.status)
                    cancellation_requests += 1
                except (ExecutionNotFound, InvalidExecutionState):
                    pass
        pending_cancellation = any(
            p.status in {"queued", "claimed", "running", "retry_wait", "paused"}
            for p in current
        )
        council.status = "cancelling" if pending_cancellation else "partial"
        council.updated_at = datetime.now(timezone.utc)
        if not pending_cancellation:
            council.completed_at = datetime.now(timezone.utc)
        record_event(
            db, org_id, principal.user.id,
            "council.session.cancellation_requested" if pending_cancellation else "council.session.partial",
            "council_session", council.id, workspace_id,
            {"stage": council.stage,
             "failed_participants": sum(p.status in {"failed", "cancelled"} for p in current),
             "cancellation_requests": cancellation_requests},
        )
        db.commit()
        return {"session_id": council.id, "stage": council.stage, "status": council.status}
    if not all_done:
        db.commit()
        raise HTTPException(409, "Current Council executions have not all completed successfully")
    try:
        if council.stage == "advisor":
            outputs = _ordered_outputs(db, council, "advisor")
            bundle = "\n\n".join(
                f"Response {participant.anonymous_label}:\n{detail}" for participant, detail in outputs
            )
            for participant, _detail in outputs:
                prompt = (
                    f"Decision question:\n{council.decision_question}\n\n"
                    "Review these anonymized independent Council responses. Do not infer identities. "
                    "Identify the strongest response and why, the largest blind spot, shared omissions, "
                    "and factual claims requiring verification. Assess reasoning and evidence, not labels.\n\n"
                    f"{bundle}"
                )
                _new_execution(
                    db, session=council, source_task=source_task,
                    agent_id=participant.agent_id, wave="peer_review", lens="peer_reviewer",
                    description=prompt, requested_by=principal.user.id,
                    client_runtime_authorization_id=participant.client_runtime_authorization_id,
                    label=participant.anonymous_label,
                )
            council.stage = "peer_review"
        elif council.stage == "peer_review":
            advisor_outputs = _ordered_outputs(db, council, "advisor")
            review_outputs = _ordered_outputs(db, council, "peer_review")
            question_context = (
                f"Decision question:\n{council.decision_question}\n\n"
                f"Authorized source references: {json.dumps(council.source_references or [])}\n\n"
                "Prepare the chairman synthesis for this decision. Distinguish verified evidence, "
                "judgment and assumptions; explain agreement and disagreement; surface peer-review "
                "blind spots; assess risk, reversibility and what evidence changes the recommendation. "
                "The Council is advisory and cannot approve or execute actions.\n\n"
                f"Anonymous advisor responses:\n" +
                "\n\n".join(f"Response {p.anonymous_label}:\n{d}" for p, d in advisor_outputs) +
                "\n\nPeer reviews:\n" +
                "\n\n".join(f"Review {i+1}:\n{d}" for i, (_p, d) in enumerate(review_outputs))
            )
            _new_execution(
                db, session=council, source_task=source_task,
                agent_id=council.chairman_agent_id, wave="chairman", lens="chairman",
                description=question_context, requested_by=principal.user.id,
                client_runtime_authorization_id=council.chairman_client_runtime_authorization_id,
            )
            council.stage = "chairman"
        else:
            council.stage = "completed"
            council.status = "completed"
            council.completed_at = datetime.now(timezone.utc)
        council.updated_at = datetime.now(timezone.utc)
        record_event(
            db, org_id, principal.user.id, "council.wave.advanced",
            "council_session", council.id, workspace_id,
            {"next_stage": council.stage, "status": council.status},
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        if isinstance(exc, HTTPException):
            raise
        if isinstance(exc, ExecutionServiceError):
            raise HTTPException(409, "Council next wave could not be authorized") from exc
        raise
    return {"session_id": council.id, "stage": council.stage, "status": council.status}



@router.get("/sessions")
def list_councils(
    org_id: str, workspace_id: str,
    db: Session = Depends(get_db), principal: Principal = Depends(get_principal),
):
    require_membership(org_id, principal, db)
    require_workspace_access_from_context(org_id, workspace_id, db)
    sessions = db.query(CouncilSession).filter_by(
        org_id=org_id, workspace_id=workspace_id,
    ).order_by(CouncilSession.created_at.desc()).limit(100).all()
    return [
        {"id": item.id, "stage": item.stage, "status": item.status,
         "source_task_id": item.source_task_id, "created_at": item.created_at,
         "completed_at": item.completed_at,
         "participant_count": db.query(CouncilParticipant.id).filter_by(
             org_id=org_id, workspace_id=workspace_id, council_session_id=item.id,
         ).count()}
        for item in sessions
    ]


@router.post("/sessions/{session_id}/cancel")
def cancel_council(
    org_id: str, session_id: str, workspace_id: str,
    db: Session = Depends(get_db), principal: Principal = Depends(get_principal),
):
    require_membership(org_id, principal, db)
    require_founder_authority(db, org_id, principal.user.id)
    require_workspace_access_from_context(org_id, workspace_id, db)
    council = db.query(CouncilSession).filter_by(
        id=session_id, org_id=org_id, workspace_id=workspace_id,
    ).with_for_update().one_or_none()
    if council is None:
        raise HTTPException(404, "Council session not found")
    if council.status in {"completed", "cancelled", "failed"}:
        return {"session_id": council.id, "status": council.status}
    was_partial = council.status == "partial"
    participants = db.query(CouncilParticipant).filter_by(
        org_id=org_id, workspace_id=workspace_id, council_session_id=council.id,
    ).with_for_update().all()
    all_terminal = True
    for participant in participants:
        try:
            execution = request_execution_cancel(
                db, execution_id=participant.execution_id, org_id=org_id,
                workspace_id=workspace_id, actor_user_id=principal.user.id,
            )
        except (ExecutionNotFound, InvalidExecutionState):
            execution = db.query(Execution).filter_by(
                id=participant.execution_id, org_id=org_id, workspace_id=workspace_id,
            ).one_or_none()
        if execution is None:
            all_terminal = False
            continue
        participant.status = _status(execution.status)
        if _status(execution.status) not in {"succeeded", "failed", "cancelled"}:
            all_terminal = False
    has_failure = any(p.status == "failed" for p in participants)
    council.status = (
        ("partial" if (was_partial or has_failure) else "cancelled")
        if all_terminal else "cancelling"
    )
    if all_terminal:
        council.completed_at = datetime.now(timezone.utc)
    record_event(
        db, org_id, principal.user.id, "council.session.cancel_requested",
        "council_session", council.id, workspace_id,
        {"status": council.status, "participant_count": len(participants)},
    )
    db.commit()
    return {"session_id": council.id, "status": council.status}


@router.get("/sessions/{session_id}")
def get_council(
    org_id: str, session_id: str, workspace_id: str,
    db: Session = Depends(get_db), principal: Principal = Depends(get_principal),
):
    require_membership(org_id, principal, db)
    require_workspace_access_from_context(org_id, workspace_id, db)
    council = db.query(CouncilSession).filter_by(
        id=session_id, org_id=org_id, workspace_id=workspace_id,
    ).one_or_none()
    if council is None:
        raise HTTPException(404, "Council session not found")
    participants = db.query(CouncilParticipant).filter_by(
        org_id=org_id, workspace_id=workspace_id, council_session_id=council.id,
    ).order_by(CouncilParticipant.created_at.asc()).all()
    return {
        "session_id": council.id, "stage": council.stage, "status": council.status,
        "source_task_id": council.source_task_id, "created_at": council.created_at,
        "completed_at": council.completed_at,
        "participants": [
            {"wave": p.wave, "lens": p.lens, "anonymous_label": p.anonymous_label,
             "agent_id": p.agent_id, "agent_version_id": p.agent_version_id,
             "execution_id": p.execution_id,
             "status": _status(db.query(Execution).filter_by(
                 id=p.execution_id, org_id=org_id, workspace_id=workspace_id,
             ).one().status),
             "result_sha256": p.result_sha256}
            for p in participants
        ],
    }
