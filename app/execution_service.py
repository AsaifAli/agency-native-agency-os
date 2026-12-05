
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from fastapi import HTTPException

from app.config import settings
from app.audit import record_event
from app.data_protection import DataProtectionBlocked, sanitize_text
from app.agent_registry_service import ensure_initial_agent_version
from app.models import (
    Agent, DataClass, Execution, ExecutionStatus, Task, Workspace,
)
from app.domain_models import Milestone, Project
from app.security_models import ClientRuntimeAuthorization, MachineIdentity
from app.policy import assert_managed_agents_eligible
from app.integrations.runtime_registry import is_runtime_available
from app.workforce_models import WorkforceMember, WorkforceCapability


class ExecutionServiceError(Exception):
    """Base exception for execution service errors."""


class ResourceNotFound(ExecutionServiceError):
    pass


class ExecutionConflict(ExecutionServiceError):
    pass


class AgentNotEnabled(ExecutionServiceError):
    pass


class PolicyViolation(ExecutionServiceError):
    pass


def _validate_runtime_policy(agent: Agent, *, client_authorization=None) -> None:
    # Reject unavailable runtimes before queueing. This registry is shared
    # with the worker factory so API and worker capabilities cannot drift.
    if not is_runtime_available(agent.runtime):
        raise PolicyViolation(
            "The agent runtime is not configured for this environment"
        )

    if agent.runtime == "mock" and agent.data_class != DataClass.synthetic:
        raise PolicyViolation(
            "The mock runtime is restricted to synthetic data"
        )

    # No confidential or regulated workload is eligible until an
    # alternative runtime has been explicitly assessed and approved.
    if agent.data_class in {DataClass.confidential, DataClass.regulated}:
        raise PolicyViolation(
            "No approved runtime route is configured for this data class"
        )

    # Client authorization must come from a trusted backend process.
    # It is deliberately not accepted as a caller-provided value here.
    if agent.data_class == DataClass.commercial:
        if (
            client_authorization is None
            or agent.runtime != "claude_managed_agents"
            or client_authorization.runtime != "claude_managed_agents"
            or client_authorization.data_class != "commercial"
            or client_authorization.revoked_at is not None
            or (
                client_authorization.expires_at.replace(tzinfo=timezone.utc)
                if client_authorization.expires_at.tzinfo is None
                else client_authorization.expires_at.astimezone(timezone.utc)
            ) <= datetime.now(timezone.utc)
        ):
            raise PolicyViolation(
                "Commercial data requires an active founder-approved client runtime authorization"
            )

    if agent.runtime == "claude_managed_agents":
        try:
            assert_managed_agents_eligible(
                agent.data_class,
                client_authorized=client_authorization is not None,
            )
        except HTTPException as exc:
            raise PolicyViolation(str(exc)) from exc


def _same_request(
    existing: Execution,
    *,
    workspace_id: str,
    task_id: str,
    agent_id: str,
    requested_by: str,
    required_capability_action: str | None,
    provider_outcome: dict | None,
    client_runtime_authorization_id: str | None,
    sandbox_code: str | None,
) -> bool:
    if required_capability_action is None:
        capability_matches = existing.required_capability_action in {
            None, "task.execute", "research.execute", "report.generate",
        }
    else:
        capability_matches = (
            existing.required_capability_action == required_capability_action
        )
    return (
        existing.workspace_id == workspace_id
        and existing.task_id == task_id
        and existing.agent_id == agent_id
        and existing.requested_by == requested_by
        and capability_matches
        and (existing.request_metadata or {}).get("provider_outcome") == provider_outcome
        and (existing.request_metadata or {}).get("sandbox_code") == sandbox_code
        and existing.client_runtime_authorization_id == client_runtime_authorization_id
    )


