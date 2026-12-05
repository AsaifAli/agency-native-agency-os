"""Founder-invoked, fail-closed provisioning for Claude Managed Agents.

The script provisions only the provider-side Agent definition. Agency OS remains
the source of truth: the returned provider ID/version must be recorded in a new,
founder-approved immutable AgentVersion before runtime dispatch can use it.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from app.agent_registry_service import validate_runtime_config
from app.config import settings
from app.tool_registry import managed_agent_custom_tool_definitions
from app.prompt_safety import append_agent_safety_boundary


class AgentProvisioningError(RuntimeError):
    """Provider provisioning failed or needs explicit reconciliation."""


_MODEL_RE = re.compile(r"^claude-[a-zA-Z0-9][a-zA-Z0-9._-]{0,100}$")
_AGENT_ID_RE = re.compile(r"^agent_[A-Za-z0-9_-]{1,80}$")
_SKILL_ID_RE = re.compile(r"^(?:skill_[A-Za-z0-9_-]{1,80}|docx|pdf|pptx|xlsx)$")
_SKILL_VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_TOOLSET_TYPE = "agent_toolset_20260401"


def _validate_model(value: object) -> str | dict:
    if isinstance(value, str):
        if not _MODEL_RE.fullmatch(value):
            raise AgentProvisioningError("model must be a valid Claude model ID.")
        return value
    if not isinstance(value, dict) or set(value) - {"id", "effort", "speed", "inference_geo"}:
        raise AgentProvisioningError("model object contains unsupported fields.")
    model_id = value.get("id")
    if not isinstance(model_id, str) or not _MODEL_RE.fullmatch(model_id):
        raise AgentProvisioningError("model.id must be a valid Claude model ID.")
    normalized = {"id": model_id}
    effort = value.get("effort")
    if effort is not None:
        if isinstance(effort, str):
            if effort not in {"low", "medium", "high", "xhigh", "max"}:
                raise AgentProvisioningError("model.effort is invalid.")
            normalized["effort"] = effort
        elif isinstance(effort, dict) and set(effort) == {"type"} and effort["type"] in {"low", "medium", "high", "xhigh", "max"}:
            normalized["effort"] = {"type": effort["type"]}
        else:
            raise AgentProvisioningError("model.effort is invalid.")
    if "speed" in value:
        if value["speed"] not in {"standard", "fast"}:
            raise AgentProvisioningError("model.speed is invalid.")
        normalized["speed"] = value["speed"]
    if "inference_geo" in value:
        if value["inference_geo"] not in {"us", "global"}:
            raise AgentProvisioningError("model.inference_geo is invalid.")
        normalized["inference_geo"] = value["inference_geo"]
    return normalized


def _validate_multiagent(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != {"type", "subagents", "workflows", "advisor"}:
        raise AgentProvisioningError("multiagent must be a complete resolved OS specialist roster.")
    if value["type"] != "multiagent_20261001":
        raise AgentProvisioningError("Only the reviewed multiagent_20261001 topology is supported.")
    total = 0
    seen: set[tuple[str, int]] = set()
    normalized = {"type": value["type"]}
    for group in ("subagents", "workflows"):
        config = value[group]
        if config == {"type": "disabled"}:
            normalized[group] = {"type": "disabled"}
            continue
        if not isinstance(config, dict) or set(config) != {"type", "predefined_agents", "inline_agents"}:
            raise AgentProvisioningError(f"multiagent.{group} must be disabled or a predefined roster.")
        if config["type"] != "enabled" or config["inline_agents"] != {"type": "disabled"}:
            raise AgentProvisioningError("Inline agents must remain disabled.")
        roster = config["predefined_agents"]
        if not isinstance(roster, list) or not roster or len(roster) > 20:
            raise AgentProvisioningError(f"multiagent.{group} requires 1 to 20 predefined agents.")
        safe_roster = []
        for entry in roster:
            if not isinstance(entry, dict) or set(entry) != {"type", "id", "version"} or entry["type"] != "agent":
                raise AgentProvisioningError("Only explicitly version-pinned provider Agents may be delegated.")
            agent_id, version = entry["id"], entry["version"]
            if not isinstance(agent_id, str) or not _AGENT_ID_RE.fullmatch(agent_id):
                raise AgentProvisioningError("A provider specialist Agent ID is invalid.")
            if isinstance(version, bool) or not isinstance(version, int) or not 1 <= version <= 1_000_000:
                raise AgentProvisioningError("A provider specialist version must be pinned.")
            key = (agent_id, version)
            if key in seen:
                raise AgentProvisioningError("Provider specialist references must be unique across the roster.")
            seen.add(key)
            safe_roster.append({"type": "agent", "id": agent_id, "version": version})
        total += len(safe_roster)
        normalized[group] = {
            "type": "enabled",
            "predefined_agents": safe_roster,
            "inline_agents": {"type": "disabled"},
        }
    if total > 20:
        raise AgentProvisioningError("The combined provider specialist roster cannot exceed 20 entries.")
    advisor = value["advisor"]
    if advisor == {"type": "disabled"}:
        normalized["advisor"] = {"type": "disabled"}
    elif (
        isinstance(advisor, dict) and set(advisor) == {"type", "model"}
        and advisor["type"] == "enabled" and isinstance(advisor["model"], str)
        and _MODEL_RE.fullmatch(advisor["model"])
    ):
        normalized["advisor"] = {"type": "enabled", "model": advisor["model"]}
    else:
        raise AgentProvisioningError("multiagent.advisor must be disabled or a valid Claude model.")
    if all(normalized[group] == {"type": "disabled"} for group in ("subagents", "workflows")) and normalized["advisor"] == {"type": "disabled"}:
        raise AgentProvisioningError("At least one specialist group or advisor must be enabled.")
    return normalized


def build_agent_payload(manifest: object) -> dict[str, Any]:
    """Validate a declarative manifest and build a least-privilege provider payload."""
    if not isinstance(manifest, dict):
        raise AgentProvisioningError("Agent manifest must be a JSON object.")
    allowed = {
        "schema_version", "name", "model", "system", "description",
        "data_class", "tool_names", "skills", "multiagent", "memory_store_enabled",
    }
    if set(manifest) - allowed or manifest.get("schema_version") != 1:
        raise AgentProvisioningError("Agent manifest schema is unsupported or contains unknown fields.")
    name, system = manifest.get("name"), manifest.get("system")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise AgentProvisioningError("name must contain 1 to 200 characters.")
    if not isinstance(system, str) or not system.strip() or len(system) > 50000:
        raise AgentProvisioningError("system must contain 1 to 50000 characters.")
    description = manifest.get("description")
    if description is not None and (not isinstance(description, str) or len(description) > 1000):
        raise AgentProvisioningError("description must be at most 1000 characters.")
    if manifest.get("data_class") not in {"public", "synthetic"}:
        raise AgentProvisioningError("Claude Managed Agents provisioning is restricted to public/synthetic data.")
    system = append_agent_safety_boundary(system)
    if len(system) > 50000:
        raise AgentProvisioningError(
            "system plus the mandatory Agency OS safety boundary must be at most 50000 characters."
        )
    model = _validate_model(manifest.get("model"))

    tool_names = manifest.get("tool_names", [])
    if (
        not isinstance(tool_names, list) or len(tool_names) > 30
        or any(not isinstance(name, str) for name in tool_names)
        or len(tool_names) != len(set(tool_names))
    ):
        raise AgentProvisioningError("tool_names must be a unique list of at most 30 OS custom tools.")
    definitions = {item["name"]: item for item in managed_agent_custom_tool_definitions()}
    if any(name not in definitions for name in tool_names):
        raise AgentProvisioningError("tool_names contains a tool outside the no-approval OS tool registry.")
    tools = [definitions[name] for name in tool_names]

    skills = manifest.get("skills", [])
    if not isinstance(skills, list):
        raise AgentProvisioningError("skills must be a list of pinned references.")
    try:
        validated = validate_runtime_config("claude_managed_agents", {"skills": skills})["skills"] if skills else []
    except ValueError as exc:
        raise AgentProvisioningError("Skills must be reviewed, version-pinned OS or approved Anthropic Skills.") from exc
    provider_skills = [
        {"type": item["type"], "skill_id": item["skill_id"], "version": item["version"]}
        for item in validated
    ]
    memory_store_enabled = manifest.get("memory_store_enabled", False)
    if not isinstance(memory_store_enabled, bool):
        raise AgentProvisioningError("memory_store_enabled must be a boolean.")
    if provider_skills or memory_store_enabled:
        tools.insert(0, {
            "type": _TOOLSET_TYPE,
            "default_config": {"enabled": False},
            "configs": [{"type": "read", "name": "read", "enabled": True}],
        })

    payload: dict[str, Any] = {
        "name": name.strip(),
        "model": model,
        "system": system,
        "tools": tools,
        "mcp_servers": [],
        "skills": provider_skills,
        "metadata": {"agency_os_managed": "true", "agency_os_schema_version": "1"},
    }
    if description is not None:
        payload["description"] = description
    if manifest.get("multiagent") is not None:
        if manifest["data_class"] not in {"public", "synthetic"}:
            raise AgentProvisioningError("Multiagent provisioning is restricted to public/synthetic data.")
        payload["multiagent"] = _validate_multiagent(manifest["multiagent"])
    return payload


@contextmanager
def _journal_lock(path: Path):
    """Serialize provisioning across processes; provider create APIs lack idempotency keys."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = path.with_name(path.name + ".lock")
    if lock_path.is_symlink():
        raise AgentProvisioningError("Provisioning lock must not be a symbolic link.")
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
        raise AgentProvisioningError("Provisioning journal must not be a symbolic link.")
    if not path.exists():
        return {"schema_version": 1, "agents": {}}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AgentProvisioningError("Provisioning journal is unreadable or invalid.") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("agents"), dict):
        raise AgentProvisioningError("Provisioning journal schema is invalid.")
    return value


