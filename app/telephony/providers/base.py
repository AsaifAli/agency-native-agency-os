"""Stable provider boundary; no vendor SDK is required by the OS domain layer."""
import hashlib
import json
import threading
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class CallRequest:
    call_id: str
    destination: str
    caller_id: str
    purpose: str
    callback_url: str


@dataclass(frozen=True)
class ProviderCallResult:
    provider: str
    provider_call_id: str
    accepted: bool


class TelephonyProvider(Protocol):
    def place_call(self, request: CallRequest) -> ProviderCallResult: ...


class ProviderNotConfigured(RuntimeError):
    """Raised when a live call is requested without an enabled provider."""


class UnconfiguredTelephonyProvider:
    """Safe default. It never places calls or simulates provider success."""
    name = "unconfigured"

    def place_call(self, request: CallRequest) -> ProviderCallResult:
        raise ProviderNotConfigured(
            "Telephony provider is not configured; no call was placed."
        )


class MockTelephonyProvider:
    """Idempotent in-memory call simulator. It never places a real call."""

    name = "mock_telephony"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._accepted: dict[str, tuple[str, ProviderCallResult]] = {}

    @staticmethod
    def _fingerprint(request: CallRequest) -> str:
        payload = {
            "call_id": request.call_id,
            "destination": request.destination,
            "caller_id": request.caller_id,
            "purpose": request.purpose,
            "callback_url": request.callback_url,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def place_call(self, request: CallRequest) -> ProviderCallResult:
        if not isinstance(request, CallRequest):
            raise ValueError("Mock telephony provider requires a CallRequest")
        if not isinstance(request.call_id, str) or not request.call_id.strip():
            raise ValueError("Call ID is required for mock idempotency")
        fingerprint = self._fingerprint(request)
        with self._lock:
            existing = self._accepted.get(request.call_id)
            if existing is not None:
                if existing[0] != fingerprint:
                    raise ValueError("Call ID was reused for a different call")
                return existing[1]
            digest = hashlib.sha256(request.call_id.encode("utf-8")).hexdigest()[:24]
            result = ProviderCallResult(
                provider=self.name,
                provider_call_id=f"mock-call-{digest}",
                accepted=True,
            )
            self._accepted[request.call_id] = (fingerprint, result)
            return result
