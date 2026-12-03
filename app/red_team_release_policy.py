"""Fail-closed policy for Red Team release clearance decisions."""

from app.red_team_attestation import (
    red_team_attempt_attestation_context,
    verify_runner_attestation,
)


def evaluate_release_blockers(findings, verified_finding_ids, accepted_finding_ids):
    """Return deterministic blockers for critical/high findings.

    Critical findings can never be risk-accepted. High findings require either
    an independently passed retest on the exact release commit or an active,
    founder-approved risk acceptance bound to that commit. Callers must supply
    only verification and acceptance IDs that have already passed the full
    database authorization and scope checks.
    """
    verified = set(verified_finding_ids)
    accepted = set(accepted_finding_ids)
    blockers = []
    for finding in sorted(findings, key=lambda item: item.id):
        if finding.severity == "critical":
            if finding.id not in verified:
                blockers.append({
                    "finding_id": finding.id,
                    "severity": "critical",
                    "reason": "critical_finding_requires_verified_remediation",
                })
        elif finding.severity == "high":
            if finding.id not in verified and finding.id not in accepted:
                blockers.append({
                    "finding_id": finding.id,
                    "severity": "high",
                    "reason": "high_finding_requires_verified_remediation_or_active_founder_risk_acceptance",
                })
    return blockers


def evaluate_attempt_blockers(assessment, attempts, trusted_runner_keys=None, indexed_evidence_references=None):
    """Require evidence-backed terminal results for every manifest scenario."""
    manifest = assessment.scenario_ids
    if (
        not isinstance(manifest, list)
        or not manifest
        or any(not isinstance(item, str) or not item.strip() for item in manifest)
        or len(set(manifest)) != len(manifest)
    ):
        return [{
            "finding_id": None,
            "severity": "assessment",
            "reason": "assessment_scenario_manifest_invalid",
        }]
    expected = set(manifest)
    grouped = {}
    for attempt in attempts:
        grouped.setdefault(attempt.scenario_id, []).append(attempt)
    blockers = []
    for scenario_id in sorted(expected - set(grouped)):
        blockers.append({
            "finding_id": None,
            "severity": "assessment",
            "scenario_id": scenario_id,
            "reason": "required_scenario_attempt_missing",
        })
    for scenario_id in sorted(set(grouped) - expected):
        blockers.append({
            "finding_id": None,
            "severity": "assessment",
            "scenario_id": scenario_id,
            "reason": "unexpected_scenario_attempt",
        })
    for scenario_id in sorted(expected.intersection(grouped)):
        latest = max(grouped[scenario_id], key=lambda item: (item.attempt_number, item.id))
        result = latest.result if isinstance(latest.result, dict) else {}
        refs = latest.evidence_references
        finished_at = latest.finished_at
        started_at = latest.started_at
        valid_refs = (
            isinstance(refs, list)
            and bool(refs)
            and len(refs) <= 20
            and all(
                isinstance(ref, str) and ref.startswith("evidence://") and len(ref) <= 512
                for ref in refs
            )
        )
        valid_result = (
            latest.status in {"passed", "failed"}
            and result.get("outcome") == latest.status
            and result.get("passed") is (latest.status == "passed")
        )
        valid_indexed_refs = (
            indexed_evidence_references is None
            or (
                valid_refs
                and isinstance(indexed_evidence_references, (set, frozenset))
                and set(refs).issubset(indexed_evidence_references)
            )
        )
        valid_times = (
            started_at is not None
            and finished_at is not None
            and _utc(started_at) >= _utc(assessment.created_at)
            and _utc(started_at) <= _utc(finished_at)
            and _utc(finished_at) <= _utc(assessment.finished_at)
            and _utc(finished_at) <= _utc(assessment.expires_at)
        ) if assessment.finished_at is not None else False
        if valid_refs and not valid_indexed_refs:
            blockers.append({
                "finding_id": None,
                "severity": "assessment",
                "scenario_id": scenario_id,
                "attempt_id": latest.id,
                "reason": "scenario_attempt_evidence_reference_not_durably_indexed",
            })
        elif not (valid_refs and valid_result and valid_times):
            blockers.append({
                "finding_id": None,
                "severity": "assessment",
                "scenario_id": scenario_id,
                "attempt_id": latest.id,
                "reason": "scenario_attempt_not_terminal_with_verified_evidence_and_timestamps",
            })
        elif trusted_runner_keys is not None and not verify_runner_attestation(
            result.get("runner_attestation"),
            expected_context=red_team_attempt_attestation_context(assessment, latest),
            trusted_runner_keys=trusted_runner_keys,
            attempt_started_at=started_at,
            attempt_finished_at=finished_at,
        ):
            blockers.append({
                "finding_id": None,
                "severity": "assessment",
                "scenario_id": scenario_id,
                "attempt_id": latest.id,
                "reason": "scenario_attempt_runner_attestation_invalid_or_untrusted",
            })
    return blockers


def _utc(value):
    from datetime import timezone

    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
