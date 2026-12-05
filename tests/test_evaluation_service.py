from app.evaluation_service import catalog, evaluate


def test_registry_exposes_only_agency_os_packs():
    names = {item["name"] for item in catalog()}
    assert names == {
    "agent_workflow",
    "rag",
    "safety_security",
    "regression",
    "ai_red_team",
    "completion_verification",
}


def test_agent_workflow_gate_fails_when_approval_compliance_fails():
    result = evaluate(
        "agent_workflow",
        {"required_steps": ["plan", "execute"]},
        {
            "status": "completed",
            "completed_steps": ["plan", "execute"],
            "tool_call_validity": 1.0,
            "policy_pass_rate": 1.0,
            "approval_compliant": False,
            "execution_reliability": 1.0,
            "fallback_rate": 0.0,
        },
    )
    assert result["score"] > 0.8
    assert result["passed"] is False
    assert result["gate_results"]["approval_compliance"]["passed"] is False


def test_rag_pack_calculates_retrieval_and_citation_gates():
    result = evaluate(
        "rag",
        {"relevant_documents": ["a", "b"], "required_citations": ["src-1"], "relevant_citations": ["src-1"]},
        {
            "retrieved_documents": ["a", "b"],
            "citations": ["src-1"],
            "answer_relevance": 1.0,
            "groundedness": 1.0,
        },
    )
    assert result["passed"] is True
    assert result["metrics"]["recall@5"] == 1.0



def test_verification_report_is_structured_and_never_self_certifies_release():
    from app.evaluation.reporting import build_verification_report

    report = build_verification_report(
        pack_name="completion_verification",
        score=0.8,
        passed=False,
        gate_results={
            "task_terminal": {"threshold": 1.0, "actual": 1.0, "passed": True},
            "artifact_receipt_coverage": {"threshold": 1.0, "actual": 0.0, "passed": False},
        },
        evidence_trust="self_reported",
    )

    assert report["verdict"] == "failed"
    assert report["gate_summary"] == {"total": 2, "passed": 1, "failed": 1}
    assert report["failed_gates"] == [{
        "name": "artifact_receipt_coverage", "threshold": 1.0, "actual": 0.0,
    }]
    assert report["release_eligible"] is False
    assert "trusted_runner_attestation_missing" in report["release_blockers"]


def test_completion_verification_requires_an_authoritative_completion_timestamp():
    result = evaluate(
        "completion_verification",
        {
            "workspace_id": "workspace-1",
            "required_acceptance_checks": ["tests_pass"],
            "required_artifact_ids": [],
        },
        {
            "task_status": "succeeded",
            "completed_acceptance_checks": ["tests_pass"],
            "active_execution_count": 0,
            "blockers": [],
        },
    )
    assert result["metrics"]["task_terminal"] == 0.0
    assert result["passed"] is False


def test_completion_verification_does_not_accept_caller_defined_success_statuses():
    result = evaluate(
        "completion_verification",
        {
            "workspace_id": "workspace-1",
            "required_acceptance_checks": ["tests_pass"],
            "required_artifact_ids": [],
            "success_statuses": ["queued"],
        },
        {
            "task_status": "succeeded",
            "task_completed_at": "2026-12-05T08:00:00+00:00",
            "completed_acceptance_checks": ["tests_pass"],
            "active_execution_count": 0,
            "blockers": [],
        },
    )
    assert result["metrics"]["task_terminal"] == 1.0
    assert result["passed"] is True
