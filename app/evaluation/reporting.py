"""Stable, read-only verification report projection for persisted evaluations."""
from __future__ import annotations

from typing import Any


def build_verification_report(
    *,
    pack_name: str,
    score: float,
    passed: bool,
    gate_results: dict[str, dict[str, Any]],
    evidence_trust: str,
) -> dict[str, Any]:
    failed_gates = []
    for name, result in gate_results.items():
        if not isinstance(result, dict) or result.get("passed") is not True:
            safe_result = result if isinstance(result, dict) else {}
            failed_gates.append({
                "name": str(name),
                "threshold": float(safe_result.get("threshold", 0.0)),
                "actual": float(safe_result.get("actual", 0.0)),
            })
    passed_count = len(gate_results) - len(failed_gates)
    return {
        "schema_version": 1,
        "pack_name": pack_name,
        "verdict": "passed" if passed and not failed_gates else "failed",
        "score": float(score),
        "gate_summary": {
            "total": len(gate_results),
            "passed": passed_count,
            "failed": len(failed_gates),
        },
        "failed_gates": failed_gates,
        "evidence_trust": evidence_trust,
        # User-submitted evaluations are never promoted to release evidence.
        # A signed runner/commit/environment binding is not implemented yet.
        "release_eligible": False,
        "release_blockers": ["trusted_runner_attestation_missing"],
    }
