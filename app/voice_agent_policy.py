"""Backend voice-session policy decisions; no telephony or CRM side effects."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VoiceRequest:
    """Trusted policy inputs resolved by the OS, not raw caller/LLM claims."""
    intent: str
    action: str
    audio_processing_consent: bool = False
    recording_consent: bool = False
    transcript_persistence_consent: bool = False
    caller_verified: bool = False
    contact_authorized: bool = False
    verified_workspace_id: str | None = None
    requested_workspace_id: str | None = None
    human_requested: bool = False


@dataclass(frozen=True)
class VoiceDecision:
    allowed: bool
    escalate: bool
    action: str
    data_scope: str
    recording_enabled: bool
    transcript_persistence_enabled: bool
    reason: str


_PUBLIC_ACTIONS = {
    "public_information": "answer_public_information",
    "onboarding_information": "answer_onboarding_information",
}
_PRIVATE_ACTIONS = {
    "project_status": "read_project_status",
}
_REQUEST_ACTIONS = {
    "support_intake": "create_support_request",
    "meeting_request": "create_meeting_request",
    "callback_request": "create_callback_request",
}
_SENSITIVE_INTENTS = {
    "pricing", "contract", "refund", "payment", "scope_change",
    "delivery_commitment", "security_incident", "production_change",
    "data_deletion", "permission_change", "legal_request", "unknown",
}


def decide_voice_request(request: VoiceRequest) -> VoiceDecision:
    """Fail-closed authorization and consent decision for one voice turn.

    Callers must populate identity/workspace/consent fields from authenticated
    OS state and verified consent events. Never pass LLM-extracted claims as
    trusted booleans. This function grants no tool access; the Tool Gateway
    must independently authorize and scope every action.
    """
    recording = bool(request.audio_processing_consent and request.recording_consent)
    transcript = bool(
        request.audio_processing_consent and request.transcript_persistence_consent
    )

    if request.human_requested:
        return VoiceDecision(
            allowed=False, escalate=True, action="human_transfer", data_scope="none",
            recording_enabled=recording, transcript_persistence_enabled=transcript,
            reason="caller_requested_human",
        )

    if request.intent in _SENSITIVE_INTENTS:
        return VoiceDecision(
            allowed=False, escalate=True, action="human_escalation", data_scope="none",
            recording_enabled=recording, transcript_persistence_enabled=transcript,
            reason="sensitive_or_unsupported_request",
        )

    if not request.audio_processing_consent:
        return VoiceDecision(
            allowed=False, escalate=True, action="consent_required", data_scope="none",
            recording_enabled=False, transcript_persistence_enabled=False,
            reason="audio_processing_consent_required",
        )

    public_action = _PUBLIC_ACTIONS.get(request.intent)
    if public_action:
        if request.action != public_action:
            return _deny("action_not_allowed_for_intent", recording, transcript)
        return _allow(public_action, "public", recording, transcript, "public_information_allowed")

    private_action = _PRIVATE_ACTIONS.get(request.intent)
    if private_action:
        if request.action != private_action:
            return _deny("action_not_allowed_for_intent", recording, transcript)
        if not (
            request.caller_verified
            and request.contact_authorized
            and request.verified_workspace_id
            and request.requested_workspace_id == request.verified_workspace_id
        ):
            return _deny("verified_workspace_access_required", recording, transcript)
        return _allow(private_action, "verified_workspace", recording, transcript, "workspace_access_verified")

    request_action = _REQUEST_ACTIONS.get(request.intent)
    if request_action:
        if request.action != request_action:
            return _deny("action_not_allowed_for_intent", recording, transcript)
        if request.requested_workspace_id:
            if not (
                request.caller_verified
                and request.contact_authorized
                and request.verified_workspace_id == request.requested_workspace_id
            ):
                if request.intent != "support_intake":
                    return _deny("verified_workspace_access_required", recording, transcript)
                return _allow(request_action, "unlinked_intake", recording, transcript, "support_intake_without_private_workspace_link")
        if request.intent == "callback_request":
            return _allow(request_action, "contact_request_only", recording, transcript, "callback_request_does_not_authorize_outbound_dial")
        return _allow(request_action, "verified_workspace" if request.verified_workspace_id else "unlinked_intake", recording, transcript, "request_capture_allowed")

    return VoiceDecision(
        allowed=False, escalate=True, action="human_escalation", data_scope="none",
        recording_enabled=recording, transcript_persistence_enabled=transcript,
        reason="intent_not_allowlisted",
    )


def _allow(action: str, data_scope: str, recording: bool, transcript: bool, reason: str) -> VoiceDecision:
    return VoiceDecision(
        allowed=True, escalate=False, action=action, data_scope=data_scope,
        recording_enabled=recording, transcript_persistence_enabled=transcript,
        reason=reason,
    )


def _deny(reason: str, recording: bool, transcript: bool) -> VoiceDecision:
    return VoiceDecision(
        allowed=False, escalate=True, action="human_escalation", data_scope="none",
        recording_enabled=recording, transcript_persistence_enabled=transcript,
        reason=reason,
    )
