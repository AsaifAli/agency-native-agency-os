"""Deterministic, explainable scoring for source-backed public lead research.

This is a prioritization heuristic, not a prediction of purchase intent. It
never fetches URLs, infers contact details or treats unsupported text as fact.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Mapping


_SIGNAL_WEIGHT = {
    "funding": 18,
    "hiring": 12,
    "expansion": 14,
    "product_launch": 10,
    "technology_gap": 16,
    "marketing_activity": 6,
    "website_friction": 8,
    "other": 2,
}


@dataclass(frozen=True)
class ResearchScore:
    score: int
    evidence_count: int
    weighted_signal_points: int
    risk_penalty: int
    explanation: tuple[str, ...]


def score_research_evidence(
    evidence: Iterable[Mapping],
    *,
    risks: Iterable[str],
    now: datetime | None = None,
) -> ResearchScore:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("Scoring clock must be timezone-aware")
    current = current.astimezone(timezone.utc)
    points = 0.0
    count = 0
    explanation: list[str] = []
    for item in evidence:
        signal_type = item.get("signal_type")
        confidence = item.get("confidence_score")
        observed_at = item.get("observed_at")
        if signal_type not in _SIGNAL_WEIGHT:
            raise ValueError("Unsupported research signal type")
        if not isinstance(confidence, int) or isinstance(confidence, bool) or not 0 <= confidence <= 100:
            raise ValueError("Signal confidence must be an integer from 0 to 100")
        if isinstance(observed_at, str):
            observed_at = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        if not isinstance(observed_at, datetime) or observed_at.tzinfo is None:
            raise ValueError("Signal observation timestamp must be timezone-aware")
        age_days = (current - observed_at.astimezone(timezone.utc)).total_seconds() / 86400
        if age_days < 0:
            raise ValueError("Future research evidence is not eligible for scoring")
        freshness = max(0.0, 1.0 - age_days / 365.0)
        contribution = _SIGNAL_WEIGHT[signal_type] * (confidence / 100.0) * freshness
        points += contribution
        count += 1
        explanation.append(
            f"{signal_type}: +{contribution:.1f} (confidence {confidence}, freshness {freshness:.2f})"
        )
    risk_items = list(risks)
    if any(not isinstance(value, str) or not value.strip() for value in risk_items):
        raise ValueError("Risk entries must be non-empty text")
    penalty = min(40, len(risk_items) * 10)
    score = max(0, min(100, round(points - penalty)))
    explanation.append(f"risk penalty: -{penalty}")
    return ResearchScore(
        score=score,
        evidence_count=count,
        weighted_signal_points=round(points),
        risk_penalty=penalty,
        explanation=tuple(explanation),
    )
