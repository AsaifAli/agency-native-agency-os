import json
from pathlib import Path


def test_project_plugins_are_curated_from_official_anthropic_marketplaces():
    settings_path = Path(__file__).parents[1] / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))

    marketplaces = settings["extraKnownMarketplaces"]
    assert set(marketplaces) == {"claude-plugins-official", "anthropic-agent-skills"}
    assert marketplaces["claude-plugins-official"]["source"] == {
        "source": "github", "repo": "anthropics/claude-plugins-official",
        "ref": "e599fbcef8b361848e833ec5e3f5de10f450dac7",
    }
    assert marketplaces["anthropic-agent-skills"]["source"] == {
        "source": "github", "repo": "anthropics/skills",
        "ref": "6e83444ffacecd38b93d1be8381967de84a427f6",
    }
    assert all(item["autoUpdate"] is False for item in marketplaces.values())

    enabled = settings["enabledPlugins"]
    assert set(enabled) == {
        "agent-sdk-dev@claude-plugins-official",
        "feature-dev@claude-plugins-official",
        "frontend-design@claude-plugins-official",
        "security-guidance@claude-plugins-official",
        "document-skills@anthropic-agent-skills",
        "claude-api@anthropic-agent-skills",
    }
    assert all(value is True for key, value in enabled.items() if "security-guidance" not in key)
    assert enabled["security-guidance@claude-plugins-official"] is False


def test_project_plugins_do_not_enable_pr_or_external_integration_automation():
    settings_path = Path(__file__).parents[1] / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    enabled = settings["enabledPlugins"]

    assert not any("commit-commands" in key or "pr-review" in key for key in enabled)
    assert not any(key.startswith(("github@", "slack@", "linear@")) for key in enabled)
