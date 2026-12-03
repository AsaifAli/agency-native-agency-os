"""Resolve a versioned, workspace-scoped Claude specialist roster."""
from __future__ import annotations

import re

from app.models import Agent, AgentVersion, DataClass

_AGENT_ID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


def validate_multiagent_config(value: object) -> dict:
    if not isinstance(value, dict) or set(value) - {"subagents", "workflows", "advisor_model"}:
        raise ValueError("multiagent must contain only subagents, workflows and advisor_model")
    normalized: dict = {}
    seen: set[tuple[str, str]] = set()
    total_references = 0
    for group in ("subagents", "workflows"):
        entries = value.get(group, [])
        if not isinstance(entries, list) or len(entries) > 20:
            raise ValueError(f"multiagent {group} must contain at most 20 predefined OS Agent references")
        total_references += len(entries)
        if total_references > 20:
            raise ValueError("multiagent combined specialist roster cannot exceed 20 references")
        safe_entries = []
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"agent_id", "version_id"}:
                raise ValueError(f"each multiagent {group} entry must pin an OS Agent and AgentVersion")
            agent_id, version_id = entry.get("agent_id"), entry.get("version_id")
            if not isinstance(agent_id, str) or not _AGENT_ID_RE.fullmatch(agent_id):
                raise ValueError("multiagent must pin an OS Agent ID")
            if not isinstance(version_id, str) or not _AGENT_ID_RE.fullmatch(version_id):
                raise ValueError("multiagent AgentVersion ID is invalid")
            key = (agent_id, version_id)
            if key in seen:
                raise ValueError(f"multiagent {group} references must be unique")
            seen.add(key)
            safe_entries.append({"agent_id": agent_id, "version_id": version_id})
        normalized[group] = safe_entries
    advisor = value.get("advisor_model")
    if advisor is not None:
        if not isinstance(advisor, str) or re.fullmatch(r"claude-[a-z0-9.-]{1,100}", advisor) is None:
            raise ValueError("multiagent advisor_model must be a valid Claude model identifier")
        normalized["advisor_model"] = advisor
    if not normalized["subagents"] and not normalized["workflows"] and advisor is None:
        raise ValueError("multiagent must enable at least one predefined specialist or advisor")
    return normalized


def resolve_provider_multiagent(
    db, *, org_id: str, workspace_id: str, parent_agent_id: str, runtime_config: dict,
) -> tuple[dict, dict]:
    config = validate_multiagent_config(runtime_config.get("multiagent"))
    if not runtime_config.get("provider_agent_id") or not runtime_config.get("provider_agent_version"):
        raise ValueError("multiagent coordinator must pin its provider Agent ID and version")
    provider_roster: dict[str, dict] = {}

    def resolve_group(group: str) -> dict:
        references = config[group]
        if not references:
            return {"type": "disabled"}
        resolved = []
        for reference in references:
            agent = db.query(Agent).filter_by(
                id=reference["agent_id"], org_id=org_id, workspace_id=workspace_id, enabled=True,
            ).one_or_none()
            if agent is None or agent.id == parent_agent_id or agent.current_version_id != reference["version_id"]:
                raise ValueError("multiagent roster contains an unavailable, inactive or self-referencing OS Agent")
            version = db.query(AgentVersion).filter_by(
                id=reference["version_id"], org_id=org_id, workspace_id=workspace_id, agent_id=agent.id,
            ).one_or_none()
            if version is None or version.runtime != "claude_managed_agents" or version.data_class not in {DataClass.public, DataClass.synthetic}:
                raise ValueError("multiagent roster contains an ineligible OS AgentVersion")
            child_config = version.runtime_config or {}
            provider_id = child_config.get("provider_agent_id")
            provider_version = child_config.get("provider_agent_version")
            if (
                not isinstance(provider_id, str)
                or re.fullmatch(r"agent_[A-Za-z0-9_-]{1,60}", provider_id) is None
                or isinstance(provider_version, bool)
                or not isinstance(provider_version, int)
                or provider_version < 1
            ):
                raise ValueError("every predefined specialist must pin its Claude provider Agent ID and version")
            if child_config.get("multiagent") or child_config.get("native_research"):
                raise ValueError("predefined specialists cannot delegate or enable provider web research")
            existing = provider_roster.get(provider_id)
            if existing and existing["agent_version_id"] != version.id:
                raise ValueError("one provider Agent ID cannot map to multiple OS Agent versions")
            if any(
                value["name"] == version.name and value["agent_version_id"] != version.id
                for value in provider_roster.values()
            ):
                raise ValueError("predefined specialist names must be unique for event attribution")
            provider_roster[provider_id] = {
                "agent_id": agent.id, "agent_version_id": version.id, "name": version.name,
                "provider_agent_id": provider_id, "provider_agent_version": provider_version,
                "runtime_config": child_config,
            }
            resolved.append({"type": "agent", "id": provider_id, "version": provider_version})
        return {"type": "enabled", "predefined_agents": resolved, "inline_agents": {"type": "disabled"}}

    provider_config = {
        "type": "multiagent_20261001",
        "subagents": resolve_group("subagents"),
        "workflows": resolve_group("workflows"),
        "advisor": {"type": "enabled", "model": config["advisor_model"]} if config.get("advisor_model") else {"type": "disabled"},
    }
    return provider_config, provider_roster