def create_execution(
    db: Session,
    *,
    org_id: str,
    workspace_id: str,
    task_id: str,
    agent_id: str,
    requested_by: str,
    idempotency_key: str,
    max_attempts: int = 3,
    required_capability_action: str | None = None,
    provider_outcome: dict | None = None,
    client_runtime_authorization_id: str | None = None,
    sandbox_code: str | None = None,
) -> Execution:
    """
    Create a queued execution.

    The caller owns the transaction and must commit or roll back.
    This function never dispatches work or calls an AI provider.
    """

    normalized_sandbox_code = None
    if sandbox_code is not None:
        try:
            normalized_sandbox_code, sandbox_report = sanitize_text(sandbox_code)
        except DataProtectionBlocked as exc:
            raise PolicyViolation("Sandbox source failed Data Protection Gateway checks") from exc
        if normalized_sandbox_code != sandbox_code or sandbox_report:
            raise PolicyViolation("Sandbox source contains data requiring redaction")
    normalized_outcome = None
    if provider_outcome is not None:
        if not isinstance(provider_outcome, dict) or set(provider_outcome) != {"description", "rubric", "max_iterations"}:
            raise ValueError("provider_outcome must contain description, rubric and max_iterations")
        description, rubric = provider_outcome.get("description"), provider_outcome.get("rubric")
        iterations = provider_outcome.get("max_iterations")
        if (
            not isinstance(description, str) or not 10 <= len(description.strip()) <= 3000
            or not isinstance(rubric, str) or not 20 <= len(rubric.strip()) <= 8000
            or isinstance(iterations, bool) or not isinstance(iterations, int) or not 1 <= iterations <= 3
        ):
            raise ValueError("provider_outcome fields are invalid")
        try:
            safe_description, _ = sanitize_text(description.strip())
            safe_rubric, _ = sanitize_text(rubric.strip())
        except DataProtectionBlocked as exc:
            raise PolicyViolation("Provider outcome text failed Data Protection Gateway checks") from exc
        if len(safe_description) < 10 or len(safe_rubric) < 20:
            raise ValueError("provider_outcome text is empty after data protection")
        normalized_outcome = {
            "description": safe_description,
            "rubric": safe_rubric,
            "max_iterations": iterations,
        }

    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    if required_capability_action not in (
        None, "task.execute", "research.execute", "report.generate", "plan.generate"
    ):
        raise ValueError("Unsupported execution capability action")
    required_actions = (
        {required_capability_action}
        if required_capability_action is not None
        else {"task.execute", "research.execute", "report.generate"}
    )

    # Check for an existing request first. Repeated requests with the
    # same key and same identity return the original execution.
    existing = (
        db.query(Execution)
        .filter_by(
            org_id=org_id,
            idempotency_key=idempotency_key,
        )
        .first()
    )

    if existing:
        if not _same_request(
            existing,
            workspace_id=workspace_id,
            task_id=task_id,
            agent_id=agent_id,
            requested_by=requested_by,
            required_capability_action=required_capability_action,
            provider_outcome=normalized_outcome,
            client_runtime_authorization_id=client_runtime_authorization_id,
            sandbox_code=normalized_sandbox_code,
        ):
            raise ExecutionConflict(
                "Idempotency key was already used for a different execution"
            )
        return existing

    # Validate every resource within the requested organization and
    # workspace. Do not trust IDs supplied by the caller independently.
    workspace = (
        db.query(Workspace)
        .filter_by(id=workspace_id, org_id=org_id)
        .first()
    )
    if not workspace:
        raise ResourceNotFound("Workspace not found")

    task = (
        db.query(Task)
        .filter_by(
            id=task_id,
            org_id=org_id,
            workspace_id=workspace_id,
        )
        .first()
    )
    if not task:
        raise ResourceNotFound("Task not found")

    agent = (
        db.query(Agent)
        .filter_by(
            id=agent_id,
            org_id=org_id,
            workspace_id=workspace_id,
        )
        .first()
    )
    if not agent:
        raise ResourceNotFound("Agent not found")

    if not agent.enabled:
        raise AgentNotEnabled("Agent is not enabled for execution")

    workforce_member = db.query(WorkforceMember).filter_by(
        org_id=org_id, workspace_id=workspace_id, agent_id=agent.id
    ).one_or_none()
    if workforce_member is not None:
        if workforce_member.status != "active" or workforce_member.is_founder_reserved:
            raise AgentNotEnabled("Workforce member is not active for execution")
        grants = db.query(WorkforceCapability).filter_by(
            org_id=org_id, workspace_id=workspace_id,
            member_id=workforce_member.id, enabled=True,
        ).all()
        eligible_grant = None
        effective_capability_action = required_capability_action
        for grant in sorted(grants, key=lambda item: (item.capability_key, item.id)):
            eligible_actions = sorted(
                set(grant.allowed_actions or []) & required_actions
            )
            if (
                agent.data_class.value in (grant.allowed_data_classes or [])
                and eligible_actions
                and not (grant.tool_allowlist or [])
            ):
                eligible_grant = grant
                if effective_capability_action is None:
                    effective_capability_action = eligible_actions[0]
                break
        if eligible_grant is None:
            raise AgentNotEnabled(
                "Workforce member requires an enabled data-eligible execution capability with no ungoverned tools"
            )
    else:
        effective_capability_action = required_capability_action or "task.execute"

    if agent.runtime == "mock" and agent.data_class != DataClass.synthetic:
        raise PolicyViolation("The mock runtime is restricted to synthetic data")

    client_id = None
    client_authorization = None
    if agent.data_class == DataClass.commercial:
        if agent.runtime != "claude_managed_agents":
            raise PolicyViolation("Only Claude Managed Agents can process commercial data with synthetic data controls")
        if not client_runtime_authorization_id:
            raise PolicyViolation("Commercial execution requires a founder-approved client runtime authorization")
        if not task.milestone_id:
            raise PolicyViolation("Commercial execution task must be linked to a client project milestone")
        milestone = db.query(Milestone).filter_by(
            id=task.milestone_id, org_id=org_id, workspace_id=workspace_id,
        ).first()
        project = db.query(Project).filter_by(
            id=milestone.project_id if milestone else None,
            org_id=org_id, workspace_id=workspace_id,
        ).first() if milestone else None
        if project is None or not project.client_id:
            raise PolicyViolation("Commercial execution task must resolve to one client-owned project")
        client_id = project.client_id
        now = datetime.now(timezone.utc)
        # Lock the machine identity before its client grant. Session creation,
        # tool authorization and revocation use the same identity -> grant order.
        machine_identity = db.query(MachineIdentity).filter_by(
            org_id=org_id, workspace_id=workspace_id,
            subject_type="agent", subject_id=agent.id, revoked_at=None,
        ).filter(MachineIdentity.expires_at > now).with_for_update().first()
        client_authorization = None
        if machine_identity is not None:
            client_authorization = db.query(ClientRuntimeAuthorization).filter_by(
                id=client_runtime_authorization_id,
                org_id=org_id, workspace_id=workspace_id,
                client_id=client_id, machine_identity_id=machine_identity.id,
                runtime="claude_managed_agents", data_class="commercial", revoked_at=None,
            ).filter(ClientRuntimeAuthorization.expires_at > now).with_for_update().first()
        if client_authorization is None:
            raise PolicyViolation("Client runtime authorization is invalid, expired, revoked, or bound to another agent/client")
    elif client_runtime_authorization_id is not None:
        raise PolicyViolation("Client runtime authorization is only valid for commercial executions")

    agent_version = ensure_initial_agent_version(db, agent, created_by=requested_by)
    _validate_runtime_policy(agent, client_authorization=client_authorization)
    if agent.runtime == "sandbox":
        if agent.data_class not in {DataClass.synthetic, DataClass.public} or not isinstance(normalized_sandbox_code, str) or not normalized_sandbox_code.strip() or len(normalized_sandbox_code.encode("utf-8")) > 20000:
            raise PolicyViolation("Sandbox requires bounded Python code and synthetic/public classification")
    elif sandbox_code is not None:
        raise PolicyViolation("sandbox_code is accepted only for the sandbox runtime")
    if client_authorization is not None and (
        agent_version.runtime != client_authorization.runtime
        or getattr(agent_version.data_class, "value", agent_version.data_class) != client_authorization.data_class
    ):
        raise PolicyViolation("Pinned agent version does not match the approved client runtime authorization")
    if normalized_outcome is not None and (
        agent_version.runtime != "claude_managed_agents"
        or agent_version.data_class not in {DataClass.public, DataClass.synthetic}
    ):
        raise PolicyViolation("Claude native Outcomes are restricted to public or synthetic Managed Agents executions")

    # The OS owns the absolute deadline. Managed Agents use the immutable
    # timeout on the exact AgentVersion pinned below; other runtimes retain
    # the existing worker-wide timeout until an explicit policy is defined.
    timeout_seconds = settings.worker_execution_timeout_seconds
    if agent_version.runtime == "claude_managed_agents":
        runtime_config = agent_version.runtime_config or {}
        version_timeout = runtime_config.get(
            "timeout_seconds", settings.claude_managed_timeout_seconds,
        )
        if (
            isinstance(version_timeout, bool)
            or not isinstance(version_timeout, int)
            or not 30 <= version_timeout <= 3600
        ):
            raise ValueError("Pinned Managed Agents timeout is invalid")
        timeout_seconds = min(timeout_seconds, version_timeout)
    deadline_at = datetime.now(timezone.utc) + timedelta(seconds=timeout_seconds)

    execution = Execution(
        org_id=org_id,
        workspace_id=workspace_id,
        task_id=task.id,
        agent_id=agent.id,
        agent_version_id=agent_version.id,
        required_capability_action=effective_capability_action,
        workforce_member_id=workforce_member.id if workforce_member is not None else None,
        requested_by=requested_by,
        idempotency_key=idempotency_key,
        runtime=agent_version.runtime,
        data_class=agent_version.data_class,
        client_authorized=False,
        client_id=client_id,
        client_runtime_authorization_id=client_authorization.id if client_authorization is not None else None,
        status=ExecutionStatus.queued,
        attempt_count=0,
        max_attempts=max_attempts,
        deadline_at=deadline_at,
        request_metadata={**({"provider_outcome": normalized_outcome} if normalized_outcome is not None else {}), **({"sandbox_code": normalized_sandbox_code} if normalized_sandbox_code is not None else {})},
    )

    # The database unique constraint is the final protection against
    # concurrent requests racing with the same organization/key pair.
    try:
        with db.begin_nested():
            db.add(execution)
            db.flush()
    except IntegrityError:
        existing = (
            db.query(Execution)
            .filter_by(
                org_id=org_id,
                idempotency_key=idempotency_key,
            )
            .first()
        )
        if existing is None:
            raise

        if not _same_request(
            existing,
            workspace_id=workspace_id,
            task_id=task_id,
            agent_id=agent_id,
            requested_by=requested_by,
            required_capability_action=required_capability_action,
            provider_outcome=normalized_outcome,
            client_runtime_authorization_id=client_runtime_authorization_id,
            sandbox_code=sandbox_code,
        ):
            raise ExecutionConflict(
                "Idempotency key was already used for a different execution"
            )
        return existing

    record_event(
        db,
        org_id,
        requested_by,
        "execution.queued",
        "execution",
        execution.id,
        workspace_id,
        {
            "task_id": task.id,
            "agent_id": agent.id,
            "agent_version_id": agent_version.id,
            "agent_version_sha256": agent_version.config_sha256,
            "required_capability_action": effective_capability_action,
            "runtime": agent_version.runtime,
            "data_class": agent_version.data_class.value,
        },
    )

    return execution

