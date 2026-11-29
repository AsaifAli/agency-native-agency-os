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

from sqlalchemy import text
from sqlalchemy.engine import Engine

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



class PostgresCheckpointDatabase:
    """SQLAlchemy adapter for the dedicated, non-inheriting checkpoint login."""

    def __init__(self, engine: Engine) -> None:
        if engine.dialect.name != "postgresql":
            raise RuntimeError("audit checkpoint worker requires PostgreSQL")
        self.engine = engine

    @staticmethod
    def _capability_params(claim: Mapping) -> dict:
        return {
            "event_id": claim["event_id"],
            "token_hash": claim["token_hash"],
            "worker_id": claim["worker_id"],
            "generation": claim["lease_generation"],
        }

    def claim(self, *, worker_id: str, token_hash: bytes, lease_seconds: int) -> Mapping | None:
        with self.engine.begin() as connection:
            row = connection.execute(text("""
                SELECT *
                  FROM agency_os_checkpoint.claim_audit_checkpoint(
                      :worker_id, :token_hash, :lease_seconds
                  )
            """), {
                "worker_id": worker_id,
                "token_hash": token_hash,
                "lease_seconds": lease_seconds,
            }).mappings().one_or_none()
            if row is None:
                return None
            claim = dict(row)
            claim.update({"worker_id": worker_id, "token_hash": token_hash})
            return claim

    def renew(self, claim: Mapping, *, lease_seconds: int) -> bool:
        with self.engine.begin() as connection:
            return connection.execute(text("""
                SELECT agency_os_checkpoint.renew_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation, :lease_seconds
                )
            """), {
                **self._capability_params(claim),
                "lease_seconds": lease_seconds,
            }).scalar_one() is True

    def verify_snapshot(self, claim: Mapping) -> Mapping:
        # The verification RPC requires a stable snapshot and locks the exact
        # event/capability pair. Provider calls happen only after this closes.
        with self.engine.connect() as raw_connection:
            connection = raw_connection.execution_options(
                isolation_level="REPEATABLE READ",
            )
            with connection.begin():
                row = connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.verify_audit_checkpoint_snapshot(
                          :event_id, :token_hash, :worker_id, :generation
                      )
                """), self._capability_params(claim)).mappings().one_or_none()
                if row is None:
                    raise CheckpointLeaseLost(
                        "checkpoint snapshot verification capability was rejected"
                    )
                return dict(row)

    def complete(self, claim: Mapping) -> bool:
        with self.engine.begin() as connection:
            return connection.execute(text("""
                SELECT agency_os_checkpoint.complete_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation
                )
            """), self._capability_params(claim)).scalar_one() is True

    def fail(
        self,
        claim: Mapping,
        *,
        error_code: str,
        base_retry_seconds: int,
        max_retry_seconds: int,
    ) -> str | None:
        with self.engine.begin() as connection:
            return connection.execute(text("""
                SELECT agency_os_checkpoint.fail_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation,
                    :error_code, :base_retry_seconds, :max_retry_seconds
                )
            """), {
                **self._capability_params(claim),
                "error_code": error_code,
                "base_retry_seconds": base_retry_seconds,
                "max_retry_seconds": max_retry_seconds,
            }).scalar_one_or_none()


def verify_checkpoint_worker_database_role(engine: Engine) -> None:
    """Fail closed unless this engine is the isolated checkpoint login."""
    if engine.dialect.name != "postgresql":
        raise RuntimeError("checkpoint role verification requires PostgreSQL")
    with engine.connect() as connection:
        role = connection.execute(text("""
            SELECT session_user, current_user, role.rolcanlogin,
                   role.rolsuper, role.rolcreatedb, role.rolcreaterole,
                   role.rolinherit, role.rolbypassrls,
                   pg_catalog.pg_has_role(session_user, 'agency_os_app', 'MEMBER') AS app_member,
                   pg_catalog.pg_has_role(session_user, 'agency_os_worker', 'MEMBER') AS worker_member,
                   pg_catalog.pg_has_role(session_user, 'agency_os_migrator', 'MEMBER') AS migrator_member
              FROM pg_catalog.pg_roles AS role
             WHERE role.rolname = session_user
        """)).mappings().one_or_none()
        if (
            role is None
            or role["session_user"] != "agency_os_checkpoint_worker"
            or role["current_user"] != "agency_os_checkpoint_worker"
            or role["rolcanlogin"] is not True
            or any(role[key] for key in (
                "rolsuper", "rolcreatedb", "rolcreaterole", "rolinherit",
                "rolbypassrls", "app_member", "worker_member", "migrator_member",
            ))
        ):
            raise RuntimeError("database connection is not the isolated checkpoint worker role")

        schemas = connection.execute(text("""
            SELECT
                pg_catalog.has_schema_privilege(session_user, 'public', 'USAGE') AS public_usage,
                pg_catalog.has_schema_privilege(session_user, 'agency_os_private', 'USAGE') AS private_usage,
                pg_catalog.has_schema_privilege(session_user, 'agency_os_checkpoint', 'USAGE') AS checkpoint_usage
        """)).mappings().one()
        if schemas["public_usage"] or schemas["private_usage"] or not schemas["checkpoint_usage"]:
            raise RuntimeError("checkpoint worker schema privileges do not match the least-privilege contract")

        functions = set(connection.execute(text("""
            SELECT procedure.proname
              FROM pg_catalog.pg_proc AS procedure
              JOIN pg_catalog.pg_namespace AS namespace
                ON namespace.oid = procedure.pronamespace
             WHERE namespace.nspname = 'agency_os_checkpoint'
               AND pg_catalog.has_function_privilege(
                   session_user, procedure.oid, 'EXECUTE'
               )
        """)).scalars().all())
        expected = {
            "claim_audit_checkpoint",
            "renew_audit_checkpoint",
            "read_audit_checkpoint_material",
            "complete_audit_checkpoint",
            "fail_audit_checkpoint",
            "verify_audit_checkpoint_snapshot",
            "read_audit_checkpoint_created_at",
        }
        if functions != expected:
            raise RuntimeError("checkpoint worker RPC grants differ from the reviewed allowlist")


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