def _save_journal(path: Path, value: dict) -> None:
    if path.is_symlink():
        raise AgentProvisioningError("Provisioning journal must not be a symbolic link.")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, temporary = tempfile.mkstemp(prefix=".claude-agents-", suffix=".tmp", dir=path.parent)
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


def _provision_agent_locked(
    client: httpx.Client,
    journal_path: Path,
    key: str,
    manifest: dict,
    *,
    existing_agent_id: str | None = None,
) -> dict[str, Any]:
    """Create once or optimistically update a pinned provider Agent.

    Ambiguous writes are never retried automatically. A founder must inspect
    provider state and reconcile the local journal before a subsequent apply.
    """
    if not isinstance(key, str) or re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", key) is None:
        raise AgentProvisioningError("Provisioning key must be a stable lowercase identifier.")
    payload = build_agent_payload(manifest)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    journal = _load_journal(journal_path)
    current = journal["agents"].get(key)
    if current is not None:
        if not isinstance(current, dict) or current.get("status") in {"create_pending", "update_pending", "manual_review"}:
            raise AgentProvisioningError("A previous provider write is ambiguous; reconcile it before retrying.")
        if current.get("status") != "ready":
            raise AgentProvisioningError("Provisioning journal has an unknown state; reconcile it before continuing.")
        mapped_id, mapped_version = current.get("agent_id"), current.get("version")
        if (
            not isinstance(mapped_id, str) or not _AGENT_ID_RE.fullmatch(mapped_id)
            or isinstance(mapped_version, bool) or not isinstance(mapped_version, int)
            or mapped_version < 1
        ):
            raise AgentProvisioningError("Provisioning journal is missing a valid provider Agent ID/version.")
        if existing_agent_id is not None and existing_agent_id != mapped_id:
            raise AgentProvisioningError("The supplied provider Agent ID differs from this journal key.")
        if current.get("config_sha256") == digest:
            try:
                check = client.get(f"/v1/agents/{mapped_id}")
            except httpx.HTTPError as exc:
                raise AgentProvisioningError("Could not verify the provider Agent before reporting it unchanged.") from exc
            if check.status_code != 200:
                raise AgentProvisioningError(f"Provider Agent verification returned HTTP {check.status_code}.")
            try:
                remote = check.json()
            except ValueError as exc:
                raise AgentProvisioningError("Provider Agent verification returned invalid JSON.") from exc
            if (
                not isinstance(remote, dict) or remote.get("id") != mapped_id
                or remote.get("archived_at") is not None or remote.get("version") != mapped_version
            ):
                raise AgentProvisioningError("Provider Agent drifted or was archived; reconcile before provisioning.")
            return {"key": key, "agent_id": mapped_id, "version": mapped_version, "status": "unchanged"}
        existing_agent_id = mapped_id
    if existing_agent_id is not None and not _AGENT_ID_RE.fullmatch(existing_agent_id):
        raise AgentProvisioningError("existing_agent_id is invalid.")
    if existing_agent_id:
        try:
            remote = client.get(f"/v1/agents/{existing_agent_id}")
        except httpx.HTTPError as exc:
            raise AgentProvisioningError("Could not inspect the provider Agent before update.") from exc
        if remote.status_code != 200:
            raise AgentProvisioningError(f"Provider Agent inspection returned HTTP {remote.status_code}.")
        try:
            remote_agent = remote.json()
        except ValueError as exc:
            raise AgentProvisioningError("Provider Agent inspection returned invalid JSON.") from exc
        if not isinstance(remote_agent, dict) or remote_agent.get("id") != existing_agent_id or remote_agent.get("archived_at"):
            raise AgentProvisioningError("Provider Agent is missing, malformed or archived.")
        remote_version = remote_agent.get("version")
        if isinstance(remote_version, bool) or not isinstance(remote_version, int) or remote_version < 1:
            raise AgentProvisioningError("Provider Agent version is invalid.")
        expected_version = current.get("version") if current else remote_version
        if remote_version != expected_version:
            raise AgentProvisioningError("Provider Agent changed since the journal snapshot; reconcile before updating.")
        payload["version"] = remote_version
        endpoint = f"/v1/agents/{existing_agent_id}"
        operation = "update_pending"
    else:
        endpoint = "/v1/agents"
        operation = "create_pending"

    previous = current
    was_update = bool(existing_agent_id)
    journal["agents"][key] = {
        "status": operation,
        "agent_id": existing_agent_id,
        "version": current.get("version") if current else None,
        "config_sha256": digest,
    }
    _save_journal(journal_path, journal)
    try:
        response = client.post(endpoint, json=payload)
    except httpx.HTTPError as exc:
        journal["agents"][key]["status"] = "manual_review"
        _save_journal(journal_path, journal)
        raise AgentProvisioningError("Provider write outcome is ambiguous; inspect provider state and reconcile manually.") from exc
    if response.status_code < 200 or response.status_code >= 300:
        if 400 <= response.status_code < 500 and response.status_code != 429:
            if previous is None:
                journal["agents"].pop(key, None)
            else:
                journal["agents"][key] = previous
        else:
            journal["agents"][key]["status"] = "manual_review"
        _save_journal(journal_path, journal)
        raise AgentProvisioningError(f"Provider Agent write returned HTTP {response.status_code}.")
    try:
        result = response.json()
    except ValueError as exc:
        journal["agents"][key]["status"] = "manual_review"
        _save_journal(journal_path, journal)
        raise AgentProvisioningError("Provider Agent write returned invalid JSON; reconcile manually.") from exc
    if not isinstance(result, dict):
        journal["agents"][key]["status"] = "manual_review"
        _save_journal(journal_path, journal)
        raise AgentProvisioningError("Provider write succeeded without a reconcilable Agent object.")
    returned_id, returned_version = result.get("id"), result.get("version")
    if (
        not isinstance(returned_id, str)
        or not _AGENT_ID_RE.fullmatch(returned_id)
        or isinstance(returned_version, bool) or not isinstance(returned_version, int)
        or returned_version < 1 or result.get("archived_at")
        or (existing_agent_id and returned_id != existing_agent_id)
    ):
        journal["agents"][key]["status"] = "manual_review"
        _save_journal(journal_path, journal)
        raise AgentProvisioningError("Provider write succeeded without a reconcilable Agent ID/version.")
    journal["agents"][key] = {
        "status": "ready",
        "agent_id": returned_id,
        "version": returned_version,
        "config_sha256": digest,
    }
    _save_journal(journal_path, journal)
    return {"key": key, "agent_id": returned_id, "version": returned_version, "status": "updated" if was_update else "created"}


