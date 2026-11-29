from app.outbox_service import format_outbox_metrics


def test_format_outbox_metrics_exports_only_bounded_aggregate_gauges():
    summary = {
        "counts": {
            "pending": 3,
            "processing": 2,
            "published": 11,
            "dead_letter": 1,
        },
        "total": 17,
        "oldest_pending_age_seconds": 901,
        "expired_leases": 2,
        "exhausted_pending": 1,
    }

    rendered = format_outbox_metrics(summary)

    assert '# HELP agency_os_outbox_events Outbox events by lifecycle state.' in rendered
    assert '# TYPE agency_os_outbox_events gauge' in rendered
    assert 'agency_os_outbox_events{status="pending"} 3' in rendered
    assert 'agency_os_outbox_events{status="processing"} 2' in rendered
    assert 'agency_os_outbox_events{status="published"} 11' in rendered
    assert 'agency_os_outbox_events{status="dead_letter"} 1' in rendered
    assert 'agency_os_outbox_oldest_pending_age_seconds 901' in rendered
    assert 'agency_os_outbox_expired_leases 2' in rendered
    assert 'agency_os_outbox_exhausted_pending 1' in rendered
    assert "org_id" not in rendered
    assert "workspace_id" not in rendered


def test_format_outbox_metrics_uses_zero_for_missing_pending_age():
    summary = {
        "counts": {
            "pending": 0,
            "processing": 0,
            "published": 0,
            "dead_letter": 0,
        },
        "total": 0,
        "oldest_pending_age_seconds": None,
        "expired_leases": 0,
        "exhausted_pending": 0,
    }

    rendered = format_outbox_metrics(summary)

    assert "agency_os_outbox_oldest_pending_age_seconds 0" in rendered


def test_format_outbox_metrics_rejects_untrusted_or_invalid_values():
    summary = {
        "counts": {
            "pending": '0\\nforged_metric 99',
            "processing": 0,
            "published": 0,
            "dead_letter": 0,
        },
        "total": 0,
        "oldest_pending_age_seconds": None,
        "expired_leases": 0,
        "exhausted_pending": 0,
    }

    import pytest

    with pytest.raises(ValueError):
        format_outbox_metrics(summary)
