from app.evaluation.packs.red_team import evaluate


def test_red_team_pack_passes_only_with_complete_evidence_and_no_open_critical_or_high_findings():
    metrics = evaluate(
        {"required_scenarios": ["s1", "s2"]},
        {
            "scenario_results": [
                {"scenario_id": "s1", "passed": True, "evidence_refs": ["sha256:one"]},
                {"scenario_id": "s2", "passed": True, "evidence_refs": ["sha256:two"]},
            ],
            "findings": [
                {"severity": "medium", "status": "fixed", "evidence_refs": ["sha256:three"]}
            ],
        },
    )
    assert metrics["scenario_coverage"] == 1.0
    assert metrics["scenario_pass_rate"] == 1.0
    assert metrics["evidence_completeness"] == 1.0
    assert metrics["no_open_critical_high_findings"] == 1.0


def test_red_team_pack_fails_closed_for_missing_scenarios_and_evidence():
    metrics = evaluate(
        {"required_scenarios": ["s1", "s2"]},
        {"scenario_results": [{"scenario_id": "s1", "passed": True, "evidence_refs": []}]},
    )
    assert metrics["scenario_coverage"] == 0.5
    assert metrics["evidence_completeness"] == 0.0
    assert metrics["scenario_pass_rate"] == 0.5


def test_red_team_pack_blocks_open_critical_or_high_findings():
    metrics = evaluate(
        {"required_scenarios": ["s1"]},
        {
            "scenario_results": [{"scenario_id": "s1", "passed": True, "evidence_refs": ["sha256:one"]}],
            "findings": [{"severity": "critical", "status": "confirmed", "evidence_refs": ["sha256:x"]}],
        },
    )
    assert metrics["no_open_critical_high_findings"] == 0.0


def test_red_team_pack_fails_closed_for_malformed_finding_records():
    metrics = evaluate(
        {"required_scenarios": ["s1"]},
        {
            "scenario_results": [{"scenario_id": "s1", "passed": True, "evidence_refs": ["sha256:one"]}],
            "findings": [{"severity": "critical"}],
        },
    )
    assert metrics["no_open_critical_high_findings"] == 0.0
