"""Signed Evaluation Harness runner evidence verification."""
from __future__ import annotations
import hashlib
import json
from datetime import datetime
from typing import Mapping
from app.red_team_attestation import sign_runner_attestation, verify_runner_attestation


def evaluation_evidence_reference(*, pack_name: str, expected: dict, actual: dict, result: dict) -> str:
    canonical = json.dumps({"pack_name": pack_name, "expected": expected, "actual": actual, "result": result}, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    return "evidence://evaluation/" + hashlib.sha256(canonical).hexdigest()


def evaluation_runner_context(*, org_id: str, workspace_id: str, run_id: str, pack_name: str,
    commit_sha: str, environment: str, data_class: str, suite_revision: str,
    dataset_revision: str, result: dict, evidence_references: list[str]) -> dict:
    return {
        "org_id": org_id, "workspace_id": workspace_id,
        "assessment_id": "evaluation:" + workspace_id, "attempt_id": run_id,
        "scenario_id": pack_name, "attempt_number": 1,
        "target_asset_ref": "workspace:" + workspace_id + "/pack:" + pack_name,
        "commit_sha": commit_sha, "environment": environment, "data_class": data_class,
        "pack_version": suite_revision + ":" + dataset_revision,
        "outcome": "passed" if result["passed"] else "failed",
        "passed": result["passed"], "evidence_references": evidence_references,
    }



def build_evaluation_runner_manifest(
    *,
    org_id: str,
    workspace_id: str,
    run_id: str,
    pack_name: str,
    commit_sha: str,
    environment: str,
    data_class: str,
    suite_revision: str,
    dataset_revision: str,
    expected: dict,
    actual: dict,
    result: dict,
    started_at: datetime,
    finished_at: datetime,
    evidence_references: list[str],
    runner_id: str,
    key_id: str,
    runner_image_digest: str,
    toolchain_digest: str,
    private_key_b64: str,
) -> dict:
    """Runner-side manifest builder. Call only inside the isolated trusted runner."""
    evidence_digest = evaluation_evidence_reference(
        pack_name=pack_name, expected=expected, actual=actual, result=result,
    )
    if evidence_digest not in evidence_references:
        raise ValueError("evidence_references must include the deterministic evaluation evidence digest")
    if started_at.tzinfo is None or finished_at.tzinfo is None or started_at > finished_at:
        raise ValueError("runner execution timestamps must be timezone-aware and ordered")
    context = evaluation_runner_context(
        org_id=org_id, workspace_id=workspace_id, run_id=run_id,
        pack_name=pack_name, commit_sha=commit_sha, environment=environment,
        data_class=data_class, suite_revision=suite_revision,
        dataset_revision=dataset_revision, result=result,
        evidence_references=evidence_references,
    )
    payload = {
        "schema_version": 1,
        "runner_image_digest": runner_image_digest,
        "toolchain_digest": toolchain_digest,
        "runner_id": runner_id,
        "key_id": key_id,
        **context,
        "execution_started_at": started_at.isoformat(),
        "execution_finished_at": finished_at.isoformat(),
    }
    attestation = sign_runner_attestation(payload=payload, private_key_b64=private_key_b64)
    return {
        "run_id": run_id,
        "commit_sha": commit_sha,
        "environment": environment,
        "data_class": data_class,
        "suite_revision": suite_revision,
        "dataset_revision": dataset_revision,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "evidence_references": evidence_references,
        "attestation": attestation,
    }


def verify_evaluation_runner_manifest(manifest: Mapping[str, object], *, org_id: str,
    workspace_id: str, pack_name: str, expected: dict, actual: dict, result: dict,
    trusted_runner_keys: Mapping[str, Mapping[str, str]]) -> bool:
    try:
        run_id = str(manifest["run_id"])
        commit_sha, environment, data_class = manifest["commit_sha"], manifest["environment"], manifest["data_class"]
        suite_revision, dataset_revision = manifest["suite_revision"], manifest["dataset_revision"]
        started_at, finished_at = manifest["started_at"], manifest["finished_at"]
        evidence_references, attestation = manifest["evidence_references"], manifest["attestation"]
        if (not isinstance(commit_sha, str) or len(commit_sha) not in (40, 64)
            or any(ch not in "0123456789abcdef" for ch in commit_sha)
            or environment not in {"local", "development", "staging"}
            or data_class not in {"synthetic", "public"}
            or not isinstance(suite_revision, str) or not suite_revision
            or not isinstance(dataset_revision, str) or not dataset_revision
            or len(suite_revision + ":" + dataset_revision) > 40
            or not isinstance(started_at, datetime) or not isinstance(finished_at, datetime)
            or started_at.tzinfo is None or finished_at.tzinfo is None
            or started_at > finished_at or not isinstance(evidence_references, list)):
            return False
        digest = evaluation_evidence_reference(pack_name=pack_name, expected=expected, actual=actual, result=result)
        if digest not in evidence_references:
            return False
        context = evaluation_runner_context(
            org_id=org_id, workspace_id=workspace_id, run_id=run_id, pack_name=pack_name,
            commit_sha=commit_sha, environment=environment, data_class=data_class,
            suite_revision=suite_revision, dataset_revision=dataset_revision,
            result=result, evidence_references=evidence_references,
        )
        return verify_runner_attestation(attestation, expected_context=context,
            trusted_runner_keys=trusted_runner_keys, attempt_started_at=started_at,
            attempt_finished_at=finished_at)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
