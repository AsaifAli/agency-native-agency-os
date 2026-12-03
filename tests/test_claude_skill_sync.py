import json

import httpx
import pytest

from scripts.sync_claude_skills import SkillSyncError, sync_skill, sync_skills


def test_sync_creates_skill_and_persists_provider_mapping(tmp_path):
    mapping = tmp_path / "private" / "skills.json"
    seen = []

    def handler(request):
        seen.append(request)
        assert request.method == "POST"
        assert request.url.path == "/v1/skills"
        assert b"claude-runtime-engineering" in request.content
        return httpx.Response(200, json={
            "id": "skill_01AbCdEfGhIjKlMnOpQrStUv",
            "latest_version_id": "skver_01AbCdEfGhIjKlMnOpQrStUv",
        })

    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        result = sync_skill(client, mapping, "claude-runtime-engineering")
    stored = json.loads(mapping.read_text())
    assert result["status"] == "created"
    assert stored["skills"]["claude-runtime-engineering"]["status"] == "ready"
    assert mapping.stat().st_mode & 0o777 == 0o600
    assert len(seen) == 1


def test_sync_is_idempotent_for_unchanged_skill(tmp_path):
    mapping = tmp_path / "skills.json"

    calls = []

    def handler(request):
        calls.append(request)
        assert request.method == "POST"
        assert request.url.path == "/v1/skills"
        return httpx.Response(200, json={
            "id": "skill_01AbCdEfGhIjKlMnOpQrStUv",
            "latest_version_id": "skver_01AbCdEfGhIjKlMnOpQrStUv",
        })

    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        first = sync_skill(client, mapping, "claude-runtime-engineering")
        second = sync_skill(client, mapping, "claude-runtime-engineering")
    assert first["status"] == "created"
    assert second["status"] == "unchanged"
    assert len(calls) == 1


def test_sync_refuses_to_repeat_an_ambiguous_provider_write(tmp_path):
    mapping = tmp_path / "skills.json"

    def handler(_request):
        raise httpx.ReadTimeout("ambiguous response")

    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SkillSyncError):
            sync_skill(client, mapping, "claude-runtime-engineering")
        with pytest.raises(SkillSyncError, match="reconcile"):
            sync_skill(client, mapping, "claude-runtime-engineering")


def test_sync_creates_new_version_for_changed_skill(tmp_path):
    mapping = tmp_path / "skills.json"
    mapping.write_text(json.dumps({
        "schema_version": 1,
        "skills": {
            "claude-runtime-engineering": {
                "status": "ready",
                "skill_id": "skill_01AbCdEfGhIjKlMnOpQrStUv",
                "version_id": "skver_01AbCdEfGhIjKlMnOpQrStUv",
                "content_sha256": "0" * 64,
            }
        },
    }))

    def handler(request):
        assert request.url.path == "/v1/skills/skill_01AbCdEfGhIjKlMnOpQrStUv/versions"
        return httpx.Response(200, json={
            "id": "skver_01BcDeFgHiJkLmNoPqRsTuVw",
            "skill_id": "skill_01AbCdEfGhIjKlMnOpQrStUv",
        })

    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        result = sync_skill(client, mapping, "claude-runtime-engineering")
    assert result["status"] == "versioned"
    assert result["version_id"] == "skver_01BcDeFgHiJkLmNoPqRsTuVw"


def test_sync_requires_unique_bounded_skill_selection(tmp_path):
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
        with pytest.raises(SkillSyncError, match="1 and 20"):
            sync_skills(client, tmp_path / "skills.json", ["same", "same"])



def test_sync_accepts_provider_numeric_skill_version_id(tmp_path):
    mapping = tmp_path / "skills.json"
    def handler(_request):
        return httpx.Response(200, json={
            "id": "skill_01AbCdEfGhIjKlMnOpQrStUv",
            "latest_version_id": "2",
        })
    with httpx.Client(base_url="https://api.anthropic.com", transport=httpx.MockTransport(handler)) as client:
        result = sync_skill(client, mapping, "claude-runtime-engineering")
    assert result["version_id"] == "2"
