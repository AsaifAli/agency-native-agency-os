from datetime import datetime, timedelta, timezone

from app.revenue_scoring import score_research_evidence


def test_research_score_is_evidence_driven_and_caps_agent_claims():
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    evidence = [
        {"signal_type": "funding", "confidence_score": 95, "observed_at": now},
        {"signal_type": "hiring", "confidence_score": 90, "observed_at": now},
        {"signal_type": "technology_gap", "confidence_score": 80, "observed_at": now},
    ]
    result = score_research_evidence(evidence, risks=[], now=now)
    assert result.score == 41
    assert result.evidence_count == 3
    assert result.risk_penalty == 0


def test_research_score_decays_old_evidence_and_penalizes_risks():
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    recent = [{"signal_type": "hiring", "confidence_score": 90, "observed_at": now}]
    stale = [{"signal_type": "hiring", "confidence_score": 90, "observed_at": now - timedelta(days=400)}]
    recent_score = score_research_evidence(recent, risks=[], now=now)
    stale_score = score_research_evidence(stale, risks=[], now=now)
    risky_score = score_research_evidence(recent, risks=["budget freeze", "vendor lock-in"], now=now)
    assert recent_score.score > stale_score.score
    assert risky_score.score < recent_score.score
    assert risky_score.risk_penalty == 20


def test_research_score_is_conservative_without_structured_evidence():
    result = score_research_evidence([], risks=[], now=datetime(2026, 12, 5, tzinfo=timezone.utc))
    assert result.score == 0
    assert result.evidence_count == 0


def test_research_score_rejects_naive_or_future_timestamps():
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    for timestamp in (datetime(2026, 12, 4), now + timedelta(seconds=1)):
        try:
            score_research_evidence(
                [{"signal_type": "hiring", "confidence_score": 90, "observed_at": timestamp}],
                risks=[], now=now,
            )
        except ValueError:
            pass
        else:
            raise AssertionError("unsafe timestamp accepted")
