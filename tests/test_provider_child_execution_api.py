from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app.main as api
from app.models import Execution, ProviderChildExecution


class _Query:
    def __init__(self, rows):
        self.rows = rows
        self.filters = None

    def filter_by(self, **kwargs):
        self.filters = kwargs
        return self

    def order_by(self, *_args):
        return self

    def limit(self, _limit):
        return self

    def first(self):
        return self.rows[0] if self.rows else None

    def all(self):
        return self.rows


class _DB:
    def __init__(self, execution, children):
        self.execution = execution
        self.children = children
        self.queries = []

    def query(self, model):
        rows = [self.execution] if model is Execution and self.execution else (
            self.children if model is ProviderChildExecution else []
        )
        query = _Query(rows)
        self.queries.append((model, query))
        return query


def _child():
    return SimpleNamespace(
        id="child-row-1",
        parent_execution_id="execution-1",
        provider_session_id="session-1",
        provider_thread_id="thread-1",
        provider_agent_name="Research Specialist",
        os_agent_id="agent-1",
        os_agent_version_id="version-1",
        status="running",
        first_provider_event_id="event-1",
        last_provider_event_id="event-2",
        last_provider_event_type="session.thread_status_running",
        started_at=None,
        finished_at=None,
        created_at=None,
        updated_at=None,
    )


def test_provider_child_execution_endpoint_returns_minimized_workspace_scoped_projection(monkeypatch):
    monkeypatch.setattr(api, "require_membership", lambda *_args: "reviewer")
    monkeypatch.setattr(api, "require_role", lambda *_args: None)
    monkeypatch.setattr(api, "workspace_in_org", lambda *_args: None)
    db = _DB(SimpleNamespace(id="execution-1"), [_child()])

    result = api.list_provider_child_executions(
        org_id="org-1",
        execution_id="execution-1",
        workspace_id="workspace-1",
        limit=20,
        db=db,
        p=SimpleNamespace(user=SimpleNamespace(id="user-1")),
    )

    assert result == [{
        "id": "child-row-1",
        "parent_execution_id": "execution-1",
        "provider_session_id": "session-1",
        "provider_thread_id": "thread-1",
        "provider_agent_name": "Research Specialist",
        "os_agent_id": "agent-1",
        "os_agent_version_id": "version-1",
        "status": "running",
        "first_provider_event_id": "event-1",
        "last_provider_event_id": "event-2",
        "last_provider_event_type": "session.thread_status_running",
        "started_at": None,
        "finished_at": None,
        "created_at": None,
        "updated_at": None,
    }]
    assert db.queries[0][1].filters == {
        "id": "execution-1", "org_id": "org-1", "workspace_id": "workspace-1",
    }
    assert db.queries[1][1].filters == {
        "org_id": "org-1", "workspace_id": "workspace-1",
        "parent_execution_id": "execution-1",
    }


def test_provider_child_execution_endpoint_hides_unknown_parent_execution(monkeypatch):
    monkeypatch.setattr(api, "require_membership", lambda *_args: "reviewer")
    monkeypatch.setattr(api, "require_role", lambda *_args: None)
    monkeypatch.setattr(api, "workspace_in_org", lambda *_args: None)
    db = _DB(None, [_child()])

    with pytest.raises(HTTPException) as error:
        api.list_provider_child_executions(
            org_id="org-1",
            execution_id="execution-1",
            workspace_id="workspace-1",
            db=db,
            p=SimpleNamespace(user=SimpleNamespace(id="user-1")),
        )

    assert error.value.status_code == 404
    assert len(db.queries) == 1


@pytest.mark.parametrize("limit", [0, -1, 501, True])
def test_provider_child_execution_endpoint_bounds_result_limit(monkeypatch, limit):
    monkeypatch.setattr(api, "require_membership", lambda *_args: "reviewer")
    monkeypatch.setattr(api, "require_role", lambda *_args: None)
    monkeypatch.setattr(api, "workspace_in_org", lambda *_args: None)
    db = _DB(SimpleNamespace(id="execution-1"), [])

    with pytest.raises(HTTPException) as error:
        api.list_provider_child_executions(
            org_id="org-1",
            execution_id="execution-1",
            workspace_id="workspace-1",
            limit=limit,
            db=db,
            p=SimpleNamespace(user=SimpleNamespace(id="user-1")),
        )

    assert error.value.status_code == 422
