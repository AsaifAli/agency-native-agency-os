from app.voice_agent_policy import VoiceRequest, decide_voice_request


def request(**overrides):
    values = {
        "intent": "project_status",
        "action": "read_project_status",
        "audio_processing_consent": True,
        "recording_consent": False,
        "transcript_persistence_consent": False,
        "caller_verified": True,
        "contact_authorized": True,
        "verified_workspace_id": "ws-client-a",
        "requested_workspace_id": "ws-client-a",
        "human_requested": False,
    }
    values.update(overrides)
    return VoiceRequest(**values)


def test_private_project_status_requires_verified_contact_and_exact_workspace():
    assert decide_voice_request(request()).allowed is True
    assert decide_voice_request(request(caller_verified=False)).allowed is False
    assert decide_voice_request(request(contact_authorized=False)).allowed is False
    assert decide_voice_request(request(requested_workspace_id="ws-client-b")).allowed is False


def test_public_information_does_not_require_client_authentication():
    decision = decide_voice_request(request(
        intent="public_information", action="answer_public_information",
        caller_verified=False, contact_authorized=False,
        verified_workspace_id=None, requested_workspace_id=None,
    ))
    assert decision.allowed is True
    assert decision.data_scope == "public"


def test_sensitive_commitments_are_always_escalated():
    for intent in ("pricing", "contract", "refund", "payment", "scope_change",
                   "delivery_commitment", "security_incident", "production_change"):
        decision = decide_voice_request(request(intent=intent, action="read_project_status"))
        assert decision.allowed is False
        assert decision.escalate is True


def test_human_request_routes_to_human_without_private_data_access():
    decision = decide_voice_request(request(human_requested=True))
    assert decision.allowed is False
    assert decision.action == "human_transfer"
    assert decision.data_scope == "none"


def test_audio_processing_requires_explicit_consent_and_storage_is_off_by_default():
    decision = decide_voice_request(request(audio_processing_consent=False))
    assert decision.allowed is False
    assert decision.action == "consent_required"
    assert decision.recording_enabled is False
    assert decision.transcript_persistence_enabled is False


def test_recording_and_transcript_persistence_require_separate_opt_in():
    decision = decide_voice_request(request(
        recording_consent=True, transcript_persistence_consent=False,
    ))
    assert decision.allowed is True
    assert decision.recording_enabled is True
    assert decision.transcript_persistence_enabled is False


def test_unverified_support_intake_is_unlinked_and_does_not_expose_client_records():
    decision = decide_voice_request(request(
        intent="support_intake", action="create_support_request",
        caller_verified=False, contact_authorized=False,
        verified_workspace_id=None, requested_workspace_id="ws-client-a",
    ))
    assert decision.allowed is True
    assert decision.data_scope == "unlinked_intake"
