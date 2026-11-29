from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_recording_consent_migration_preserves_historical_status_without_trusting_it():
    migration = (
        ROOT / "migrations/versions/aa2b3c4d5e6f_telephony_recording_consent_evidence.py"
    ).read_text(encoding="utf-8")

    # Existing consent statuses are not rewritten during migration. Legacy
    # grants remain visible but cannot authorize transcript access without evidence.
    assert "UPDATE call_sessions" not in migration
    assert "enforce_call_recording_consent_evidence" in migration
    assert "CREATE TRIGGER trg_call_recording_consent_evidence" in migration
    assert "recording_consent IN ('not_requested','pending','granted','declined','withdrawn')" in migration


def test_call_model_allows_legacy_status_but_requires_evidence_fields_to_be_consistent():
    model = (ROOT / "app/telephony/models.py").read_text(encoding="utf-8")

    assert "recording_consent IN ('not_requested','pending','granted','declined','withdrawn')" in model
    assert "recording_consent_source IS NULL" in model
    assert "recording_consent_recorded_by IS NULL" in model
