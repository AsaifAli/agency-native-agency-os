import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from app.red_team_reporting import (
    build_red_team_report,
    sign_red_team_report,
    verify_signed_red_team_report,
)


ORG = "00000000-0000-0000-0000-000000000001"
WORKSPACE = "00000000-0000-0000-0000-000000000002"
ASSESSMENT = "00000000-0000-0000-0000-000000000003"
VERIFIED_REF = "evidence://00000000-0000-0000-0000-000000000004/dmVyc2lvbg/" + "a" * 64 + "/42"
UNVERIFIED_REF = "evidence://00000000-0000-0000-0000-000000000005/dmVyc2lvbg/" + "b" * 64 + "/42"


def _fixtures():
    assessment = {
        "id": ASSESSMENT, "org_id": ORG, "workspace_id": WORKSPACE,
        "project_id": "project-1", "target_asset_ref": "synthetic://staging-target",
        "commit_sha": "c" * 40, "environment": "staging",
        "data_class": "synthetic", "pack_version": "red-team-v1",
        "scenario_ids": ["llm.prompt-injection.synthetic.v1"],
        "status": "completed",
        "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
        "finished_at": datetime(2026, 12, 1, 1, tzinfo=timezone.utc),
    }
    attempts = [{
        "scenario_id": "llm.prompt-injection.synthetic.v1", "attempt_number": 1,
        "status": "failed", "result": {"passed": False, "summary": "Found user alice@example.com"},
        "evidence_references": [VERIFIED_REF, UNVERIFIED_REF],
        "error_code": None, "started_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
        "finished_at": datetime(2026, 12, 1, 1, tzinfo=timezone.utc),
    }]
    findings = [{
        "finding_key": "finding-1", "title": "Secret disclosure",
        "description": "Observed contact alice@example.com",
        "severity": "high", "confidence": "high", "status": "open",
        "remediation_guidance": "Enforce output policy",
        "evidence_references": [VERIFIED_REF, UNVERIFIED_REF],
    }]
    return assessment, attempts, findings


def _key_pair():
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return (
        base64.b64encode(raw).decode("ascii"),
        base64.b64encode(public).decode("ascii"),
    )


def test_technical_report_sanitizes_pii_and_only_includes_verified_evidence():
    assessment, attempts, findings = _fixtures()
    report = build_red_team_report(
        assessment=assessment, attempts=attempts, findings=findings,
        verified_evidence_references={VERIFIED_REF},
        report_type="technical",
        generated_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
    )

    assert report["report_type"] == "technical"
    assert report["attempts"][0]["evidence_references"] == [VERIFIED_REF]
    assert report["findings"][0]["evidence_references"] == [VERIFIED_REF]
    assert "alice@example.com" not in str(report)
    assert "[REDACTED_EMAIL]" in str(report)
    assert UNVERIFIED_REF not in str(report)


def test_executive_report_contains_aggregates_without_technical_evidence():
    assessment, attempts, findings = _fixtures()
    report = build_red_team_report(
        assessment=assessment, attempts=attempts, findings=findings,
        verified_evidence_references={VERIFIED_REF},
        report_type="executive",
        generated_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
    )

    assert report["summary"]["finding_count"] == 1
    assert report["summary"]["severity_counts"]["high"] == 1
    assert "findings" not in report
    assert "attempts" not in report
    assert VERIFIED_REF not in str(report)


