"""Founder-invoked, fail-closed provisioning for workspace-bound Claude Memory Stores.

Memory Store creation is opt-in and dry-run by default. The private journal binds
a stable local key to one exact Agency OS organization/workspace and provider ID.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path

import httpx

from app.config import settings


class MemoryStoreProvisioningError(RuntimeError):
    """Provider provisioning failed or requires manual reconciliation."""


_STORE_ID_RE = re.compile(r"^memstore_[A-Za-z0-9_]{1,120}$")
_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")


def _safe_scope(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or any(ord(c) < 32 for c in value):
        raise MemoryStoreProvisioningError(f"{field} must be a non-empty bounded identifier.")
    return value


@contextmanager
def _journal_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise MemoryStoreProvisioningError("Provisioning journal must not be a symbolic link.")
    lock_path = path.with_name(path.name + ".lock")
    if lock_path.is_symlink():
        raise MemoryStoreProvisioningError("Provisioning lock must not be a symbolic link.")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.chmod(lock_path, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _load(path: Path) -> dict:
    if path.is_symlink():
        raise MemoryStoreProvisioningError("Provisioning journal must not be a symbolic link.")
    if not path.exists():
        return {"schema_version": 1, "stores": {}}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MemoryStoreProvisioningError("Provisioning journal is unreadable or invalid.") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("stores"), dict):
        raise MemoryStoreProvisioningError("Provisioning journal schema is invalid.")
    return value


def _save(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".tmp")
    if temporary.is_symlink():
        raise MemoryStoreProvisioningError("Provisioning temporary file must not be a symbolic link.")
    fd = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(value, sort_keys=True, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        if temporary.exists():
            temporary.unlink()


def _verify(client: httpx.Client, store_id: str, org_id: str, workspace_id: str) -> dict:
    try:
        response = client.get(f"/v1/memory_stores/{store_id}")
    except httpx.HTTPError as exc:
        raise MemoryStoreProvisioningError("Could not verify the provider Memory Store.") from exc
    if response.status_code != 200:
        raise MemoryStoreProvisioningError(f"Memory Store verification returned HTTP {response.status_code}.")
    try:
        store = response.json()
    except ValueError as exc:
        raise MemoryStoreProvisioningError("Memory Store verification returned invalid JSON.") from exc
    metadata = store.get("metadata") if isinstance(store, dict) else None
    if (
        not isinstance(store, dict) or store.get("id") != store_id
        or store.get("archived_at") is not None or not isinstance(metadata, dict)
        or metadata.get("agency_os_managed") != "true"
        or metadata.get("agency_os_org_id") != org_id
        or metadata.get("agency_os_workspace_id") != workspace_id
    ):
        raise MemoryStoreProvisioningError("Provider Memory Store is archived or its organization/workspace metadata differs.")
    return store


def provision_memory_store(
    client: httpx.Client, journal_path: Path, key: str, *,
    org_id: str, workspace_id: str, name: str, description: str,
) -> dict:
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise MemoryStoreProvisioningError("key must be a stable lowercase identifier.")
    org_id = _safe_scope(org_id, "org_id")
    workspace_id = _safe_scope(workspace_id, "workspace_id")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise MemoryStoreProvisioningError("name must contain 1 to 200 characters.")
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        raise MemoryStoreProvisioningError("description must contain 1 to 1024 characters.")
    with _journal_lock(journal_path):
        journal = _load(journal_path)
        current = journal["stores"].get(key)
        if current is not None:
            if not isinstance(current, dict) or current.get("status") != "ready":
                raise MemoryStoreProvisioningError("A prior provider write is ambiguous; reconcile it manually before retrying.")
            store_id = current.get("memory_store_id")
            if not isinstance(store_id, str) or not _STORE_ID_RE.fullmatch(store_id):
                raise MemoryStoreProvisioningError("Provisioning journal contains an invalid Memory Store ID.")
            if current.get("org_id") != org_id or current.get("workspace_id") != workspace_id:
                raise MemoryStoreProvisioningError("Journal key is already bound to a different OS workspace.")
            _verify(client, store_id, org_id, workspace_id)
            return {"key": key, "memory_store_id": store_id, "status": "unchanged"}
        journal["stores"][key] = {
            "status": "create_pending", "org_id": org_id, "workspace_id": workspace_id,
            "name": name.strip(),
        }
        _save(journal_path, journal)
        payload = {
            "name": name.strip(),
            "description": description.strip(),
            "metadata": {
                "agency_os_managed": "true",
                "agency_os_org_id": org_id,
                "agency_os_workspace_id": workspace_id,
            },
        }
        try:
            response = client.post("/v1/memory_stores", json=payload)
        except httpx.HTTPError as exc:
            journal["stores"][key]["status"] = "manual_review"
            _save(journal_path, journal)
            raise MemoryStoreProvisioningError("Provider create outcome is ambiguous; inspect Anthropic and reconcile before retrying.") from exc
        if response.status_code < 200 or response.status_code >= 300:
            if 400 <= response.status_code < 500 and response.status_code != 429:
                journal["stores"].pop(key, None)
            else:
                journal["stores"][key]["status"] = "manual_review"
            _save(journal_path, journal)
            raise MemoryStoreProvisioningError(f"Provider Memory Store create returned HTTP {response.status_code}.")
        try:
            created = response.json()
        except ValueError as exc:
            journal["stores"][key]["status"] = "manual_review"
            _save(journal_path, journal)
            raise MemoryStoreProvisioningError("Provider create returned invalid JSON; reconcile manually.") from exc
        store_id = created.get("id") if isinstance(created, dict) else None
        if not isinstance(store_id, str) or not _STORE_ID_RE.fullmatch(store_id):
            journal["stores"][key]["status"] = "manual_review"
            _save(journal_path, journal)
            raise MemoryStoreProvisioningError("Provider create response did not contain a valid Memory Store ID.")
        try:
            _verify(client, store_id, org_id, workspace_id)
        except MemoryStoreProvisioningError:
            journal["stores"][key]["status"] = "manual_review"
            journal["stores"][key]["memory_store_id"] = store_id
            _save(journal_path, journal)
            raise
        journal["stores"][key] = {
            "status": "ready", "org_id": org_id, "workspace_id": workspace_id,
            "memory_store_id": store_id, "name": name.strip(),
        }
        _save(journal_path, journal)
        return {"key": key, "memory_store_id": store_id, "status": "created"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", required=True, help="Stable local journal key, e.g. research-team")
    parser.add_argument("--org-id", required=True, help="Exact Agency OS organization ID")
    parser.add_argument("--workspace-id", required=True, help="Exact Agency OS workspace ID")
    parser.add_argument("--name", required=True, help="Provider Memory Store display name")
    parser.add_argument("--description", required=True, help="Description shown to the agent")
    parser.add_argument("--journal", type=Path, default=Path.home() / ".config/agency-os/claude-memory-stores.json")
    parser.add_argument("--apply", action="store_true", help="Actually create the provider resource; default is dry-run")
    args = parser.parse_args()
    payload = {
        "name": args.name, "description": args.description,
        "metadata": {"agency_os_managed": "true", "agency_os_org_id": args.org_id,
                     "agency_os_workspace_id": args.workspace_id},
    }
    if not args.apply:
        print(json.dumps({"mode": "dry_run", "payload": payload}, indent=2))
        return
    if not settings.anthropic_api_key:
        raise SystemExit("ANTHROPIC_API_KEY is required for --apply.")
    headers = {
        "Authorization": f"Bearer {settings.anthropic_api_key}",
        "anthropic-version": settings.anthropic_api_version,
        "anthropic-beta": "agent-memory-2026-07-22",
        "Content-Type": "application/json",
    }
    with httpx.Client(base_url=settings.anthropic_api_base_url.rstrip("/"), headers=headers, timeout=settings.anthropic_request_timeout_seconds) as client:
        result = provision_memory_store(
            client, args.journal, args.key, org_id=args.org_id, workspace_id=args.workspace_id,
            name=args.name, description=args.description,
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
