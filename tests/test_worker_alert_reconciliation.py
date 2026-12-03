from contextlib import contextmanager
from unittest.mock import Mock

from app.worker import runner


def test_worker_alert_reconciliation_uses_exact_workspace_and_commits_atomically(monkeypatch):
    db = Mock()
    summary = {"health": "warning", "alerts": ["pending_age_exceeded"]}
    expected = {"created": 1, "updated": 0, "resolved": 0}
    observed = {}

    @contextmanager
    def session_factory():
        yield db

    def summarize(session, *, org_id, workspace_id):
        observed["summary_scope"] = (org_id, workspace_id)
        return summary

    def sync(session, *, org_id, workspace_id, summary):
        observed["sync_scope"] = (org_id, workspace_id)
        observed["summary"] = summary
        return expected

    monkeypatch.setattr(runner, "summarize_outbox", summarize)
    monkeypatch.setattr(runner, "sync_outbox_alerts", sync)

    result = runner._run_outbox_alert_reconciliation(
        session_factory,
        org_id="org-1",
        workspace_id="workspace-1",
    )

    assert result == expected
    assert observed == {
        "summary_scope": ("org-1", "workspace-1"),
        "sync_scope": ("org-1", "workspace-1"),
        "summary": summary,
    }
    db.commit.assert_called_once_with()
