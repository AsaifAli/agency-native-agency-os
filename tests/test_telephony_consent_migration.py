from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_recording_consent_migration_preserves_declines_and_pending_states():
    migration = (
        ROOT / "migrations/versions/a0b1c2d3e4f5_telephony_recording_consent_evidence.py"
    ).read_text(encoding="utf-8")

    assert "WHERE recording_consent = 'granted'" in migration
    assert "recording_consent IN ('not_requested','pending','granted','declined','withdrawn')" in migration
    assert "recording_consent IN ('not_requested','pending','declined')" in migration


def test_call_model_preserves_legacy_non_grant_consent_states():
    model = (ROOT / "app/telephony/models.py").read_text(encoding="utf-8")

    assert "recording_consent IN ('not_requested','pending','granted','declined','withdrawn')" in model
