"""Founder-invoked, journaled sync of reviewed OS Skills to Claude's Skills API.

No network calls occur on import. Ambiguous provider writes are journaled and
require manual reconciliation rather than being retried automatically.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx

from app.skills_registry import get_skill


class SkillSyncError(RuntimeError):
    """A skill upload/update failed or needs manual provider reconciliation."""


def _load_mapping(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise SkillSyncError("Skill mapping path must not be a symbolic link.")
    if not path.exists():
        return {"schema_version": 1, "skills": {}}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SkillSyncError("Skill mapping file is unreadable or invalid.") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("skills"), dict):
        raise SkillSyncError("Skill mapping file has an unsupported schema.")
    return value


def _save_mapping(path: Path, mapping: dict[str, Any]) -> None:
    if path.is_symlink():
        raise SkillSyncError("Skill mapping path must not be a symbolic link.")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    payload = json.dumps(mapping, sort_keys=True, indent=2) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=".claude-skills-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _skill_archive(name: str, content: str) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{name}/SKILL.md", content)
    payload = buffer.getvalue()
    if len(payload) > 30 * 1024 * 1024:
        raise SkillSyncError("Skill bundle exceeds Anthropic's 30 MB upload limit.")
    return payload


def _provider_write(
    client: httpx.Client,
    *,
    method: str,
    path: str,
    name: str,
    archive: bytes,
) -> dict[str, Any]:
    try:
        response = client.request(
            method,
            path,
            **({"data": {"display_name": name}} if path == "/v1/skills" else {}),
            files={"files[]": (f"{name}.zip", archive, "application/zip")},
        )
    except httpx.HTTPError as exc:
        raise SkillSyncError("Anthropic Skills API transport outcome is ambiguous; reconcile provider state.") from exc
    if response.status_code < 200 or response.status_code >= 300:
        raise SkillSyncError(f"Anthropic Skills API returned HTTP {response.status_code}.")
    try:
        result = response.json()
    except ValueError as exc:
        raise SkillSyncError("Anthropic Skills API returned an invalid response; reconcile provider state.") from exc
    if not isinstance(result, dict):
        raise SkillSyncError("Anthropic Skills API returned an invalid object; reconcile provider state.")
    return result


def sync_skill(
    client: httpx.Client,
    mapping_path: Path,
    skill_name: str,
) -> dict[str, str]:
    """Create or version one reviewed skill; never blindly replay an ambiguous write."""
    skill = get_skill(skill_name)
    if skill["review_status"] != "reviewed" or skill["allowed_tools"] or set(skill["allowed_data_classes"]) - {"public", "synthetic"}:
        raise SkillSyncError("Only reviewed public/synthetic skills without tool grants may be uploaded.")
    mapping = _load_mapping(mapping_path)
    entries = mapping["skills"]
    current = entries.get(skill_name)
    if current is not None:
        if not isinstance(current, dict):
            raise SkillSyncError("Skill mapping entry is invalid.")
        if current.get("status") in {"create_pending", "version_pending", "manual_review"}:
            raise SkillSyncError("A previous provider write is ambiguous; reconcile it before retrying.")
        if current.get("content_sha256") == skill["content_sha256"] and current.get("status") == "ready":
            return {
                "name": skill_name,
                "skill_id": current["skill_id"],
                "version_id": current["version_id"],
                "content_sha256": current["content_sha256"],
                "status": "unchanged",
            }
        skill_id = current.get("skill_id")
        if not isinstance(skill_id, str) or not skill_id.startswith("skill_"):
            raise SkillSyncError("Existing provider skill mapping is missing a valid skill ID.")
        operation = "version_pending"
        endpoint = f"/v1/skills/{skill_id}/versions"
        method = "POST"
    else:
        skill_id = ""
        operation = "create_pending"
        endpoint = "/v1/skills"
        method = "POST"

    archive = _skill_archive(skill_name, skill["content"])
    entries[skill_name] = {
        "status": operation,
        "skill_id": skill_id or None,
        "content_sha256": skill["content_sha256"],
        "operation_started_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_mapping(mapping_path, mapping)
    try:
        result = _provider_write(
            client, method=method, path=endpoint, name=skill_name, archive=archive,
        )
    except SkillSyncError as exc:
        # A provider 4xx rejection is definitive; transport/5xx/malformed
        # responses are ambiguous and stay journaled for manual reconciliation.
        status_code = None
        message = str(exc)
        if "HTTP " in message:
            try:
                status_code = int(message.rsplit("HTTP ", 1)[1].rstrip("."))
            except ValueError:
                status_code = None
        if status_code is not None and 400 <= status_code < 500 and status_code != 429:
            entries.pop(skill_name, None) if current is None else entries.__setitem__(skill_name, current)
            _save_mapping(mapping_path, mapping)
        else:
            entries[skill_name]["status"] = "manual_review"
            _save_mapping(mapping_path, mapping)
        raise

    if current is None:
        returned_id = result.get("id")
        version_id = result.get("latest_version_id")
    else:
        returned_id = result.get("skill_id", skill_id)
        version_id = result.get("id")
    if (
        not isinstance(returned_id, str) or re.fullmatch(r"skill_[A-Za-z0-9_-]{1,60}", returned_id) is None
        or not isinstance(version_id, str) or re.fullmatch(r"[A-Za-z0-9._-]{1,64}", version_id) is None
    ):
        entries[skill_name]["status"] = "manual_review"
        _save_mapping(mapping_path, mapping)
        raise SkillSyncError("Provider write succeeded without a reconcilable skill/version ID.")

    entries[skill_name] = {
        "status": "ready",
        "skill_id": returned_id,
        "version_id": version_id,
        "content_sha256": skill["content_sha256"],
        "synced_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_mapping(mapping_path, mapping)
    return {
        "name": skill_name,
        "skill_id": returned_id,
        "version_id": version_id,
        "content_sha256": skill["content_sha256"],
        "status": "created" if current is None else "versioned",
    }


def sync_skills(
    client: httpx.Client,
    mapping_path: Path,
    skill_names: list[str],
) -> list[dict[str, str]]:
    if not skill_names or len(skill_names) > 20 or len(skill_names) != len(set(skill_names)):
        raise SkillSyncError("Select between 1 and 20 unique skill names.")
    return [sync_skill(client, mapping_path, name) for name in skill_names]


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync reviewed Agency OS Skills to Claude.")
    parser.add_argument("--skills", required=True, help="Comma-separated reviewed skill catalog names.")
    parser.add_argument(
        "--mapping-file",
        default=str(Path.home() / ".config" / "agency-os" / "claude-skills.json"),
        help="Private local mapping file (defaults outside the repository).",
    )
    parser.add_argument("--apply", action="store_true", help="Actually upload/version skills; without this flag, only validate.")
    args = parser.parse_args()
    names = [value.strip() for value in args.skills.split(",") if value.strip()]
    if not names or len(names) > 20 or len(names) != len(set(names)):
        parser.error("--skills must contain 1 to 20 unique catalog names.")
    if not args.apply:
        for name in names:
            skill = get_skill(name)
            print(f"validated {name} sha256={skill['content_sha256']}")
        print("Dry run only. Pass --apply to contact the Anthropic Skills API.")
        return 0
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        parser.error("ANTHROPIC_API_KEY is required with --apply.")
    from app.config import settings

    headers = {
        "x-api-key": api_key,
        "anthropic-version": settings.anthropic_api_version,
    }
    with httpx.Client(
        base_url=settings.anthropic_api_base_url.rstrip("/"),
        headers=headers,
        timeout=settings.anthropic_request_timeout_seconds,
    ) as client:
        results = sync_skills(client, Path(args.mapping_file).expanduser(), names)
    for result in results:
        print(f"{result['status']}: {result['name']} -> {result['skill_id']} ({result['version_id']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
