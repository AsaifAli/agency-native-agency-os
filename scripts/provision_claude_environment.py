"""Founder-invoked creation of a restricted Claude Managed Agents cloud environment.

Environment updates and deletion are deliberately not automated: provider
network policy changes can broaden sandbox egress for every session using it.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from app.config import settings


class EnvironmentProvisioningError(RuntimeError):
    """Environment creation failed or requires provider-side reconciliation."""


_HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_ENVIRONMENT_ID_RE = re.compile(r"^env_[A-Za-z0-9_-]{1,80}$")


def _validate_host(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 253:
        raise EnvironmentProvisioningError("Each allowed host must be a bare DNS hostname.")
    if any(token in value for token in (":", "/", "*", "@", "?", "#", "\\")):
        raise EnvironmentProvisioningError("Allowed hosts cannot contain schemes, ports, paths, wildcards or credentials.")
    host = value.lower().rstrip(".")
    if not host or host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal", ".test")):
        raise EnvironmentProvisioningError("Local or private hostnames are not permitted.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        if (
            address.is_private or address.is_loopback or address.is_link_local
            or address.is_multicast or address.is_reserved or address.is_unspecified
        ):
            raise EnvironmentProvisioningError("Private or reserved IP addresses are not permitted.")
        raise EnvironmentProvisioningError("Use explicit DNS hostnames, not IP addresses.")
    labels = host.split(".")
    if len(labels) < 2 or any(not _HOST_LABEL_RE.fullmatch(label) for label in labels):
        raise EnvironmentProvisioningError("Allowed host is not a valid fully-qualified DNS hostname.")
    return host


def build_environment_payload(manifest: object) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        raise EnvironmentProvisioningError("Environment manifest must be a JSON object.")
    if set(manifest) - {"schema_version", "name", "description", "allowed_hosts"} or manifest.get("schema_version") != 1:
        raise EnvironmentProvisioningError("Environment manifest schema is unsupported or contains unknown fields.")
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 256:
        raise EnvironmentProvisioningError("name must contain 1 to 256 characters.")
    description = manifest.get("description", "Agency OS restricted Managed Agents environment.")
    if not isinstance(description, str) or len(description) > 1024:
        raise EnvironmentProvisioningError("description must be at most 1024 characters.")
    hosts = manifest.get("allowed_hosts", [])
    if not isinstance(hosts, list) or len(hosts) > 64:
        raise EnvironmentProvisioningError("allowed_hosts must contain at most 64 explicit hostnames.")
    normalized = [_validate_host(host) for host in hosts]
    if len(normalized) != len(set(normalized)):
        raise EnvironmentProvisioningError("allowed_hosts must not contain duplicates.")
    return {
        "name": name.strip(),
        "description": description,
        "metadata": {"agency_os_managed": "true", "agency_os_schema_version": "1"},
        "config": {
            "type": "cloud",
            "networking": {
                "type": "limited",
                "allowed_hosts": sorted(normalized),
                "allow_package_managers": False,
                "allow_mcp_servers": False,
            },
        },
    }


@contextmanager
def _journal_lock(path: Path):
    """Serialize provisioning across processes; provider create APIs lack idempotency keys."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = path.with_name(path.name + ".lock")
    if lock_path.is_symlink():
        raise EnvironmentProvisioningError("Environment lock must not be a symbolic link.")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.chmod(lock_path, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _load_journal(path: Path) -> dict:
    if path.is_symlink():
        raise EnvironmentProvisioningError("Environment journal must not be a symbolic link.")
    if not path.exists():
        return {"schema_version": 1, "environments": {}}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EnvironmentProvisioningError("Environment journal is unreadable or invalid.") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("environments"), dict):
        raise EnvironmentProvisioningError("Environment journal schema is invalid.")
    return value