def current_execution_authorization_error(
    db: Session,
    execution: Execution,
    agent: Agent,
) -> tuple[str, str] | None:
    """Recheck live grants under the same row locks used by lifecycle mutations.

    Lock order is Agent -> MachineIdentity -> ClientRuntimeAuthorization ->
    WorkforceMember -> WorkforceCapability. Tool sessions use identity -> grant
    -> session, and grant revocation uses grant -> sessions. The worker commits
    this decision before provider I/O, giving revocation and dispatch a DB order.
    """
    # Confidential and regulated workloads remain ineligible. Commercial
    # workloads require a live client grant and an unchanged task/project binding.
    if execution.data_class in {DataClass.confidential, DataClass.regulated}:
        return ("DATA_CLASS_NOT_ELIGIBLE", "No approved runtime route is configured for this data class.")
    locked_agent = (
        db.query(Agent)
        .filter_by(
            id=execution.agent_id,
            org_id=execution.org_id,
            workspace_id=execution.workspace_id,
        )
        .with_for_update()
        .populate_existing()
        .one_or_none()
    )
    if locked_agent is None or not locked_agent.enabled:
        return ("AGENT_DISABLED", "Agent was disabled or removed after this execution was queued.")

    if execution.data_class == DataClass.commercial:
        if not execution.client_runtime_authorization_id:
            if execution.client_authorized:
                return ("CLIENT_AUTHORIZATION_REQUIRED", "Commercial execution requires a client-specific founder authorization.")
            return ("CLIENT_AUTHORIZATION_INVALID", "Commercial execution has no client-specific founder authorization.")
        now = datetime.now(timezone.utc)
        task = db.query(Task).filter_by(
            id=execution.task_id, org_id=execution.org_id, workspace_id=execution.workspace_id,
        ).first()
        milestone = db.query(Milestone).filter_by(
            id=task.milestone_id if task else None,
            org_id=execution.org_id, workspace_id=execution.workspace_id,
        ).first() if task and task.milestone_id else None
        project = db.query(Project).filter_by(
            id=milestone.project_id if milestone else None,
            org_id=execution.org_id, workspace_id=execution.workspace_id,
        ).first() if milestone else None
        machine_identity = db.query(MachineIdentity).filter_by(
            org_id=execution.org_id, workspace_id=execution.workspace_id,
            subject_type="agent", subject_id=locked_agent.id, revoked_at=None,
        ).filter(MachineIdentity.expires_at > now).with_for_update().first()
        grant = None
        if machine_identity is not None:
            grant = db.query(ClientRuntimeAuthorization).filter_by(
                id=execution.client_runtime_authorization_id,
                org_id=execution.org_id, workspace_id=execution.workspace_id,
                client_id=execution.client_id, machine_identity_id=machine_identity.id,
                runtime=execution.runtime, data_class="commercial", revoked_at=None,
            ).filter(ClientRuntimeAuthorization.expires_at > now).with_for_update().first()
        if (
            execution.runtime != "claude_managed_agents"
            or not execution.client_id
            or project is None or project.client_id != execution.client_id
            or grant is None
        ):
            return ("CLIENT_AUTHORIZATION_INVALID", "Client runtime authorization or task/client binding is no longer valid.")

    member_query = db.query(WorkforceMember).filter_by(
        org_id=execution.org_id,
        workspace_id=execution.workspace_id,
        agent_id=locked_agent.id,
    ).with_for_update().populate_existing()
    if execution.workforce_member_id:
        member_query = member_query.filter_by(id=execution.workforce_member_id)
    member = member_query.one_or_none()
    if member is None:
        if execution.workforce_member_id:
            return (
                "WORKFORCE_MEMBER_UNAVAILABLE",
                "The workforce member bound to this execution is no longer visible or available.",
            )
        return None  # Legacy non-workforce executions have no pinned member ID.
    if member.status != "active" or member.is_founder_reserved:
        return (
            "WORKFORCE_MEMBER_INACTIVE",
            "Workforce membership was disabled or reserved after this execution was queued.",
        )

    required_actions = (
        {execution.required_capability_action}
        if execution.required_capability_action
        else {"task.execute", "research.execute", "report.generate"}
    )
    grants = (
        db.query(WorkforceCapability)
        .filter_by(
            org_id=execution.org_id,
            workspace_id=execution.workspace_id,
            member_id=member.id,
            enabled=True,
        )
        .order_by(WorkforceCapability.id.asc())
        .with_for_update()
        .populate_existing()
        .all()
    )
    eligible = any(
        execution.data_class.value in (grant.allowed_data_classes or [])
        and bool(set(grant.allowed_actions or []) & required_actions)
        and not (grant.tool_allowlist or [])
        for grant in grants
    )
    if not eligible:
        return (
            "WORKFORCE_CAPABILITY_REVOKED",
            "No current enabled capability authorizes this execution's action and data class.",
        )
    return None

