"""Coordinator for the isolated audit-checkpoint worker.

The coordinator accepts a database capability client and independently trusted
signing, verification, key-registry and immutable-store adapters. It has no
default provider and is not started by the tenant worker process.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime
from threading import Event, Thread
from typing import Callable, Mapping, Protocol

from app.audit_checkpoints import (
    CheckpointPayload,
    CheckpointSigner,
    CheckpointSignatureVerifier,
    CheckpointKeyRegistry,
    ImmutableCheckpointStore,
    sign_and_persist_checkpoint,
)

logger = logging.getLogger(__name__)

BASE_RETRY_SECONDS = 15
MAX_RETRY_SECONDS = 3600
SUPPORTED_CHAIN_SERIALIZATION_VERSION = 1


class CheckpointLeaseLost(RuntimeError):
    """The database rejected renewal or completion for the current lease."""


class CheckpointChainInvalid(ValueError):
    """The database snapshot did not verify the complete local audit chain."""


class CheckpointSnapshotScopeMismatch(ValueError):
    """The snapshot belongs to a different organization or request scope."""


class CheckpointSerializationUnsupported(ValueError):
    """The snapshot uses an unsupported audit-chain serialization version."""


class CheckpointSnapshotInconsistent(ValueError):
    """The returned checkpoint prefix does not equal the verified latest head."""


class CheckpointDatabase(Protocol):
    """Dedicated-role RPC boundary; implementations must use short transactions."""

    def claim(
        self, *, worker_id: str, token_hash: bytes, lease_seconds: int
    ) -> Mapping | None: ...

    def renew(self, claim: Mapping, *, lease_seconds: int) -> bool: ...

    def verify_snapshot(self, claim: Mapping) -> Mapping: ...

    def complete(self, claim: Mapping) -> bool: ...

    def fail(
        self,
        claim: Mapping,
        *,
        error_code: str,
        base_retry_seconds: int,
        max_retry_seconds: int,
    ) -> str | None: ...



class CheckpointLeaseHeartbeat:
    """Renew one checkpoint capability from a separate database transaction."""

    def __init__(
        self,
        database: CheckpointDatabase,
        claim: Mapping,
        *,
        lease_seconds: int,
        interval_seconds: float,
    ) -> None:
        if not 15 <= lease_seconds <= 300:
            raise ValueError("checkpoint lease must be between 15 and 300 seconds")
        if not 1 <= interval_seconds <= lease_seconds / 2:
            raise ValueError(
                "heartbeat interval must be at least 1s and at most half the lease"
            )
        self.database = database
        self.claim = claim
        self.lease_seconds = lease_seconds
        self.interval_seconds = interval_seconds
        self._stop = Event()
        self._thread: Thread | None = None
        self._error: Exception | None = None

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("checkpoint heartbeat has already been started")
        self._thread = Thread(
            target=self._run,
            name="audit-checkpoint-lease-heartbeat",
            daemon=True,
        )
        self._thread.start()

    def renew_once(self) -> bool:
        """Perform one renewal; exposed for deterministic lease-boundary tests."""
        try:
            if self.database.renew(
                self.claim, lease_seconds=self.lease_seconds
            ) is not True:
                raise CheckpointLeaseLost(
                    "audit checkpoint lease renewal was rejected"
                )
            return True
        except Exception as exc:
            self._error = exc
            self._stop.set()
            return False

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            if not self.renew_once():
                return

    def assert_healthy(self) -> None:
        if self._error is not None:
            raise CheckpointLeaseLost(
                "audit checkpoint lease heartbeat failed"
            ) from self._error

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(5.0, self.interval_seconds))
            if self._thread.is_alive():
                raise RuntimeError("audit checkpoint heartbeat did not stop cleanly")


def _required_claim_value(claim: Mapping, key: str):
    if key not in claim:
        raise ValueError(f"checkpoint claim is missing {key}")
    return claim[key]


def _validate_claim(claim: Mapping, *, worker_id: str) -> None:
    if not isinstance(claim, Mapping):
        raise ValueError("checkpoint claim is invalid")

    event_id = _required_claim_value(claim, "event_id")
    organization_id = _required_claim_value(claim, "org_id")
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("checkpoint claim event ID is invalid")
    if not isinstance(organization_id, str) or not organization_id.strip():
        raise ValueError("checkpoint claim organization is invalid")
    if _required_claim_value(claim, "worker_id") != worker_id:
        raise ValueError("checkpoint claim worker scope mismatch")

    sequence = _required_claim_value(claim, "chain_sequence")
    generation = _required_claim_value(claim, "lease_generation")
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
        raise ValueError("checkpoint claim sequence is invalid")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise ValueError("checkpoint claim lease generation is invalid")


def _snapshot_hash(value: object, *, field_name: str) -> bytes:
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise ValueError(f"checkpoint snapshot {field_name} is invalid")
    result = bytes(value)
    if len(result) != 32:
        raise ValueError(f"checkpoint snapshot {field_name} must be 32 bytes")
    return result


def _validate_snapshot(
    claim: Mapping,
    snapshot: Mapping,
    *,
    signing_key_id: str,
    signature_algorithm: str,
) -> CheckpointPayload:
    if not isinstance(snapshot, Mapping):
        raise ValueError("checkpoint snapshot response is invalid")
    if snapshot.get("chain_valid") is not True:
        raise CheckpointChainInvalid(
            "local audit chain is invalid; checkpoint production refused"
        )
    if snapshot.get("org_id") != claim["org_id"]:
        raise CheckpointSnapshotScopeMismatch(
            "checkpoint snapshot organization scope mismatch"
        )

    requested_sequence = claim["chain_sequence"]
    checkpoint_sequence = snapshot.get("checkpoint_sequence")
    head_sequence = snapshot.get("head_sequence")
    for field_name, value in (
        ("checkpoint_sequence", checkpoint_sequence),
        ("head_sequence", head_sequence),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"checkpoint snapshot {field_name} is invalid")

    # The capability request can become stale while it waits in the outbox.
    # The SECURITY DEFINER snapshot RPC deliberately coalesces it to the latest
    # verified chain head. Sign that returned head, never the original request.
    if (
        checkpoint_sequence < requested_sequence
        or head_sequence != checkpoint_sequence
    ):
        raise CheckpointSnapshotInconsistent(
            "checkpoint snapshot must identify the latest verified head"
        )

    checkpoint_hash = _snapshot_hash(
        snapshot.get("checkpoint_hash"), field_name="prefix hash"
    )
    head_hash = _snapshot_hash(snapshot.get("head_hash"), field_name="head hash")
    if checkpoint_hash != head_hash:
        raise CheckpointSnapshotInconsistent(
            "checkpoint snapshot prefix hash must equal the latest verified head"
        )

    serialization_version = snapshot.get("serialization_version")
    if (
        isinstance(serialization_version, bool)
        or not isinstance(serialization_version, int)
        or serialization_version != SUPPORTED_CHAIN_SERIALIZATION_VERSION
    ):
        raise CheckpointSerializationUnsupported(
            "checkpoint snapshot serialization version is unsupported"
        )

    created_at = snapshot.get("event_created_at") or claim.get("event_created_at")
    if (
        not isinstance(created_at, datetime)
        or created_at.tzinfo is None
        or created_at.utcoffset() is None
    ):
        raise ValueError(
            "checkpoint snapshot creation timestamp must be timezone-aware"
        )

    if not isinstance(signing_key_id, str) or not signing_key_id.strip():
        raise ValueError("checkpoint signing key ID is required")
    if not isinstance(signature_algorithm, str) or not signature_algorithm.strip():
        raise ValueError("checkpoint signature algorithm is required")

    return CheckpointPayload(
        checkpoint_format_version=1,
        organization_id=claim["org_id"],
        chain_sequence=checkpoint_sequence,
        chain_head_hash=checkpoint_hash.hex(),
        chain_serialization_version=serialization_version,
        checkpoint_created_at=created_at,
        signing_key_id=signing_key_id,
        signature_algorithm=signature_algorithm,
    )


def _safe_error_code(exc: Exception) -> str:
    name = type(exc).__name__
    safe = "".join(
        character for character in name if character.isalnum() or character in "_.-"
    )
    return safe[:80] or "CheckpointProcessingError"


def process_one_audit_checkpoint(
    *,
    database: CheckpointDatabase,
    worker_id: str,
    signer: CheckpointSigner,
    verifier: CheckpointSignatureVerifier,
    key_registry: CheckpointKeyRegistry,
    store: ImmutableCheckpointStore,
    signing_key_id: str,
    signature_algorithm: str,
    lease_seconds: int = 120,
    heartbeat_interval_seconds: float = 30,
    token_factory: Callable[[int], bytes] = secrets.token_bytes,
) -> dict | None:
    """Process at most one checkpoint request; None means the queue was idle.

    Database RPC implementations must commit claim/renew/read/complete/fail in
    separate short transactions. Provider calls are therefore never made while
    a PostgreSQL transaction is open.
    """
    if (
        not isinstance(worker_id, str)
        or not worker_id.strip()
        or len(worker_id) > 160
    ):
        raise ValueError("worker_id must contain 1 to 160 characters")
    if not 15 <= lease_seconds <= 300:
        raise ValueError("lease_seconds must be between 15 and 300")
    if not 1 <= heartbeat_interval_seconds <= lease_seconds / 2:
        raise ValueError(
            "heartbeat interval must be at least 1s and at most half the lease"
        )

    raw_token = token_factory(32)
    if not isinstance(raw_token, bytes) or len(raw_token) != 32:
        raise ValueError("checkpoint token factory must return exactly 32 bytes")
    token_hash = hashlib.sha256(raw_token).digest()
    claim = database.claim(
        worker_id=worker_id,
        token_hash=token_hash,
        lease_seconds=lease_seconds,
    )
    if claim is None:
        return None

    # The raw capability is intentionally never added to the claim object,
    # persisted, logged, or passed to a provider.
    claim = dict(claim)
    claim["worker_id"] = worker_id
    claim["token_hash"] = token_hash
    _validate_claim(claim, worker_id=worker_id)

    heartbeat = CheckpointLeaseHeartbeat(
        database,
        claim,
        lease_seconds=lease_seconds,
        interval_seconds=heartbeat_interval_seconds,
    )
    heartbeat.start()
    try:
        snapshot = database.verify_snapshot(claim)
        heartbeat.assert_healthy()
        payload = _validate_snapshot(
            claim,
            snapshot,
            signing_key_id=signing_key_id,
            signature_algorithm=signature_algorithm,
        )

        # Signing and immutable storage are external calls. The database adapter
        # must have closed the stable snapshot transaction before returning.
        record, persistence = sign_and_persist_checkpoint(
            payload,
            signer=signer,
            verifier=verifier,
            key_registry=key_registry,
            store=store,
        )
        heartbeat.assert_healthy()
        heartbeat.stop()

        completed = database.complete(claim)
        if completed is not True:
            raise CheckpointLeaseLost(
                "audit checkpoint completion was rejected by its lease fence"
            )

        return {
            "status": "completed",
            "organization_id": payload.organization_id,
            "chain_sequence": payload.chain_sequence,
            "checkpoint_id": record.checkpoint_id,
            "persistence": persistence,
        }
    except CheckpointLeaseLost:
        raise
    except Exception as exc:
        # Do not attempt to mutate a lease that the heartbeat has already lost.
        try:
            heartbeat.assert_healthy()
            database.fail(
                claim,
                error_code=_safe_error_code(exc),
                base_retry_seconds=BASE_RETRY_SECONDS,
                max_retry_seconds=MAX_RETRY_SECONDS,
            )
        except CheckpointLeaseLost:
            logger.warning("Checkpoint lease lost before failure could be recorded")
        except Exception:
            logger.exception("Could not persist checkpoint failure transition")
        raise
    finally:
        heartbeat.stop()


def run_checkpoint_worker(
    *,
    database: CheckpointDatabase,
    worker_id: str,
    signer: CheckpointSigner,
    verifier: CheckpointSignatureVerifier,
    key_registry: CheckpointKeyRegistry,
    store: ImmutableCheckpointStore,
    signing_key_id: str,
    signature_algorithm: str,
    stop_event: Event,
    lease_seconds: int = 120,
    poll_interval_seconds: float = 2.0,
    batch_size: int = 5,
) -> int:
    """Run the isolated checkpoint queue with bounded batches and graceful stop.

    This loop is intentionally not wired into the tenant worker. A separate
    process must construct the database adapter from its dedicated login and
    supply reviewed signer, verifier, key-registry and immutable-store adapters.
    """
    if not 0.1 <= poll_interval_seconds <= 60:
        raise ValueError("poll_interval_seconds must be between 0.1 and 60")
    if not 1 <= batch_size <= 10:
        raise ValueError("batch_size must be between 1 and 10")
    if not 15 <= lease_seconds <= 300:
        raise ValueError("lease_seconds must be between 15 and 300")

    processed = 0
    heartbeat_interval = min(30.0, lease_seconds / 3)
    while not stop_event.is_set():
        should_wait = False
        for _ in range(batch_size):
            if stop_event.is_set():
                break
            try:
                result = process_one_audit_checkpoint(
                    database=database,
                    worker_id=worker_id,
                    signer=signer,
                    verifier=verifier,
                    key_registry=key_registry,
                    store=store,
                    signing_key_id=signing_key_id,
                    signature_algorithm=signature_algorithm,
                    lease_seconds=lease_seconds,
                    heartbeat_interval_seconds=heartbeat_interval,
                )
            except Exception as exc:
                # Provider/database exception messages may contain request data.
                # Log only the exception type; the durable failure RPC stores a
                # bounded code without payloads, credentials or stack contents.
                logger.error(
                    "Audit checkpoint attempt failed; error_type=%s",
                    type(exc).__name__,
                )
                should_wait = True
                break

            if result is None:
                should_wait = True
                break
            processed += 1

        if should_wait and not stop_event.is_set():
            stop_event.wait(poll_interval_seconds)

    return processed



def run_audit_checkpoint_worker(
    *,
    stop_event: Event,
    worker_id: str,
    database: CheckpointDatabase,
    signer: CheckpointSigner,
    verifier: CheckpointSignatureVerifier,
    key_registry: CheckpointKeyRegistry,
    store: ImmutableCheckpointStore,
    signing_key_id: str,
    signature_algorithm: str,
    poll_interval_seconds: float = 5.0,
    lease_seconds: int = 120,
    heartbeat_interval_seconds: float = 30.0,
) -> None:
    """Run the isolated consumer loop with injected, reviewed provider adapters.

    This loop is deliberately not registered in the ordinary tenant worker.
    Deployment must start it as a separate process with the checkpoint-only
    database login and explicitly configured signer, key registry and store.
    """
    if not 0.1 <= poll_interval_seconds <= 60:
        raise ValueError("poll_interval_seconds must be between 0.1 and 60")

    while not stop_event.is_set():
        try:
            result = process_one_audit_checkpoint(
                database=database,
                worker_id=worker_id,
                signer=signer,
                verifier=verifier,
                key_registry=key_registry,
                store=store,
                signing_key_id=signing_key_id,
                signature_algorithm=signature_algorithm,
                lease_seconds=lease_seconds,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
            )
        except CheckpointLeaseLost:
            logger.warning("Audit checkpoint lease lost; waiting before next claim")
            stop_event.wait(poll_interval_seconds)
        except Exception as exc:
            # Provider exception text can contain URLs, request fragments or
            # other sensitive material. Log only the exception class.
            logger.error(
                "Audit checkpoint processing failed (%s); retrying after poll interval",
                type(exc).__name__,
            )
            stop_event.wait(poll_interval_seconds)
        else:
            if result is None:
                stop_event.wait(poll_interval_seconds)