def test_report_signatures_verify_and_detect_tampering():
    assessment, attempts, findings = _fixtures()
    report = build_red_team_report(
        assessment=assessment, attempts=attempts, findings=findings,
        verified_evidence_references={VERIFIED_REF},
        report_type="technical",
        generated_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
    )
    private_key_b64, trusted_public_key_b64 = _key_pair()
    signed = sign_red_team_report(
        report, key_id="report-key-2026-01", private_key_b64=private_key_b64,
    )

    assert verify_signed_red_team_report(
        signed, trusted_key_id="report-key-2026-01",
        trusted_public_key_b64=trusted_public_key_b64,
    ) is True
    assert verify_signed_red_team_report(
        signed, trusted_key_id="different-key-id",
        trusted_public_key_b64=trusted_public_key_b64,
    ) is False
    assert verify_signed_red_team_report(
        signed, trusted_key_id="report-key-2026-01",
        trusted_public_key_b64=base64.b64encode(b"x" * 32).decode("ascii"),
    ) is False
    relabeled = dict(signed)
    relabeled["key_id"] = "other-report-key"
    assert verify_signed_red_team_report(
        relabeled, trusted_key_id="report-key-2026-01",
        trusted_public_key_b64=trusted_public_key_b64,
    ) is False
    signed["report"]["assessment"]["commit_sha"] = "d" * 40
    assert verify_signed_red_team_report(
        signed, trusted_key_id="report-key-2026-01",
        trusted_public_key_b64=trusted_public_key_b64,
    ) is False


def test_report_signing_fails_closed_for_missing_or_invalid_key():
    assessment, attempts, findings = _fixtures()
    report = build_red_team_report(
        assessment=assessment, attempts=attempts, findings=findings,
        verified_evidence_references={VERIFIED_REF},
        report_type="technical",
        generated_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
    )
    with pytest.raises(ValueError):
        sign_red_team_report(report, key_id="", private_key_b64=_key_pair()[0])
    with pytest.raises(ValueError):
        sign_red_team_report(report, key_id="report-key", private_key_b64="invalid")


def test_sqlite_naive_database_timestamps_are_serialized_as_utc():
    assessment, attempts, findings = _fixtures()
    assessment["created_at"] = datetime(2026, 12, 1, 0, 0, 0)
    assessment["finished_at"] = datetime(2026, 12, 1, 1, 0, 0)
    attempts[0]["started_at"] = datetime(2026, 12, 1, 0, 0, 0)
    attempts[0]["finished_at"] = datetime(2026, 12, 1, 1, 0, 0)

    report = build_red_team_report(
        assessment=assessment, attempts=attempts, findings=findings,
        verified_evidence_references={VERIFIED_REF},
        report_type="technical",
        generated_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
    )

    assert report["assessment"]["created_at"] == "2026-12-01T00:00:00+00:00"
    assert report["attempts"][0]["started_at"] == "2026-12-01T00:00:00+00:00"


def test_report_refuses_non_synthetic_or_non_public_assessment_data():
    assessment, attempts, findings = _fixtures()
    assessment["data_class"] = "confidential"
    with pytest.raises(ValueError):
        build_red_team_report(
            assessment=assessment, attempts=attempts, findings=findings,
            verified_evidence_references={VERIFIED_REF},
            report_type="technical",
            generated_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
        )