def _save_journal(path: Path, value: dict) -> None:
    if path.is_symlink():
        raise EnvironmentProvisioningError("Environment journal must not be a symbolic link.")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, temporary = tempfile.mkstemp(prefix=".claude-environments-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(value, sort_keys=True, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _verify_environment(client: httpx.Client, environment_id: str, payload: dict) -> None:
    try:
        response = client.get(f"/v1/environments/{environment_id}")
    except httpx.HTTPError as exc:
        raise EnvironmentProvisioningError("Could not verify the provider Environment before reporting it unchanged.") from exc
    if response.status_code != 200:
        raise EnvironmentProvisioningError(f"Provider Environment verification returned HTTP {response.status_code}.")
    try:
        remote = response.json()
    except ValueError as exc:
        raise EnvironmentProvisioningError("Provider Environment verification returned invalid JSON.") from exc
    config = remote.get("config") if isinstance(remote, dict) else None
    packages = config.get("packages") if isinstance(config, dict) else None
    packages_empty = packages is None or (
        isinstance(packages, dict)
        and all(packages.get(manager, []) == [] for manager in ("apt", "cargo", "gem", "go", "npm", "pip"))
    )
    if (
        not isinstance(remote, dict) or remote.get("id") != environment_id
        or remote.get("archived_at") is not None
        or remote.get("name") != payload["name"]
        or not isinstance(config, dict) or config.get("type") != "cloud"
        or config.get("networking") != payload["config"]["networking"]
        or not packages_empty
    ):
        raise EnvironmentProvisioningError("Provider Environment drifted or was archived; reconcile before using it.")


def _provision_environment_locked(
    client: httpx.Client, journal_path: Path, key: str, manifest: dict,
) -> dict[str, Any]:
    if not isinstance(key, str) or re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", key) is None:
        raise EnvironmentProvisioningError("Provisioning key must be a stable lowercase identifier.")
    payload = build_environment_payload(manifest)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    journal = _load_journal(journal_path)
    current = journal["environments"].get(key)
    if current is not None:
        if not isinstance(current, dict) or current.get("status") in {"create_pending", "manual_review"}:
            raise EnvironmentProvisioningError("A previous provider write is ambiguous; reconcile it before retrying.")
        if current.get("config_sha256") == digest and current.get("status") == "ready":
            environment_id = current.get("environment_id")
            if not isinstance(environment_id, str) or not _ENVIRONMENT_ID_RE.fullmatch(environment_id):
                raise EnvironmentProvisioningError("Provisioning journal is missing a valid provider Environment ID.")
            _verify_environment(client, environment_id, payload)
            return {"key": key, "environment_id": environment_id, "status": "unchanged"}
        raise EnvironmentProvisioningError(
            "Environment configuration changed. Create a new environment with a new key; do not mutate a live sandbox policy."
        )
    journal["environments"][key] = {"status": "create_pending", "config_sha256": digest}
    _save_journal(journal_path, journal)
    try:
        response = client.post("/v1/environments", json=payload)
    except httpx.HTTPError as exc:
        journal["environments"][key]["status"] = "manual_review"
        _save_journal(journal_path, journal)
        raise EnvironmentProvisioningError("Environment create outcome is ambiguous; inspect provider state and reconcile manually.") from exc
    if response.status_code < 200 or response.status_code >= 300:
        if 400 <= response.status_code < 500 and response.status_code != 429:
            journal["environments"].pop(key, None)
        else:
            journal["environments"][key]["status"] = "manual_review"
        _save_journal(journal_path, journal)
        raise EnvironmentProvisioningError(f"Provider Environment create returned HTTP {response.status_code}.")
    try:
        result = response.json()
    except ValueError as exc:
        journal["environments"][key]["status"] = "manual_review"
        _save_journal(journal_path, journal)
        raise EnvironmentProvisioningError("Provider Environment response was invalid; reconcile manually.") from exc
    environment_id = result.get("id") if isinstance(result, dict) else None
    actual_config = result.get("config") if isinstance(result, dict) else None
    if (
        not isinstance(environment_id, str) or not _ENVIRONMENT_ID_RE.fullmatch(environment_id)
        or result.get("archived_at") is not None
        or not isinstance(actual_config, dict)
        or actual_config.get("type") != "cloud"
        or actual_config.get("networking") != payload["config"]["networking"]
    ):
        journal["environments"][key]["status"] = "manual_review"
        _save_journal(journal_path, journal)
        raise EnvironmentProvisioningError("Created Environment does not match the requested restricted policy; reconcile manually.")
    journal["environments"][key] = {
        "status": "ready",
        "environment_id": environment_id,
        "config_sha256": digest,
    }
    _save_journal(journal_path, journal)
    return {"key": key, "environment_id": environment_id, "status": "created"}


def provision_environment(
    client: httpx.Client, journal_path: Path, key: str, manifest: dict,
) -> dict[str, Any]:
    with _journal_lock(journal_path):
        return _provision_environment_locked(client, journal_path, key, manifest)


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a restricted Claude Managed Agents cloud environment.")
    parser.add_argument("--manifest", required=True, help="Path to reviewed JSON Environment manifest.")
    parser.add_argument("--key", required=True, help="Stable local provisioning key.")
    parser.add_argument("--journal-file", default=str(Path.home() / ".config" / "agency-os" / "claude-environments.json"))
    parser.add_argument("--apply", action="store_true", help="Create the provider Environment. Dry-run is the default.")
    args = parser.parse_args()
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        payload = build_environment_payload(manifest)
    except (OSError, json.JSONDecodeError) as exc:
        parser.error(f"Cannot read Environment manifest: {exc}")
    if not args.apply:
        print(json.dumps(payload, indent=2, sort_keys=True))
        print("Dry run only. Pass --apply to create the provider Environment.")
        return 0
    if not settings.anthropic_api_key:
        parser.error("ANTHROPIC_API_KEY is required with --apply.")
    headers = {
        "x-api-key": settings.anthropic_api_key,
        "anthropic-version": settings.anthropic_api_version,
        "anthropic-beta": settings.anthropic_managed_agents_beta,
    }
    with httpx.Client(
        base_url=settings.anthropic_api_base_url.rstrip("/"),
        headers=headers,
        timeout=settings.anthropic_request_timeout_seconds,
    ) as client:
        result = provision_environment(client, Path(args.journal_file).expanduser(), args.key, manifest)
    print(json.dumps(result, sort_keys=True))
    print("Set CLAUDE_MANAGED_ENVIRONMENT_ID to this ID only after reviewing the provider Environment in the Anthropic Console.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
