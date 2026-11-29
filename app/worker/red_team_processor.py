"""Workspace-scoped Red Team attempt processor.

The queue processor deliberately has no scenario adapters or evidence writer
registered. Until those reviewed integrations exist, queued scenarios are
closed as not_tested rather than reported as successful.
"""
from __future__ import annotations

from types import MappingProxyType
from typing import Callable

from sqlalchemy.orm import Session

from app.red_team_engine import AssessmentScope, execute_assessment
from app.red_team_models import RedTeamAssessment
from app.worker_service import (
    RedTeamAttemptCapability,
    claim_red_team_attempt,
    complete_red_team_attempt,
)

SessionFactory = Callable[[], Session]
SCENARIO_RUNNERS = MappingProxyType({})


def _load_authorized_scope(
    db: Session, capability: RedTeamAttemptCapability,
) -> AssessmentScope:
    assessment = db.get(RedTeamAssessment, capability.assessment_id)
    if assessment is None:
        raise RuntimeError("claimed Red Team assessment is unavailable in this workspace")

    expected = (
        (assessment.org_id, capability.org_id),
        (assessment.workspace_id, capability.workspace_id),
        (assessment.id, capability.assessment_id),
        (assessment.commit_sha, capability.commit_sha),
        (assessment.target_asset_ref, capability.target_asset_ref),
        (assessment.pack_version, capability.pack_version),
        (assessment.environment, capability.environment),
        (assessment.data_class, capability.data_class),
    )
    if any(left != right for left, right in expected):
        raise RuntimeError("claimed Red Team assessment scope does not match its capability")
    if capability.scenario_id not in assessment.scenario_ids:
        raise RuntimeError("claimed Red Team scenario is not in the authorized manifest")

    return AssessmentScope(
        assessment_id=assessment.id,
        org_id=assessment.org_id,
        workspace_id=assessment.workspace_id,
        asset_id=assessment.target_asset_ref,
        environment=assessment.environment,
        commit_sha=assessment.commit_sha,
        authorization_ref=assessment.authorization_ref,
        authorized_by=assessment.authorized_by_user_id,
        authorized_at=assessment.created_at,
        expires_at=assessment.expires_at,
        data_class=assessment.data_class,
        scenario_ids=(capability.scenario_id,),
        max_scenarios=1,
    )


def process_one_red_team_attempt(
    *, session_factory: SessionFactory, worker_id: str, lease_seconds: int = 120,
) -> bool:
    """Claim and durably record one attempt; return False when queue is empty.

    Scenario adapters remain disabled until an evidence artifact writer and
    integrity verifier are available. The engine therefore emits not_tested,
    never a synthetic pass. Claim and completion use separate transactions so
    no database transaction is held while a scenario adapter might run.
    """
    # Do not lease or finalize work until a reviewed scenario runner and
    # evidence writer are registered. Leaving attempts queued is safer than
    # consuming their retry budget or recording a misleading not_tested result.
    if not SCENARIO_RUNNERS:
        return False

    with session_factory() as db:
        capability = claim_red_team_attempt(
            db, worker_id=worker_id, lease_seconds=lease_seconds,
        )
        if capability is None:
            return False
        scope = _load_authorized_scope(db, capability)
        db.commit()

    assessment_result = execute_assessment(scope, runners=SCENARIO_RUNNERS)
    scenario_result = assessment_result.results[0]
    if scenario_result.passed is not None:
        # No trusted evidence persistence adapter is registered. Fail closed
        # rather than persist a pass/fail claim whose evidence cannot be verified.
        result = {"outcome": "not_tested", "passed": None}
        evidence_references = []
        findings = []
    elif scenario_result.outcome == "not_tested":
        result = {"outcome": "not_tested", "passed": None}
        evidence_references = []
        findings = []
    else:
        result = {"outcome": "error", "passed": None}
        evidence_references = []
        findings = []

    with session_factory() as db:
        completed = complete_red_team_attempt(
            db, capability,
            result=result,
            evidence_references=evidence_references,
            findings=findings,
        )
        if not completed:
            raise RuntimeError("Red Team attempt completion was rejected by its lease fence")
        db.commit()
    return True