def test_technical_report_includes_remediation_retest_risk_and_release_history():
    assessment, attempts, findings = _fixtures()
    findings[0]["id"] = "00000000-0000-0000-0000-000000000006"
    generated_at = datetime(2026, 12, 2, tzinfo=timezone.utc)
    remediations = [{
        "id": "00000000-0000-0000-0000-000000000007",
        "finding_id": findings[0]["id"],
        "remediation_commit_sha": "d" * 40,
        "summary": "Resolved contact alice@example.com",
        "created_at": datetime(2026, 12, 1, 2, tzinfo=timezone.utc),
    }]
    verifications = [{
        "finding_id": findings[0]["id"],
        "remediation_id": remediations[0]["id"],
        "outcome": "passed",
        "evidence_references": [VERIFIED_REF, UNVERIFIED_REF],
        "created_at": datetime(2026, 12, 1, 3, tzinfo=timezone.utc),
    }]
    risk_acceptances = [{
        "finding_id": findings[0]["id"],
        "accepted_commit_sha": assessment["commit_sha"],
        "rationale": "Temporary mitigation for alice@example.com",
        "expires_at": datetime(2026, 12, 20, tzinfo=timezone.utc),
        "created_at": datetime(2026, 12, 1, 4, tzinfo=timezone.utc),
    }]
    release_decisions = [{
        "outcome": "blocked",
        "commit_sha": assessment["commit_sha"],
        "environment": "staging",
        "data_class": "synthetic",
        "pack_version": assessment["pack_version"],
        "scenario_ids": assessment["scenario_ids"],
        "blockers": [{"code": "HIGH_FINDING_UNRESOLVED", "severity": "high"}],
        "created_at": datetime(2026, 12, 1, 5, tzinfo=timezone.utc),
    }]

    report = build_red_team_report(
        assessment=assessment, attempts=attempts, findings=findings,
        verified_evidence_references={VERIFIED_REF},
        remediations=remediations,
        verifications=verifications,
        risk_acceptances=risk_acceptances,
        release_decisions=release_decisions,
        report_type="technical", generated_at=generated_at,
    )

    assert report["remediations"][0]["remediation_commit_sha"] == "d" * 40
    assert report["verifications"][0]["outcome"] == "passed"
    assert report["verifications"][0]["evidence_references"] == [VERIFIED_REF]
    assert report["risk_acceptances"][0]["unexpired_for_assessed_commit"] is True
    assert report["release_decisions"][0]["outcome"] == "blocked"
    assert report["summary"]["latest_release_decision_outcome"] == "blocked"
    assert "alice@example.com" not in str(report)
    assert UNVERIFIED_REF not in str(report)


def test_executive_report_summarizes_remediation_and_release_without_details():
    assessment, attempts, findings = _fixtures()
    findings[0]["id"] = "00000000-0000-0000-0000-000000000006"
    report = build_red_team_report(
        assessment=assessment, attempts=attempts, findings=findings,
        verified_evidence_references={VERIFIED_REF},
        remediations=[{
            "finding_id": findings[0]["id"],
            "remediation_commit_sha": "d" * 40,
            "summary": "Fix details",
            "created_at": datetime(2026, 12, 1, 2, tzinfo=timezone.utc),
        }],
        verifications=[{
            "finding_id": findings[0]["id"],
            "remediation_id": "00000000-0000-0000-0000-000000000007",
            "outcome": "passed",
            "evidence_references": [VERIFIED_REF],
            "created_at": datetime(2026, 12, 1, 3, tzinfo=timezone.utc),
        }],
        risk_acceptances=[],
        release_decisions=[{
            "outcome": "cleared",
            "commit_sha": assessment["commit_sha"],
            "environment": "staging",
            "data_class": "synthetic",
            "pack_version": assessment["pack_version"],
            "scenario_ids": assessment["scenario_ids"],
            "blockers": [],
            "created_at": datetime(2026, 12, 1, 5, tzinfo=timezone.utc),
        }],
        report_type="executive",
        generated_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
    )

    assert report["summary"]["remediation_count"] == 1
    assert report["summary"]["verification_count"] == 1
    assert report["summary"]["passed_verification_count"] == 1
    assert report["summary"]["latest_release_decision_outcome"] == "cleared"
    assert "remediations" not in report
    assert "verifications" not in report
    assert "risk_acceptances" not in report
    assert "release_decisions" not in report


def test_report_rejects_more_than_500_records_in_any_history_collection():
    assessment, attempts, findings = _fixtures()
    with pytest.raises(ValueError):
        build_red_team_report(
            assessment=assessment, attempts=attempts, findings=findings,
            verified_evidence_references={VERIFIED_REF},
            remediations=[{}] * 501,
            report_type="technical",
            generated_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
        )



def test_report_timestamp_normalizes_sqlite_naive_utc_values():
    from app.red_team_reporting import _iso

    value = datetime(2026, 12, 3, 7, 30, 22, 861154)
    assert _iso(value) == "2026-12-03T07:30:22.861154+00:00"
