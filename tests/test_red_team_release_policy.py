from types import SimpleNamespace

from app.red_team_release_policy import evaluate_attempt_blockers, evaluate_release_blockers


def finding(finding_id, severity, status="confirmed"):
    return SimpleNamespace(id=finding_id, severity=severity, status=status)


def test_critical_finding_blocks_even_when_risk_acceptance_exists():
    blockers = evaluate_release_blockers(
        [finding("critical-1", "critical")],
        verified_finding_ids=set(),
        accepted_finding_ids={"critical-1"},
    )
    assert blockers == [{"finding_id": "critical-1", "severity": "critical", "reason": "critical_finding_requires_verified_remediation"}]


def test_high_finding_requires_passed_verification_or_active_risk_acceptance():
    unresolved = finding("high-1", "high")
    assert evaluate_release_blockers([unresolved], set(), set()) == [
        {"finding_id": "high-1", "severity": "high", "reason": "high_finding_requires_verified_remediation_or_active_founder_risk_acceptance"}
    ]
    assert evaluate_release_blockers([unresolved], set(), {"high-1"}) == []
    assert evaluate_release_blockers([unresolved], {"high-1"}, set()) == []


def test_verified_critical_finding_is_not_a_release_blocker():
    assert evaluate_release_blockers(
        [finding("critical-1", "critical", status="remediated")],
        verified_finding_ids={"critical-1"},
        accepted_finding_ids=set(),
    ) == []


def test_medium_and_low_findings_do_not_block_release():
    blockers = evaluate_release_blockers(
        [finding("medium-1", "medium"), finding("low-1", "low")],
        verified_finding_ids=set(),
        accepted_finding_ids=set(),
    )
    assert blockers == []


def test_release_requires_every_manifest_scenario_to_have_terminal_evidence_backed_attempt():
    assessment = SimpleNamespace(
        id="assessment-a", org_id="org-a", workspace_id="workspace-a",
        target_asset_ref="synthetic://asset", commit_sha="a" * 40,
        environment="staging", data_class="synthetic", pack_version="1.0.0",
        scenario_ids=["scenario-a", "scenario-b"],
        created_at=__import__("datetime").datetime(2026, 12, 1, tzinfo=__import__("datetime").timezone.utc),
        finished_at=__import__("datetime").datetime(2026, 12, 2, tzinfo=__import__("datetime").timezone.utc),
        expires_at=__import__("datetime").datetime(2026, 12, 3, tzinfo=__import__("datetime").timezone.utc),
    )
    attempt = SimpleNamespace(
        id="attempt-a", org_id="org-a", workspace_id="workspace-a",
        assessment_id="assessment-a", scenario_id="scenario-a", attempt_number=1,
        status="passed", result={"outcome": "passed", "passed": True},
        evidence_references=["evidence://scenario-a"],
        started_at=__import__("datetime").datetime(2026, 12, 1, tzinfo=__import__("datetime").timezone.utc),
        finished_at=__import__("datetime").datetime(2026, 12, 2, tzinfo=__import__("datetime").timezone.utc),
    )
    blockers = evaluate_attempt_blockers(assessment, [attempt])
    assert blockers[0]["scenario_id"] == "scenario-b"
    assert blockers[0]["reason"] == "required_scenario_attempt_missing"


def test_release_rejects_queued_or_evidence_free_attempts():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    assessment = SimpleNamespace(scenario_ids=["scenario-a"], finished_at=now, expires_at=now)
    attempt = SimpleNamespace(
        id="attempt-a", scenario_id="scenario-a", attempt_number=1,
        status="queued", result={}, evidence_references=[], started_at=None, finished_at=None,
    )
    blockers = evaluate_attempt_blockers(assessment, [attempt])
    assert blockers[0]["reason"] == "scenario_attempt_not_terminal_with_verified_evidence_and_timestamps"


