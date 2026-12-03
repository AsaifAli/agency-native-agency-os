"""Workspace-scoped Red Team attempt processor.

The default adapter registry is intentionally empty. Trusted application
wiring may inject reviewed scenario runners and a private evidence provider;
without both, the worker leaves queued attempts untouched.
"""
from __future__ import annotations

from datetime import datetime, timezone
from threading import Event, Thread
from types import MappingProxyType
from typing import Callable, Mapping

from sqlalchemy.orm import Session

from app.artifact_storage import PrivateObjectStorage
from app.config import settings
from app.red_team_attestation import (
    sign_runner_attestation,
    validate_runner_signing_configuration,
)
from app.red_team_engine import (
    AssessmentCancelled, AssessmentScope, Runner, execute_assessment, get_scenario, list_scenarios,
)
from app.red_team_models import RedTeamAssessment
from app.red_team_evidence import RedTeamEvidenceError, write_red_team_evidence
from app.worker_service import (
    RedTeamAttemptCapability,
    claim_red_team_attempt,
    complete_red_team_attempt,
    get_red_team_assessment_scope,
    renew_red_team_attempt_lease,
)

SessionFactory = Callable[[], Session]
SCENARIO_RUNNERS = MappingProxyType({})


def _raise_if_cancelled(cancel_event: Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise AssessmentCancelled("Red Team assessment was cancelled")


_REQUIRED_SCENARIO_IDS = frozenset(scenario.id for scenario in list_scenarios())


class _AttemptLeaseHeartbeat:
    """Renew one claimed attempt while its trusted adapter and evidence store run."""

    def __init__(
        self, *, session_factory: SessionFactory,
        capability: RedTeamAttemptCapability, lease_seconds: int,
        interval_seconds: float | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._capability = capability
        self._lease_seconds = lease_seconds
        self._interval_seconds = (
            max(1.0, lease_seconds / 3)
            if interval_seconds is None else interval_seconds
        )
        if self._interval_seconds <= 0:
            raise ValueError("heartbeat interval must be positive")
        self._stop_event = Event()
        self._failed_event = Event()
        self._thread = Thread(target=self._run, name="red-team-attempt-heartbeat", daemon=True)

    def _run(self) -> None:
        while not self._stop_event.wait(self._interval_seconds):
            try:
                with self._session_factory() as db:
                    renew_red_team_attempt_lease(
                        db, self._capability, lease_seconds=self._lease_seconds,
                    )
                    db.commit()
            except Exception:
                # Keep database/provider details out of worker logs and results.
                self._failed_event.set()
                self._stop_event.set()
                return

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._thread.join(timeout=self._interval_seconds + 1)
        if self._thread.is_alive():
            self._failed_event.set()

    def raise_if_failed(self) -> None:
        if self._failed_event.is_set():
            raise RuntimeError("Red Team attempt lease heartbeat failed")


def _load_authorized_scope(
    db: Session, capability: RedTeamAttemptCapability,
) -> AssessmentScope:
    if db.get_bind().dialect.name != "sqlite":
        scope = get_red_team_assessment_scope(db, capability)
        return AssessmentScope(
            assessment_id=scope.assessment_id,
            org_id=scope.org_id,
            workspace_id=scope.workspace_id,
            asset_id=scope.target_asset_ref,
            environment=scope.environment,
            commit_sha=scope.commit_sha,
            authorization_ref=scope.authorization_ref,
            authorized_by=scope.authorized_by_user_id,
            authorized_at=scope.authorized_at,
            expires_at=scope.expires_at,
            data_class=scope.data_class,
            scenario_ids=(scope.scenario_id,),
            max_scenarios=1,
        )

    # The worker claim RPC refuses non-PostgreSQL databases. This fallback is
    # only for isolated SQLite unit tests that exercise the pure processor.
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




def _discard_uncommitted_evidence(
    storage: PrivateObjectStorage,
    capability: RedTeamAttemptCapability,
    receipt: object,
) -> None:
    """Best-effort exact-version cleanup when evidence was never committed to the attempt."""
    artifact_id = getattr(receipt, "artifact_id", None)
    object_version = getattr(receipt, "object_version", None)
    if not isinstance(artifact_id, str) or not isinstance(object_version, str):
        raise RuntimeError("uncommitted Red Team evidence receipt is invalid")
    try:
        deleted = storage.delete_private(
            org_id=capability.org_id,
            workspace_id=capability.workspace_id,
            artifact_id=artifact_id,
            object_version=object_version,
        )
        if deleted is not True:
            raise RuntimeError("private evidence provider did not confirm exact-version deletion")
    except Exception:
        # Never log provider response bodies or credentials. A separate orphan
        # reconciliation process remains necessary for provider-side failures.
        import logging
        logging.getLogger(__name__).warning(
            "Uncommitted Red Team evidence requires orphan reconciliation: artifact_id=%s",
            artifact_id,
        )


def process_one_red_team_attempt(
    *, session_factory: SessionFactory, worker_id: str, lease_seconds: int = 120,
    scenario_runners: Mapping[str, Runner] | None = None,
    evidence_storage: PrivateObjectStorage | None = None,
    cancel_event: Event | None = None,
    synthetic_only: bool = False,
) -> bool:
    """Process one attempt only when every built-in scenario is supported.

    An empty or partial registry is a hard no-op, preserving queued attempts
    and their retry budget. Claim and completion use separate transactions so
    no database transaction is held while an adapter executes.
    """
    if cancel_event is not None and cancel_event.is_set():
        return False
    # No Red Team execution is enabled in production until a separate,
    # isolated sandbox broker and reviewed client-target adapters are deployed.
    if settings.app_env.lower() == "production":
        return False
    trusted_runners = scenario_runners if scenario_runners is not None else SCENARIO_RUNNERS
    # Do not lease or finalize work until a reviewed scenario runner and
    # evidence writer are registered. Leaving attempts queued is safer than
    # consuming their retry budget or recording a misleading not_tested result.
    if (
        not _REQUIRED_SCENARIO_IDS.issubset(trusted_runners)
        or evidence_storage is None
    ):
        return False
    runner_signing_enabled = validate_runner_signing_configuration(
        runner_id=settings.red_team_runner_id,
        key_id=settings.red_team_runner_key_id,
        private_key_b64=settings.red_team_runner_private_key_b64,
        trusted_runner_keys_json=settings.red_team_trusted_runner_keys_json,
        runner_image_digest=settings.red_team_runner_image_digest,
        toolchain_digest=settings.red_team_toolchain_digest,
    )
    if not runner_signing_enabled:
        return False

    with session_factory() as db:
        capability = claim_red_team_attempt(
            db, worker_id=worker_id, lease_seconds=lease_seconds,
        )
        if capability is None:
            return False
        scope = _load_authorized_scope(db, capability)
        if synthetic_only and (
            scope.data_class != "synthetic"
            or not scope.asset_id.startswith("synthetic://")
        ):
            raise RuntimeError(
                "synthetic runner is restricted to synthetic:// assets and synthetic data"
            )
        db.commit()

    heartbeat = _AttemptLeaseHeartbeat(
        session_factory=session_factory,
        capability=capability,
        lease_seconds=lease_seconds,
    )
    heartbeat.start()
    evidence_receipt = None
    try:
        try:
            execution_started_at = datetime.now(timezone.utc)
            assessment_result = execute_assessment(
                scope,
                runners=trusted_runners,
                cancel_event=cancel_event,
                timeout_seconds=settings.red_team_attempt_timeout_seconds,
            )
            heartbeat.raise_if_failed()
            _raise_if_cancelled(cancel_event)
            scenario_result = assessment_result.results[0]
            evidence_references = []
            findings = []
            if scenario_result.passed is not None:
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
                    _raise_if_cancelled(cancel_event)
                    result = {
                        "outcome": "passed" if scenario_result.passed else "failed",
                        "passed": scenario_result.passed,
                    }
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
            heartbeat.raise_if_failed()
        finally:
            heartbeat.stop()
        heartbeat.raise_if_failed()
        _raise_if_cancelled(cancel_event)
        execution_finished_at = datetime.now(timezone.utc)
        if result["outcome"] in {"passed", "failed"}:
            attestation_payload = {
                "schema_version": 1,
                "runner_id": settings.red_team_runner_id,
                "key_id": settings.red_team_runner_key_id,
                "runner_image_digest": settings.red_team_runner_image_digest,
                "toolchain_digest": settings.red_team_toolchain_digest,
                "org_id": capability.org_id,
                "workspace_id": capability.workspace_id,
                "assessment_id": capability.assessment_id,
                "attempt_id": capability.attempt_id,
                "scenario_id": capability.scenario_id,
                "attempt_number": capability.attempt_number,
                "target_asset_ref": capability.target_asset_ref,
                "commit_sha": capability.commit_sha,
                "environment": capability.environment,
                "data_class": capability.data_class,
                "pack_version": capability.pack_version,
                "outcome": result["outcome"],
                "passed": result["passed"],
                "evidence_references": evidence_references,
                "execution_started_at": execution_started_at.isoformat(),
                "execution_finished_at": execution_finished_at.isoformat(),
            }
            result["runner_attestation"] = sign_runner_attestation(
                payload=attestation_payload,
                private_key_b64=settings.red_team_runner_private_key_b64,
            )
    except Exception:
        if evidence_receipt is not None:
            _discard_uncommitted_evidence(evidence_storage, capability, evidence_receipt)
        raise

    _raise_if_cancelled(cancel_event)
    with session_factory() as db:
        try:
            completed = complete_red_team_attempt(
                db, capability,
                result=result,
                evidence_references=evidence_references,
                findings=findings,
            )
            if completed:
                _raise_if_cancelled(cancel_event)
        except Exception:
            db.rollback()
            if evidence_receipt is not None:
                _discard_uncommitted_evidence(evidence_storage, capability, evidence_receipt)
            raise
        if not completed:
            db.rollback()
            if evidence_receipt is not None:
                _discard_uncommitted_evidence(evidence_storage, capability, evidence_receipt)
            raise RuntimeError("Red Team attempt completion was rejected by its lease fence")
        # A commit error can have an ambiguous outcome. Do not delete evidence
        # in that case; reconciliation must determine whether the DB commit landed.
        db.commit()
    return True
