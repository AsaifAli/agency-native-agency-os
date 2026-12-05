"""Deterministic in-process receiver for the supported n8n event contract.

This fake exercises envelope validation and receiver idempotency without network
I/O. It stores only the minimized allowlisted envelope, never raw lead details.
"""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass

from app.integrations.n8n_webhook import build_minimized_envelope
from app.outbox_service import OutboxMessage


@dataclass(frozen=True)
class MockAutomationReceipt:
    provider: str
    event_id: str
    accepted: bool


class MockAutomationProvider:
    """Idempotent dummy receiver for the current versioned automation event."""

    name = "mock_automation"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._accepted: dict[str, tuple[str, MockAutomationReceipt, dict]] = {}

    def deliver(self, message: OutboxMessage) -> MockAutomationReceipt:
        envelope = build_minimized_envelope(message)
        key = envelope["idempotency_key"]
        canonical = json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        with self._lock:
            existing = self._accepted.get(key)
            if existing is not None:
                if existing[0] != fingerprint:
                    raise ValueError("Automation idempotency key was reused for a different event")
                return existing[1]
            receipt = MockAutomationReceipt(
                provider=self.name,
                event_id=envelope["event_id"],
                accepted=True,
            )
            # Retain only the minimized envelope, mirroring the receiver boundary.
            self._accepted[key] = (fingerprint, receipt, envelope)
            return receipt

    def received_events(self) -> tuple[dict, ...]:
        """Return shallow copies of minimized envelopes for deterministic assertions."""
        with self._lock:
            return tuple(dict(item[2]) for item in self._accepted.values())
