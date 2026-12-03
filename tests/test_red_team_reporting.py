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