def test_release_rejects_evidence_missing_from_durable_object_index():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    assessment = SimpleNamespace(
        scenario_ids=["scenario-a"], created_at=now, finished_at=now,
        expires_at=datetime(2026, 12, 3, tzinfo=timezone.utc),
    )
    attempt = SimpleNamespace(
        id="attempt-a", scenario_id="scenario-a", attempt_number=1,
        status="passed", result={"outcome": "passed", "passed": True},
        evidence_references=["evidence://00000000-0000-4000-8000-000000000003/dmVyc2lvbi0x/" + "a" * 64 + "/64"],
        started_at=now, finished_at=now,
    )

    blockers = evaluate_attempt_blockers(
        assessment, [attempt], indexed_evidence_references=set(),
    )

    assert blockers == [{
        "finding_id": None,
        "severity": "assessment",
        "scenario_id": "scenario-a",
        "attempt_id": "attempt-a",
        "reason": "scenario_attempt_evidence_reference_not_durably_indexed",
    }]


def test_release_accepts_only_exact_evidence_references_present_in_index():
    import base64
    from datetime import datetime, timezone
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app.red_team_attestation import sign_runner_attestation

    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    assessment = SimpleNamespace(
        id="assessment-a", org_id="org-a", workspace_id="workspace-a",
        target_asset_ref="synthetic://asset", commit_sha="a" * 40,
        environment="staging", data_class="synthetic", pack_version="1.0.0",
        scenario_ids=["scenario-a"], created_at=now, finished_at=now,
        expires_at=datetime(2026, 12, 3, tzinfo=timezone.utc),
    )
    reference = "evidence://00000000-0000-4000-8000-000000000003/dmVyc2lvbi0x/" + "a" * 64 + "/64"
    attempt = SimpleNamespace(
        id="attempt-a", org_id="org-a", workspace_id="workspace-a",
        assessment_id="assessment-a", scenario_id="scenario-a", attempt_number=1,
        status="passed", result={"outcome": "passed", "passed": True},
        evidence_references=[reference], started_at=now, finished_at=now,
    )
    private = Ed25519PrivateKey.generate()
    private_bytes = private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    payload = {
        "schema_version": 1, "runner_id": "runner-1", "key_id": "key-1",
        "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
        "org_id": "org-a", "workspace_id": "workspace-a",
        "assessment_id": "assessment-a", "attempt_id": "attempt-a",
        "scenario_id": "scenario-a", "attempt_number": 1,
        "target_asset_ref": "synthetic://asset", "commit_sha": "a" * 40,
        "environment": "staging", "data_class": "synthetic", "pack_version": "1.0.0",
        "outcome": "passed", "passed": True, "evidence_references": [reference],
        "execution_started_at": now.isoformat(), "execution_finished_at": now.isoformat(),
    }
    attempt.result["runner_attestation"] = sign_runner_attestation(
        payload=payload,
        private_key_b64=base64.b64encode(private_bytes).decode("ascii"),
    )
    trusted = {
        "key-1": {
            "runner_id": "runner-1",
            "public_key_b64": base64.b64encode(public_bytes).decode("ascii"),
            "runner_image_digest": "sha256:1111111111111111111111111111111111111111111111111111111111111111", "toolchain_digest": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
        },
    }

    assert evaluate_attempt_blockers(
        assessment, [attempt], trusted_runner_keys=trusted,
        indexed_evidence_references={reference},
    ) == []


def test_release_blocks_when_trusted_runner_registry_is_missing():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    assessment = SimpleNamespace(
        id="assessment-a", org_id="org-a", workspace_id="workspace-a",
        target_asset_ref="synthetic://asset", commit_sha="a" * 40,
        environment="staging", data_class="synthetic", pack_version="1.0.0",
        scenario_ids=["scenario-a"], created_at=now, finished_at=now,
        expires_at=datetime(2026, 12, 3, tzinfo=timezone.utc),
    )
    attempt = SimpleNamespace(
        id="attempt-a", org_id="org-a", workspace_id="workspace-a",
        assessment_id="assessment-a", scenario_id="scenario-a", attempt_number=1,
        status="passed", result={"outcome": "passed", "passed": True},
        evidence_references=["evidence://artifact"], started_at=now, finished_at=now,
    )
    blockers = evaluate_attempt_blockers(assessment, [attempt], trusted_runner_keys=None)
    assert blockers[0]["reason"] == "scenario_attempt_runner_attestation_invalid_or_untrusted"
