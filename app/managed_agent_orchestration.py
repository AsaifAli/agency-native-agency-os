"""Resolve a versioned, workspace-scoped Claude specialist roster."""
from __future__ import annotations

import re
import uuid
from datetime import datetime

from app.models import Agent, AgentVersion, DataClass

PROVIDER_ORCHESTRATION_EVENT_STATUSES = {
    "session.thread_created": "created",
    "session.thread_status_running": "running",
    "session.thread_status_idle": "idle",
    "session.thread_status_rescheduled": "rescheduled",
    "session.thread_status_terminated": "terminated",
    "agent.thread_message_received": "message_received",
    "agent.thread_message_sent": "message_sent",
    "workflow_run.created": "created",
    "workflow_run.status_running": "running",
    "workflow_run.status_idle": "idle",
    "workflow_run.status_ended": "ended",
    "workflow_run.error": "error",
    "workflow_run.phase_started": "phase_started",
    "workflow_run.phase_ended": "phase_ended",
    "user.define_outcome": "defined",
    "span.outcome_evaluation_start": "evaluating",
    "span.outcome_evaluation_ongoing": "evaluating",
    "span.outcome_evaluation_end": "ended",
}
_PROVIDER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,200}$")


def validate_provider_orchestration_snapshot(
    snapshot: dict, *, expected_session_id: str,
) -> dict:
    """Revalidate adapter output at the worker's durable audit-write boundary."""
    required = {
        "provider_event_id", "provider_session_id", "provider_event_type",
        "status", "session_thread_id", "workflow_run_id", "agent_name",
        "phase_id", "workflow_result_type", "outcome_id", "outcome_result",
        "outcome_iteration", "processed_at", "os_agent_id", "os_agent_version_id",
    }
    if not isinstance(snapshot, dict) or set(snapshot) != required:
        raise ValueError("Provider orchestration event snapshot shape is invalid")
    if (
        not isinstance(expected_session_id, str)
        or _PROVIDER_ID_PATTERN.fullmatch(expected_session_id) is None
        or snapshot["provider_session_id"] != expected_session_id
        or not isinstance(snapshot["provider_event_id"], str)
        or _PROVIDER_ID_PATTERN.fullmatch(snapshot["provider_event_id"]) is None
    ):
        raise ValueError("Provider orchestration event/session identity is invalid")
    event_type = snapshot["provider_event_type"]
    if (
        not isinstance(event_type, str)
        or event_type not in PROVIDER_ORCHESTRATION_EVENT_STATUSES
        or snapshot["status"] != PROVIDER_ORCHESTRATION_EVENT_STATUSES[event_type]
    ):
        raise ValueError("Provider orchestration event type/status is invalid")

    thread_id = snapshot["session_thread_id"]
    thread_event = event_type.startswith("session.thread_") or event_type.startswith("agent.thread_message_")
    if thread_id is not None and (
        not isinstance(thread_id, str) or _PROVIDER_ID_PATTERN.fullmatch(thread_id) is None
    ):
        raise ValueError("Provider orchestration thread identity is invalid")
    if thread_event and thread_id is None:
        raise ValueError("Provider orchestration thread event is missing its thread identity")

    workflow_id = snapshot["workflow_run_id"]
    workflow_event = event_type.startswith("workflow_run.")
    if workflow_event and workflow_id is None:
        raise ValueError("Provider workflow event is missing its workflow identity")
    if workflow_id is not None and (
        not isinstance(workflow_id, str) or _PROVIDER_ID_PATTERN.fullmatch(workflow_id) is None
    ):
        raise ValueError("Provider workflow identity is invalid")
    phase_event = event_type in {"workflow_run.phase_started", "workflow_run.phase_ended"}
    if phase_event and snapshot["phase_id"] is None:
        raise ValueError("Provider workflow phase event is missing its phase identity")

    agent_name = snapshot["agent_name"]
    if agent_name is not None and (
        not isinstance(agent_name, str) or not 1 <= len(agent_name) <= 120
        or any(not char.isprintable() for char in agent_name)
    ):
        raise ValueError("Provider agent attribution is invalid")
    phase_id = snapshot["phase_id"]
    if phase_id is not None and (
        not phase_event
        or not isinstance(phase_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", phase_id) is None
    ):
        raise ValueError("Provider workflow phase identity is invalid or attached to the wrong event")
    workflow_result = snapshot["workflow_result_type"]
    terminal_workflow_event = event_type in {"workflow_run.status_ended", "workflow_run.error"}
    if workflow_result is not None and (
        not terminal_workflow_event
        or not isinstance(workflow_result, str)
        or workflow_result not in {"completed", "error", "stopped"}
    ):
        raise ValueError("Provider workflow result is invalid")

    outcome_event = event_type.startswith("span.outcome_") or event_type == "user.define_outcome"
    outcome_id = snapshot["outcome_id"]
    if outcome_event:
        if not isinstance(outcome_id, str) or _PROVIDER_ID_PATTERN.fullmatch(outcome_id) is None:
            raise ValueError("Provider outcome identity is invalid")
    elif outcome_id is not None:
        raise ValueError("Unexpected provider outcome identity")
    outcome_result = snapshot["outcome_result"]
    if outcome_result is not None and (
        not outcome_event
        or not isinstance(outcome_result, str)
        or outcome_result not in {
            "satisfied", "needs_revision", "max_iterations_reached", "failed", "interrupted",
        }
    ):
        raise ValueError("Provider outcome result is invalid")
    iteration = snapshot["outcome_iteration"]
    if iteration is not None and (
        not outcome_event
        or isinstance(iteration, bool) or not isinstance(iteration, int) or not 0 <= iteration <= 20
    ):
        raise ValueError("Provider outcome iteration is invalid")
    processed_at = snapshot["processed_at"]
    if processed_at is not None:
        if not isinstance(processed_at, str) or len(processed_at) > 64:
            raise ValueError("Provider event processing timestamp is invalid")
        try:
            parsed_timestamp = datetime.fromisoformat(processed_at.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("Provider event processing timestamp is invalid") from None
        if parsed_timestamp.tzinfo is None or parsed_timestamp.utcoffset() is None:
            raise ValueError("Provider event processing timestamp must include a timezone")

    agent_id, version_id = snapshot["os_agent_id"], snapshot["os_agent_version_id"]
    if (agent_id is None) != (version_id is None):
        raise ValueError("Provider OS agent identity must include both agent and version identity")
    if agent_id is not None:
        try:
            if str(uuid.UUID(agent_id)) != agent_id or str(uuid.UUID(version_id)) != version_id:
                raise ValueError("non-canonical UUID")
        except (TypeError, ValueError, AttributeError):
            raise ValueError("Provider OS agent identity is invalid") from None
    return dict(snapshot)


_AGENT_ID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


def validate_multiagent_config(value: object) -> dict:
    if not isinstance(value, dict) or set(value) - {"subagents", "workflows", "advisor_model"}:
        raise ValueError("multiagent must contain only subagents, workflows and advisor_model")
    normalized: dict = {}
    seen: set[tuple[str, str]] = set()
    total_references = 0
    for group in ("subagents", "workflows"):
        entries = value.get(group, [])
        if not isinstance(entries, list) or len(entries) > 20:
            raise ValueError(f"multiagent {group} must contain at most 20 predefined OS Agent references")
        total_references += len(entries)
        if total_references > 20:
            raise ValueError("multiagent combined specialist roster cannot exceed 20 references")
        safe_entries = []
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"agent_id", "version_id"}:
                raise ValueError(f"each multiagent {group} entry must pin an OS Agent and AgentVersion")
            agent_id, version_id = entry.get("agent_id"), entry.get("version_id")
            if not isinstance(agent_id, str) or not _AGENT_ID_RE.fullmatch(agent_id):
                raise ValueError("multiagent must pin an OS Agent ID")
            if not isinstance(version_id, str) or not _AGENT_ID_RE.fullmatch(version_id):
                raise ValueError("multiagent AgentVersion ID is invalid")
            key = (agent_id, version_id)
            if key in seen:
                raise ValueError(f"multiagent {group} references must be unique")
            seen.add(key)
            safe_entries.append({"agent_id": agent_id, "version_id": version_id})
        normalized[group] = safe_entries
    advisor = value.get("advisor_model")
    if advisor is not None:
        if not isinstance(advisor, str) or re.fullmatch(r"claude-[a-z0-9.-]{1,100}", advisor) is None:
            raise ValueError("multiagent advisor_model must be a valid Claude model identifier")
        normalized["advisor_model"] = advisor
    if not normalized["subagents"] and not normalized["workflows"] and advisor is None:
        raise ValueError("multiagent must enable at least one predefined specialist or advisor")
    return normalized


def resolve_provider_multiagent(
    db, *, org_id: str, workspace_id: str, parent_agent_id: str, runtime_config: dict,
) -> tuple[dict, dict]:
    config = validate_multiagent_config(runtime_config.get("multiagent"))
    if not runtime_config.get("provider_agent_id") or not runtime_config.get("provider_agent_version"):
        raise ValueError("multiagent coordinator must pin its provider Agent ID and version")
    provider_roster: dict[str, dict] = {}

    def resolve_group(group: str) -> dict:
        references = config[group]
        if not references:
            return {"type": "disabled"}
        resolved = []
        for reference in references:
            agent = db.query(Agent).filter_by(
                id=reference["agent_id"], org_id=org_id, workspace_id=workspace_id, enabled=True,
            ).one_or_none()
            if agent is None or agent.id == parent_agent_id or agent.current_version_id != reference["version_id"]:
                raise ValueError("multiagent roster contains an unavailable, inactive or self-referencing OS Agent")
            version = db.query(AgentVersion).filter_by(
                id=reference["version_id"], org_id=org_id, workspace_id=workspace_id, agent_id=agent.id,
            ).one_or_none()
            if version is None or version.runtime != "claude_managed_agents" or version.data_class not in {DataClass.public, DataClass.synthetic}:
                raise ValueError("multiagent roster contains an ineligible OS AgentVersion")
            child_config = version.runtime_config or {}
            provider_id = child_config.get("provider_agent_id")
            provider_version = child_config.get("provider_agent_version")
            if (
                not isinstance(provider_id, str)
                or re.fullmatch(r"agent_[A-Za-z0-9_-]{1,60}", provider_id) is None
                or isinstance(provider_version, bool)
                or not isinstance(provider_version, int)
                or provider_version < 1
            ):
                raise ValueError("every predefined specialist must pin its Claude provider Agent ID and version")
            if child_config.get("multiagent") or child_config.get("native_research"):
                raise ValueError("predefined specialists cannot delegate or enable provider web research")
            existing = provider_roster.get(provider_id)
            if existing and existing["agent_version_id"] != version.id:
                raise ValueError("one provider Agent ID cannot map to multiple OS Agent versions")
            if any(
                value["name"] == version.name and value["agent_version_id"] != version.id
                for value in provider_roster.values()
            ):
                raise ValueError("predefined specialist names must be unique for event attribution")
            provider_roster[provider_id] = {
                "agent_id": agent.id, "agent_version_id": version.id, "name": version.name,
                "provider_agent_id": provider_id, "provider_agent_version": provider_version,
                "runtime_config": child_config,
            }
            resolved.append({"type": "agent", "id": provider_id, "version": provider_version})
        return {"type": "enabled", "predefined_agents": resolved, "inline_agents": {"type": "disabled"}}

    provider_config = {
        "type": "multiagent_20261001",
        "subagents": resolve_group("subagents"),
        "workflows": resolve_group("workflows"),
        "advisor": {"type": "enabled", "model": config["advisor_model"]} if config.get("advisor_model") else {"type": "disabled"},
    }
    return provider_config, provider_roster


def persist_provider_child_execution_snapshot(
    db, *, org_id: str, workspace_id: str, execution_id: str, snapshot: dict,
) -> bool:
    """Idempotently persist one provider child-thread lifecycle transition.

    The parent execution remains the billing/lease authority. Child rows are
    independently queryable lifecycle records, not provider-owned executions.
    Provider messages and content are deliberately excluded; usage is not
    attributed unless the provider supplies thread-scoped accounting evidence.
    """
    from sqlalchemy import text

    if not isinstance(snapshot, dict):
        raise ValueError("Child execution lifecycle snapshot must be an object")
    snapshot = validate_provider_orchestration_snapshot(
        snapshot, expected_session_id=snapshot.get("provider_session_id"),
    )
    event_type = snapshot["provider_event_type"]
    if not event_type.startswith("session.thread_"):
        return False
    thread_id = snapshot["session_thread_id"]
    if not isinstance(thread_id, str):
        raise ValueError("Child execution lifecycle event is missing its provider thread")
    status = snapshot["status"]
    if status not in {"created", "running", "idle", "rescheduled", "terminated"}:
        raise ValueError("Child execution lifecycle status is invalid")
    if not isinstance(org_id, str) or not org_id or not isinstance(workspace_id, str) or not workspace_id:
        raise ValueError("Child execution tenant scope is required")
    if not isinstance(execution_id, str) or not execution_id:
        raise ValueError("Child execution parent identity is required")

    processed_at = snapshot.get("processed_at")
    db.execute(
        text("""
            INSERT INTO provider_child_executions (
                id, org_id, workspace_id, parent_execution_id,
                provider_session_id, provider_thread_id, provider_agent_name,
                os_agent_id, os_agent_version_id, status,
                first_provider_event_id, last_provider_event_id,
                last_provider_event_type, started_at, finished_at,
                created_at, updated_at
            )
            VALUES (
                :id, :org_id, :workspace_id, :parent_execution_id,
                :provider_session_id, :provider_thread_id, :provider_agent_name,
                :os_agent_id, :os_agent_version_id, :status,
                :event_id, :event_id, :event_type,
                CASE WHEN :status = 'running' THEN COALESCE(CAST(:processed_at AS timestamptz), now()) ELSE NULL END,
                CASE WHEN :status = 'terminated' THEN COALESCE(CAST(:processed_at AS timestamptz), now()) ELSE NULL END,
                now(), now()
            )
            ON CONFLICT (org_id, workspace_id, parent_execution_id, provider_thread_id)
            DO UPDATE SET
                provider_agent_name = COALESCE(EXCLUDED.provider_agent_name, provider_child_executions.provider_agent_name),
                os_agent_id = COALESCE(EXCLUDED.os_agent_id, provider_child_executions.os_agent_id),
                os_agent_version_id = COALESCE(EXCLUDED.os_agent_version_id, provider_child_executions.os_agent_version_id),
                status = CASE
                    WHEN provider_child_executions.status = 'terminated'
                        THEN 'terminated'
                    WHEN provider_child_executions.status IN ('running', 'idle', 'rescheduled')
                         AND EXCLUDED.status = 'created'
                        THEN provider_child_executions.status
                    ELSE EXCLUDED.status
                END,
                last_provider_event_id = CASE
                    WHEN provider_child_executions.status = 'terminated'
                         AND EXCLUDED.status != 'terminated'
                        THEN provider_child_executions.last_provider_event_id
                    WHEN provider_child_executions.status IN ('running', 'idle', 'rescheduled')
                         AND EXCLUDED.status = 'created'
                        THEN provider_child_executions.last_provider_event_id
                    ELSE EXCLUDED.last_provider_event_id
                END,
                last_provider_event_type = CASE
                    WHEN provider_child_executions.status = 'terminated'
                         AND EXCLUDED.status != 'terminated'
                        THEN provider_child_executions.last_provider_event_type
                    WHEN provider_child_executions.status IN ('running', 'idle', 'rescheduled')
                         AND EXCLUDED.status = 'created'
                        THEN provider_child_executions.last_provider_event_type
                    ELSE EXCLUDED.last_provider_event_type
                END,
                started_at = COALESCE(provider_child_executions.started_at, EXCLUDED.started_at),
                finished_at = CASE
                    WHEN provider_child_executions.status = 'terminated'
                        THEN provider_child_executions.finished_at
                    WHEN EXCLUDED.status = 'terminated' THEN COALESCE(EXCLUDED.finished_at, now())
                    WHEN EXCLUDED.status IN ('running', 'rescheduled') THEN NULL
                    ELSE provider_child_executions.finished_at
                END,
                updated_at = now()
        """),
        {
            "id": str(uuid.uuid4()),
            "org_id": org_id,
            "workspace_id": workspace_id,
            "parent_execution_id": execution_id,
            "provider_session_id": snapshot["provider_session_id"],
            "provider_thread_id": thread_id,
            "provider_agent_name": snapshot["agent_name"],
            "os_agent_id": snapshot["os_agent_id"],
            "os_agent_version_id": snapshot["os_agent_version_id"],
            "status": status,
            "event_id": snapshot["provider_event_id"],
            "event_type": event_type,
            "processed_at": processed_at,
        },
    )
    return True