def provision_agent(
    client: httpx.Client, journal_path: Path, key: str, manifest: dict,
    *, existing_agent_id: str | None = None,
) -> dict[str, Any]:
    with _journal_lock(journal_path):
        return _provision_agent_locked(
            client, journal_path, key, manifest, existing_agent_id=existing_agent_id,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision a least-privilege Claude Managed Agent from a reviewed JSON manifest.")
    parser.add_argument("--manifest", required=True, help="Path to a reviewed JSON Agent manifest.")
    parser.add_argument("--key", required=True, help="Stable local provisioning key.")
    parser.add_argument("--existing-agent-id", help="Existing provider Agent ID for an explicitly pinned update.")
    parser.add_argument("--journal-file", default=str(Path.home() / ".config" / "agency-os" / "claude-agents.json"))
    parser.add_argument("--apply", action="store_true", help="Write to Anthropic. Without this flag, validate only.")
    args = parser.parse_args()
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        payload = build_agent_payload(manifest)
    except (OSError, json.JSONDecodeError) as exc:
        parser.error(f"Cannot read Agent manifest: {exc}")
    if not args.apply:
        print(json.dumps(payload, indent=2, sort_keys=True))
        print("Dry run only. Pass --apply to provision the provider Agent.")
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
        result = provision_agent(
            client, Path(args.journal_file).expanduser(), args.key, manifest,
            existing_agent_id=args.existing_agent_id,
        )
    print(json.dumps(result, sort_keys=True))
    print("Record this exact provider Agent ID/version in a new founder-approved immutable Agency OS AgentVersion.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
