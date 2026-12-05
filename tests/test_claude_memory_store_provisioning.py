import json

import httpx
import pytest

from scripts.provision_claude_memory_store import MemoryStoreProvisioningError, provision_memory_store


def test_provision_memory_store_creates_and_verifies_workspace_binding(tmp_path):
    journal = tmp_path / "private" / "memory.json"
    seen = []
    def handler(request):
        seen.append(request)
        if request.method == "POST":
            payload = json.loads(request.content)
            assert payload["metadata"]["agency_os_org_id"] == "org-a"
            assert payload["metadata"]["agency_os_workspace_id"] == "ws-a"
            return httpx.Response(200, json={"id": "memstore_abc"})
        return httpx.Response(200, json={
            "id": "memstore_abc", "archived_at": None,
            "metadata": {"agency_os_managed": "true", "agency_os_org_id": "org-a",
                         "agency_os_workspace_id": "ws-a"},
        })
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        result = provision_memory_store(client, journal, "research", org_id="org-a",
            workspace_id="ws-a", name="Research memory", description="Approved public research references.")
    assert result == {"key": "research", "memory_store_id": "memstore_abc", "status": "created"}
    stored = json.loads(journal.read_text())
    assert stored["stores"]["research"]["status"] == "ready"
    assert journal.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "private" / "memory.json.lock").stat().st_mode & 0o777 == 0o600


def test_provision_memory_store_is_idempotent_and_rechecks_provider_scope(tmp_path):
    journal = tmp_path / "memory.json"
    calls = []
    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(200, json={"id": "memstore_abc"})
        return httpx.Response(200, json={
            "id": "memstore_abc", "archived_at": None,
            "metadata": {"agency_os_managed": "true", "agency_os_org_id": "org-a",
                         "agency_os_workspace_id": "ws-a"},
        })
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        first = provision_memory_store(client, journal, "research", org_id="org-a", workspace_id="ws-a",
            name="Research memory", description="Approved public research references.")
        second = provision_memory_store(client, journal, "research", org_id="org-a", workspace_id="ws-a",
            name="Research memory", description="Approved public research references.")
    assert first["status"] == "created"
    assert second["status"] == "unchanged"
    assert calls == ["POST", "GET", "GET"]


def test_provision_memory_store_refuses_journal_key_rebinding(tmp_path):
    journal = tmp_path / "memory.json"
    journal.write_text(json.dumps({"schema_version": 1, "stores": {"research": {
        "status": "ready", "org_id": "org-a", "workspace_id": "ws-a",
        "memory_store_id": "memstore_abc",
    }}}))
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(
        lambda _: (_ for _ in ()).throw(AssertionError("must not contact provider"))
    )) as client:
        with pytest.raises(MemoryStoreProvisioningError, match="different OS workspace"):
            provision_memory_store(client, journal, "research", org_id="org-a", workspace_id="ws-b",
                name="Research memory", description="Approved public research references.")


def test_provision_memory_store_does_not_retry_ambiguous_create(tmp_path):
    journal = tmp_path / "memory.json"
    def handler(_request):
        raise httpx.ReadTimeout("provider may have accepted create")
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(MemoryStoreProvisioningError, match="ambiguous"):
            provision_memory_store(client, journal, "research", org_id="org-a", workspace_id="ws-a",
                name="Research memory", description="Approved public research references.")
        with pytest.raises(MemoryStoreProvisioningError, match="reconcile"):
            provision_memory_store(client, journal, "research", org_id="org-a", workspace_id="ws-a",
                name="Research memory", description="Approved public research references.")
    stored = json.loads(journal.read_text())
    assert stored["stores"]["research"]["status"] == "manual_review"


def test_provision_memory_store_refuses_provider_scope_drift(tmp_path):
    journal = tmp_path / "memory.json"
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"id": "memstore_abc"})
        return httpx.Response(200, json={
            "id": "memstore_abc", "archived_at": None,
            "metadata": {"agency_os_managed": "true", "agency_os_org_id": "org-other",
                         "agency_os_workspace_id": "ws-a"},
        })
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(MemoryStoreProvisioningError, match="metadata differs"):
            provision_memory_store(client, journal, "research", org_id="org-a", workspace_id="ws-a",
                name="Research memory", description="Approved public research references.")
    stored = json.loads(journal.read_text())
    assert stored["stores"]["research"]["status"] == "manual_review"

