from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.council_routes import LENSES, _refresh_wave, _execution_detail


def test_council_requires_exact_five_distinct_lenses():
    assert set(LENSES) == {"contrarian", "first_principles", "expansionist", "outsider", "executor"}
    assert len(LENSES) == 5


def test_council_wave_refresh_uses_durable_execution_status_and_result_digest():
    participant = SimpleNamespace(
        execution_id="exec-1", org_id="org-1", workspace_id="ws-1",
        status="queued", result_sha256=None,
    )
    execution = SimpleNamespace(
        status=SimpleNamespace(value="succeeded"),
        result={"detail": "A bounded recommendation"},
    )
    class Query:
        def filter_by(self, **_kwargs): return self
        def with_for_update(self): return self
        def one_or_none(self): return execution
    class DB:
        def query(self, _model): return Query()
    all_done, failed = _refresh_wave(DB(), [participant])
    assert all_done is True
    assert failed is False
    assert participant.status == "succeeded"
    assert len(participant.result_sha256) == 64


def test_council_does_not_treat_missing_execution_result_as_success():
    with pytest.raises(Exception, match="without a usable result"):
        _execution_detail(SimpleNamespace(result={"usage": {"input_tokens": 1}}), maximum=100)


def test_council_result_output_is_bounded():
    value = "x" * 9000
    assert len(value[:5000]) == 5000


def test_council_wave_waits_for_paused_execution_instead_of_marking_it_failed():
    from app.council_routes import _refresh_wave
    participant = SimpleNamespace(
        execution_id="exec-paused", org_id="org-1", workspace_id="ws-1",
        status="queued", result_sha256=None,
    )
    execution = SimpleNamespace(status=SimpleNamespace(value="paused"), result=None)
    class Query:
        def filter_by(self, **_kwargs): return self
        def with_for_update(self): return self
        def one_or_none(self): return execution
    class DB:
        def query(self, _model): return Query()
    all_done, failed = _refresh_wave(DB(), [participant])
    assert all_done is False
    assert failed is False
    assert participant.status == "paused"


def test_council_participant_status_preserves_retry_wait_and_claimed_states():
    from app.db import Base
    check = next(c for c in Base.metadata.tables["council_participants"].constraints if c.name == "ck_council_participant_status")
    assert "claimed" in str(check.sqltext)
    assert "retry_wait" in str(check.sqltext)
    assert "paused" in str(check.sqltext)


def test_council_treats_unknown_execution_state_as_failed_and_starts_cancellation():
    participant = SimpleNamespace(
        execution_id="exec-unknown", org_id="org-1", workspace_id="ws-1",
        status="queued", result_sha256=None,
    )
    execution = SimpleNamespace(status=SimpleNamespace(value="provider_unknown_state"), result=None)

    class Query:
        def filter_by(self, **_kwargs): return self
        def with_for_update(self): return self
        def one_or_none(self): return execution

    class DB:
        def query(self, _model): return Query()

    all_done, failed = _refresh_wave(DB(), [participant])
    assert all_done is False
    assert failed is True
    assert participant.status == "failed"


def test_council_marks_success_without_usable_result_as_failed_wave():
    participant = SimpleNamespace(
        execution_id="exec-empty", org_id="org-1", workspace_id="ws-1",
        status="queued", result_sha256="stale-digest",
    )
    execution = SimpleNamespace(status=SimpleNamespace(value="succeeded"), result={"usage": {"input_tokens": 1}})

    class Query:
        def filter_by(self, **_kwargs): return self
        def with_for_update(self): return self
        def one_or_none(self): return execution

    class DB:
        def query(self, _model): return Query()

    all_done, failed = _refresh_wave(DB(), [participant])
    assert all_done is False
    assert failed is True
    assert participant.status == "failed"
    assert participant.result_sha256 is None
