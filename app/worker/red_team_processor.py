"""Workspace-scoped Red Team attempt processor.

The default adapter registry is intentionally empty. Trusted application
wiring may inject reviewed scenario runners and a private evidence provider;
without both, the worker leaves queued attempts untouched.
"""
from __future__ import annotations

from types import MappingProxyType
from typing import Callable, Mapping

from sqlalchemy.orm import Session

from app.artifact_storage import PrivateObjectStorage
from app.red_team_engine import AssessmentScope, Runner, execute_assessment, get_scenario, list_scenarios
from app.red_team_evidence import RedTeamEvidenceError, write_red_team_evidence
from app.red_team_models import RedTeamAssessment
from app.worker_service import (
    RedTeamAttemptCapability,
    claim_red_team_attempt,
    complete_red_team_attempt,
)

SessionFactory = Callable[[], Session]
SCENARIO_RUNNERS = MappingProxyType({})
_REQUIRED_SCENARIO_IDS = frozenset(scenario.id for scenario in list_scenarios())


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
    scenario_runners: Mapping[str, Runner] | None = None,
    evidence_storage: PrivateObjectStorage | None = None,
) -> bool:
    """Process one attempt only when every built-in scenario is supported.

    An empty or partial registry is a hard no-op, preserving queued attempts
    and their retry budget. Claim and completion use separate transactions so
    no database transaction is held while an adapter executes.
    """
    trusted_runners = scenario_runners if scenario_runners is not None else SCENARIO_RUNNERS
    # Do not lease or finalize work until a reviewed scenario runner and
    # evidence writer are registered. Leaving attempts queued is safer than
    # consuming their retry budget or recording a misleading not_tested result.
    if (
        not _REQUIRED_SCENARIO_IDS.issubset(trusted_runners)
        or evidence_storage is None
    ):
        return False

    with session_factory() as db:
        capability = claim_red_team_attempt(
            db, worker_id=worker_id, lease_seconds=lease_seconds,
        )
        if capability is None:
            return False
        scope = _load_authorized_scope(db, capability)
        db.commit()

    assessment_result = execute_assessment(scope, runners=trusted_runners)
    scenario_result = assessment_result.results[0]
    evidence_references = []
    findings = []
    if scenario_result.passed is not None and evidence_storage is not None:
        try:
            evidence_receipt = write_red_team_evidence(
                evidence_storage,
                org_id=capability.org_id,
                workspace_id=capability.workspace_id,
                assessment_id=capability.assessment_id,
                attempt_id=capability.attempt_id,
                scenario_id=capability.scenario_id,
                data_class=capability.data_class,
                evidence=scenario_result.evidence or {},
            )
            evidence_references = [evidence_receipt.reference]
            result = {"outcome": "passed" if scenario_result.passed else "failed", "passed": scenario_result.passed}
            if scenario_result.passed is False:
                scenario = get_scenario(capability.scenario_id)
                findings = [{
                    "finding_key": f"{scenario.id}:attempt-{capability.attempt_number}",
                    "title": f"Security control failure: {scenario.title}",
                    "description": (
                        "The authorized assessment observed behavior inconsistent with the expected secure behavior. "
                        f"Objective: {scenario.objective} "
                        f"Expected: {scenario.expected_secure_behavior}"
                    ),
                    "severity": scenario.severity,
                    "confidence": "high",
                    "evidence_references": evidence_references,
                    "remediation_guidance": (
                        "Enforce the expected security control, add a regression test for this scenario, "
                        "and independently retest the same target commit."
                    ),
                }]
        except RedTeamEvidenceError:
            result = {"outcome": "error", "passed": None}
    elif scenario_result.outcome == "not_tested":
        result = {"outcome": "not_tested", "passed": None}
    else:
        result = {"outcome": "error", "passed": None}

    if result["outcome"] == "failed" and evidence_references:
        scenario = get_scenario(capability.scenario_id)
        findings = [{
            "finding_key": f"{scenario.id}:attempt-{capability.attempt_number}",
            "title": f"Security control failure: {scenario.title}",
            "description": (
                "The authorized assessment observed behavior inconsistent with the expected secure behavior. "
                f"Objective: {scenario.objective} "
                f"Expected: {scenario.expected_secure_behavior}"
            ),
            "severity": scenario.severity,
            "confidence": "high" if scope.data_class == "synthetic" else "medium",
            "evidence_references": evidence_references,
            "remediation_guidance": (
                "Enforce the expected security control, add a regression test for this scenario, "
                "and independently retest the same target commit."
            ),
        }]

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
