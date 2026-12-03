import json

import httpx
import pytest

from scripts.provision_claude_environment import (
    EnvironmentProvisioningError,
    build_environment_payload,
    provision_environment,
)


def manifest(**overrides):
    value = {
        "schema_version": 1,
        "name": "Agency OS Synthetic Research",
        "description": "Restricted environment for synthetic/public research tasks.",
        "allowed_hosts": ["example.com", "docs.python.org"],
    }
    value.update(overrides)
    return value


def test_build_environment_payload_defaults_to_restricted_networking():
    payload = build_environment_payload(manifest())
    assert payload["config"]["networking"] == {
        "type": "limited",
        "allowed_hosts": ["docs.python.org", "example.com"],
        "allow_package_managers": False,
        "allow_mcp_servers": False,
    }
    assert "packages" not in payload["config"]


@pytest.mark.parametrize("host", [
    "https://example.com", "example.com:443", "*.example.com",
    "localhost", "api.internal", "127.0.0.1", "10.0.0.2",
    "user:pass@example.com", "example.com/path", "bad host",
])
def test_environment_rejects_unbounded_or_private_hosts(host):
    with pytest.raises(EnvironmentProvisioningError):
        build_environment_payload(manifest(allowed_hosts=[host]))


def test_environment_rejects_duplicate_hosts_and_unknown_fields():
    with pytest.raises(EnvironmentProvisioningError, match="duplicates"):
        build_environment_payload(manifest(allowed_hosts=["example.com", "EXAMPLE.COM"]))
    with pytest.raises(EnvironmentProvisioningError, match="unknown fields"):
        build_environment_payload(manifest(unrestricted=True))


def test_provision_environment_creates_and_journals_restricted_environment(tmp_path):
    journal = tmp_path / "private" / "environments.json"
    def handler(request):
        assert request.method == "POST"
        assert request.url.path == "/v1/environments"
        body = json.loads(request.content)
        assert body["config"]["networking"]["allow_package_managers"] is False
        assert body["config"]["networking"]["allow_mcp_servers"] is False
        return httpx.Response(200, json={
            "id": "env_01AbCdEfGhIjKlMnOpQrStUv",
            "archived_at": None,
            "config": body["config"],
        })
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        result = provision_environment(client, journal, "synthetic-research", manifest())
    assert result["status"] == "created"
    stored = json.loads(journal.read_text())
    assert stored["environments"]["synthetic-research"]["environment_id"] == "env_01AbCdEfGhIjKlMnOpQrStUv"
    assert journal.stat().st_mode & 0o777 == 0o600


def test_provision_environment_is_idempotent_when_manifest_is_unchanged(tmp_path):
    journal = tmp_path / "environments.json"
    calls = []
    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            payload = json.loads(request.content)
            return httpx.Response(200, json={
                "id": "env_01AbCdEfGhIjKlMnOpQrStUv",
                "archived_at": None,
                "name": payload["name"],
                "config": payload["config"],
            })
        return httpx.Response(200, json={
            "id": "env_01AbCdEfGhIjKlMnOpQrStUv",
            "archived_at": None,
            "name": "Agency OS Synthetic Research",
            "config": build_environment_payload(manifest())["config"],
        })
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        first = provision_environment(client, journal, "synthetic-research", manifest())
        second = provision_environment(client, journal, "synthetic-research", manifest())
    assert first["status"] == "created"
    assert second["status"] == "unchanged"
    assert calls == ["POST", "GET"]


def test_provision_environment_refuses_changed_policy_under_same_key(tmp_path):
    journal = tmp_path / "environments.json"
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={
            "id": "env_01AbCdEfGhIjKlMnOpQrStUv",
            "archived_at": None,
            "config": build_environment_payload(manifest())["config"],
        })
    )) as client:
        provision_environment(client, journal, "synthetic-research", manifest())
        with pytest.raises(EnvironmentProvisioningError, match="new environment"):
            provision_environment(client, journal, "synthetic-research", manifest(allowed_hosts=["example.org"]))


def test_provision_environment_does_not_repeat_ambiguous_create(tmp_path):
    journal = tmp_path / "environments.json"
    def handler(_request):
        raise httpx.ReadTimeout("provider may have created environment")
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(EnvironmentProvisioningError, match="ambiguous"):
            provision_environment(client, journal, "synthetic-research", manifest())
        with pytest.raises(EnvironmentProvisioningError, match="reconcile"):
            provision_environment(client, journal, "synthetic-research", manifest())
    stored = json.loads(journal.read_text())
    assert stored["environments"]["synthetic-research"]["status"] == "manual_review"


def test_provision_environment_rejects_provider_policy_drift(tmp_path):
    journal = tmp_path / "environments.json"
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={
            "id": "env_01AbCdEfGhIjKlMnOpQrStUv",
            "archived_at": None,
            "config": {"type": "cloud", "networking": {"type": "unrestricted"}},
        })
    )) as client:
        with pytest.raises(EnvironmentProvisioningError, match="does not match"):
            provision_environment(client, journal, "synthetic-research", manifest())
    stored = json.loads(journal.read_text())
    assert stored["environments"]["synthetic-research"]["status"] == "manual_review"


def test_provision_environment_creates_private_lock_file(tmp_path):
    journal = tmp_path / "environments.json"
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={
            "id": "env_01AbCdEfGhIjKlMnOpQrStUv",
            "archived_at": None,
            "config": build_environment_payload(manifest())["config"],
        })
    )) as client:
        provision_environment(client, journal, "synthetic-research", manifest())
    assert (tmp_path / "environments.json.lock").stat().st_mode & 0o777 == 0o600


def test_provision_environment_refuses_to_report_unchanged_when_network_policy_drifted(tmp_path):
    journal = tmp_path / "environments.json"
    def handler(request):
        if request.method == "POST":
            payload = json.loads(request.content)
            return httpx.Response(200, json={
                "id": "env_01AbCdEfGhIjKlMnOpQrStUv",
                "archived_at": None,
                "name": payload["name"],
                "config": payload["config"],
            })
        return httpx.Response(200, json={
            "id": "env_01AbCdEfGhIjKlMnOpQrStUv",
            "archived_at": None,
            "name": "Agency OS Synthetic Research",
            "config": {
                "type": "cloud",
                "networking": {"type": "unrestricted"},
            },
        })
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        provision_environment(client, journal, "synthetic-research", manifest())
        with pytest.raises(EnvironmentProvisioningError, match="drifted or was archived"):
            provision_environment(client, journal, "synthetic-research", manifest())
