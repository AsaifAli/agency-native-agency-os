"""Provider-neutral contracts for independently signed audit checkpoints.

This module deliberately contains no cloud SDK, private-key handling, database
writes, or default signing algorithm. Concrete signer/verifier/store adapters
must be selected and reviewed before checkpointing can be enabled.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_DOMAIN_SEPARATOR = b"agency-os.audit-checkpoint.v1\n"
_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class CheckpointPayload(BaseModel):
    """Immutable, validated fields covered by the detached signature."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    checkpoint_format_version: int = Field(ge=1, le=32767)
    organization_id: str = Field(min_length=1, max_length=128)
    chain_sequence: int = Field(ge=1, le=9223372036854775807)
    chain_head_hash: str
    chain_serialization_version: int = Field(ge=1, le=32767)
    checkpoint_created_at: datetime
    signing_key_id: str
    signature_algorithm: str

    @field_validator("organization_id")
    @classmethod
    def validate_organization_id(cls, value: str) -> str:
        if not value.strip() or value != value.strip():
            raise ValueError("organization_id must be non-empty and trimmed")
        return value

    @field_validator("chain_head_hash")
    @classmethod
    def validate_chain_head_hash(cls, value: str) -> str:
        if not _HASH_PATTERN.fullmatch(value):
            raise ValueError("chain_head_hash must be lowercase SHA-256 hex")
        return value

    @field_validator("checkpoint_created_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("checkpoint_created_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @field_validator("signing_key_id", "signature_algorithm")
    @classmethod
    def validate_identifiers(cls, value: str) -> str:
        if not _IDENTIFIER_PATTERN.fullmatch(value):
            raise ValueError("value must be a non-empty safe identifier")
        return value


class SignedAuditCheckpoint(BaseModel):
    """Exact signed payload plus canonical unpadded base64url signature."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    payload: CheckpointPayload
    signature: str = Field(min_length=1, max_length=4096)

    @field_validator("signature")
    @classmethod
    def validate_signature_encoding(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError("signature must be unpadded base64url")
        try:
            decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        except (ValueError, binascii.Error) as exc:
            raise ValueError("signature must be valid base64url") from exc
        canonical = base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii")
        if not decoded or canonical != value:
            raise ValueError("signature must be canonical non-empty base64url")
        return value

    @property
    def checkpoint_id(self) -> str:
        return checkpoint_identity(self.payload)


class TrustedCheckpointKey(BaseModel):
    """Public-key metadata from a separately trusted, versioned key registry."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    key_id: str
    signature_algorithm: str
    public_key_fingerprint: str
    status: Literal["active", "retired", "revoked"]
    valid_from: datetime
    valid_until: datetime | None = None
    retired_at: datetime | None = None
    revoked_at: datetime | None = None
    compromised_at: datetime | None = None

    @field_validator(
        "valid_from", "valid_until", "retired_at", "revoked_at", "compromised_at"
    )
    @classmethod
    def normalize_key_timestamps(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("key lifecycle timestamps must be timezone-aware")
        return value.astimezone(timezone.utc)

    @field_validator("public_key_fingerprint")
    @classmethod
    def validate_public_key_fingerprint(cls, value: str) -> str:
        if not _HASH_PATTERN.fullmatch(value):
            raise ValueError("public_key_fingerprint must be lowercase SHA-256 hex")
        return value

    @model_validator(mode="after")
    def validate_lifecycle_fields(self) -> "TrustedCheckpointKey":
        if self.valid_until is not None and self.valid_until < self.valid_from:
            raise ValueError("valid_until cannot precede valid_from")

        if self.status == "active":
            if any((self.retired_at, self.revoked_at, self.compromised_at)):
                raise ValueError("active keys cannot contain retirement or revocation timestamps")
        elif self.status == "retired":
            if self.retired_at is None:
                raise ValueError("retired keys require retired_at")
            if self.revoked_at is not None or self.compromised_at is not None:
                raise ValueError("retired keys cannot contain revocation metadata")
            if self.retired_at < self.valid_from:
                raise ValueError("retired_at cannot precede valid_from")
        elif self.status == "revoked":
            if self.revoked_at is None:
                raise ValueError("revoked keys require revoked_at")
            if self.retired_at is not None:
                raise ValueError("revoked keys cannot contain retired_at")
            if self.revoked_at < self.valid_from:
                raise ValueError("revoked_at cannot precede valid_from")

        if self.compromised_at is not None:
            if self.status != "revoked" or self.revoked_at is None:
                raise ValueError("compromised_at is only valid for revoked keys")
            if self.compromised_at < self.valid_from or self.compromised_at > self.revoked_at:
                raise ValueError("compromised_at must be within key validity and no later than revoked_at")
        return self


@runtime_checkable
class CheckpointKeyRegistry(Protocol):
    """Trusted registry retaining public-key metadata for historical verification."""

    def resolve(self, key_id: str) -> TrustedCheckpointKey | None: ...


class CheckpointSigner(Protocol):
    """Remote signer; implementations must never return private key material."""

    algorithm: str

    def sign(self, message: bytes, *, key_id: str) -> bytes: ...


@runtime_checkable
class CheckpointSignatureVerifier(Protocol):
    """Verify only with the exact registry-bound public-key fingerprint.

    Implementations must fail closed if the key resolved for key_id does not
    match key_fingerprint. They must retain historical public keys for the
    checkpoint retention period and must never export private key material.
    """

    def verify(
        self,
        signature: bytes,
        message: bytes,
        *,
        key_id: str,
        algorithm: str,
        key_fingerprint: str | None,
    ) -> bool: ...


@runtime_checkable
class ImmutableCheckpointStore(Protocol):
    """Independent store with atomic conditional create and per-org ordering.

    put_if_absent_monotonic must be one provider-side atomic operation. For a
    new identity it accepts only a sequence strictly greater than the latest
    accepted sequence for that organization (gaps are allowed). An exact
    existing identity/content retry is idempotent. Same-identity different
    content and lower/equal new identities are rejected. A client-side list or
    read-then-write check is not a conforming implementation.
    """

    def put_if_absent_monotonic(
        self, checkpoint_id: str, record: SignedAuditCheckpoint
    ) -> bool: ...

    def get(self, checkpoint_id: str) -> SignedAuditCheckpoint | None: ...

    def list_for_org(self, organization_id: str) -> list[SignedAuditCheckpoint]: ...


class CheckpointConflictError(RuntimeError):
    """A deterministic checkpoint identity already contains different content."""


class CheckpointMonotonicityError(RuntimeError):
    """A new checkpoint would move an organization's sequence backwards."""



class CheckpointKeyNotTrustedError(RuntimeError):
    """The checkpoint key is unknown, out of validity, or used outside policy."""


class CheckpointKeyRevokedError(RuntimeError):
    """The checkpoint was signed at or after the key's compromise boundary."""


class CheckpointVerificationUnavailable(RuntimeError):
    """Trusted key resolution or signature verification could not be completed."""


class CheckpointSignatureInvalidError(RuntimeError):
    """A checkpoint record failed trusted detached-signature verification."""


def canonical_checkpoint_bytes(payload: CheckpointPayload) -> bytes:
    """Serialize signed fields deterministically using fixed UTC microseconds."""
    timestamp = payload.checkpoint_created_at.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    document = {
        "checkpoint_format_version": payload.checkpoint_format_version,
        "organization_id": payload.organization_id,
        "chain_sequence": payload.chain_sequence,
        "chain_head_hash": payload.chain_head_hash,
        "chain_serialization_version": payload.chain_serialization_version,
        "checkpoint_created_at": timestamp,
        "signing_key_id": payload.signing_key_id,
        "signature_algorithm": payload.signature_algorithm,
    }
    encoded = json.dumps(
        document,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _DOMAIN_SEPARATOR + encoded


def checkpoint_identity(payload: CheckpointPayload) -> str:
    """Stable identity; a distinct org, sequence, or format gets a new ID."""
    identity = (
        f"agency-os.audit-checkpoint.id.v1\n"
        f"{payload.checkpoint_format_version}\n"
        f"{payload.organization_id}\n"
        f"{payload.chain_sequence}"
    ).encode("utf-8")
    return hashlib.sha256(identity).hexdigest()


def sign_checkpoint(payload: CheckpointPayload, signer: CheckpointSigner) -> bytes:
    """Sign canonical bytes; the adapter owns key custody and algorithm details."""
    if signer.algorithm != payload.signature_algorithm:
        raise ValueError("signer algorithm does not match checkpoint payload")
    signature = signer.sign(
        canonical_checkpoint_bytes(payload), key_id=payload.signing_key_id
    )
    if not isinstance(signature, bytes) or not signature:
        raise ValueError("signer must return non-empty signature bytes")
    return signature


def _decode_signature(value: str) -> bytes | None:
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, binascii.Error):
        return None
    canonical = base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii")
    return decoded if decoded and canonical == value else None



def validate_checkpoint_key_for_record(
    record: SignedAuditCheckpoint,
    key: TrustedCheckpointKey,
) -> None:
    """Apply key-registry lifecycle policy before cryptographic verification.

    Routine retirement preserves verification of checkpoints created while
    the key was valid. Administrative revocation rejects all records. For a
    compromise revocation, records created before the recorded compromise
    boundary remain historically verifiable; records at/after it are rejected.
    The registry must be independently protected and retain retired public keys.
    """
    payload = record.payload
    if key.key_id != payload.signing_key_id:
        raise CheckpointKeyNotTrustedError("checkpoint key ID is not trusted")
    if key.signature_algorithm != payload.signature_algorithm:
        raise CheckpointKeyNotTrustedError("checkpoint signature algorithm is not trusted")

    created_at = payload.checkpoint_created_at
    if created_at < key.valid_from or (
        key.valid_until is not None and created_at > key.valid_until
    ):
        raise CheckpointKeyNotTrustedError("checkpoint was created outside key validity")

    if key.status == "retired":
        if key.retired_at is None or created_at > key.retired_at:
            raise CheckpointKeyNotTrustedError("retired key cannot sign new checkpoints")
    elif key.status == "revoked":
        if key.compromised_at is None:
            raise CheckpointKeyRevokedError("checkpoint signing key was administratively revoked")
        if created_at >= key.compromised_at:
            raise CheckpointKeyRevokedError("checkpoint was created at or after key compromise")


def verify_checkpoint_signature(
    record: SignedAuditCheckpoint,
    verifier: CheckpointSignatureVerifier,
    *,
    key_registry: CheckpointKeyRegistry | None = None,
) -> bool:
    """Verify signature, optionally enforcing independently resolved key lifecycle.

    Production callers must provide the independently protected key registry.
    The optional form remains for isolated cryptographic contract tests and
    verifier adapters that demonstrably enforce the same registry policy.
    """
    signature = _decode_signature(record.signature)
    if signature is None:
        return False
    if key_registry is not None:
        try:
            trusted_key = key_registry.resolve(record.payload.signing_key_id)
        except Exception as exc:
            raise CheckpointVerificationUnavailable(
                "trusted checkpoint key registry is unavailable"
            ) from exc
        if trusted_key is None:
            raise CheckpointKeyNotTrustedError("checkpoint signing key is unknown")
        validate_checkpoint_key_for_record(record, trusted_key)
    try:
        result = verifier.verify(
            signature,
            canonical_checkpoint_bytes(record.payload),
            key_id=record.payload.signing_key_id,
            algorithm=record.payload.signature_algorithm,
            key_fingerprint=(
                trusted_key.public_key_fingerprint if key_registry is not None else None
            ),
        )
    except Exception as exc:
        # An unavailable key service is not evidence of an invalid signature.
        # Preserve this as an operationally distinct, fail-closed outcome.
        raise CheckpointVerificationUnavailable(
            "trusted checkpoint signature verification is unavailable"
        ) from exc
    return result is True


def persist_checkpoint_idempotently(
    store: ImmutableCheckpointStore,
    record: SignedAuditCheckpoint,
    verifier: CheckpointSignatureVerifier,
    *,
    key_registry: CheckpointKeyRegistry,
) -> str:
    """Conditionally create and read back a record with trusted signature checks.

    An independent key registry is mandatory; a verifier-only lookup cannot
    silently bypass lifecycle and fingerprint policy at this boundary.
    """
    if not verify_checkpoint_signature(record, verifier, key_registry=key_registry):
        raise CheckpointSignatureInvalidError(
            "checkpoint signature failed verification before persistence"
        )

    checkpoint_id = record.checkpoint_id
    created = store.put_if_absent_monotonic(checkpoint_id, record)

    # Read back after both create and retry. A successful provider response is
    # not sufficient evidence that the exact immutable object is retrievable.
    # If the write outcome is ambiguous, callers can safely retry this same
    # deterministic identity and reconcile through this read path.
    existing = store.get(checkpoint_id)
    if existing is None:
        raise RuntimeError(
            "checkpoint store write is not readable after conditional create"
        )
    if existing != record:
        raise CheckpointConflictError(
            "different checkpoint content exists for deterministic identity"
        )
    if not verify_checkpoint_signature(existing, verifier, key_registry=key_registry):
        raise CheckpointSignatureInvalidError(
            "stored checkpoint signature failed read-after-write verification"
        )
    return "created" if created else "already_present"


class CheckpointChainVerification(BaseModel):
    """Signature and exact-prefix comparison result; never implies freshness alone."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str
    signature_valid: bool
    checkpoint_matches: bool
    latest_head_checkpointed: bool
    checkpoint_sequence: int
    database_head_sequence: int
    uncheckpointed_events: int


def _checkpoint_chain_result(
    record: SignedAuditCheckpoint,
    *,
    organization_id: str,
    database_head_sequence: int,
    database_hash_at_checkpoint: str | None,
    database_serialization_version: int,
) -> CheckpointChainVerification:
    """Compare an already signature-verified record with one DB snapshot."""
    if database_head_sequence < 0:
        raise ValueError("database_head_sequence cannot be negative")

    payload = record.payload
    checkpoint_sequence = payload.chain_sequence

    if organization_id != payload.organization_id:
        status = "organization_mismatch"
        matches = False
    elif database_serialization_version != payload.chain_serialization_version:
        status = "serialization_version_mismatch"
        matches = False
    elif database_head_sequence < checkpoint_sequence:
        status = "database_rollback"
        matches = False
    elif database_hash_at_checkpoint != payload.chain_head_hash:
        status = "chain_hash_mismatch"
        matches = False
    elif database_head_sequence == checkpoint_sequence:
        status = "verified_current"
        matches = True
    else:
        status = "verified_historical"
        matches = True

    return CheckpointChainVerification(
        status=status,
        signature_valid=True,
        checkpoint_matches=matches,
        latest_head_checkpointed=matches and database_head_sequence == checkpoint_sequence,
        checkpoint_sequence=checkpoint_sequence,
        database_head_sequence=database_head_sequence,
        uncheckpointed_events=max(database_head_sequence - checkpoint_sequence, 0),
    )


def verify_checkpoint_against_chain(
    record: SignedAuditCheckpoint,
    verifier: CheckpointSignatureVerifier,
    *,
    organization_id: str,
    database_head_sequence: int,
    database_hash_at_checkpoint: str | None,
    database_serialization_version: int,
    key_registry: CheckpointKeyRegistry,
) -> CheckpointChainVerification:
    """Verify signature, then compare the DB's exact checkpoint prefix."""
    if not verify_checkpoint_signature(record, verifier, key_registry=key_registry):
        return CheckpointChainVerification(
            status="invalid_signature",
            signature_valid=False,
            checkpoint_matches=False,
            latest_head_checkpointed=False,
            checkpoint_sequence=record.payload.chain_sequence,
            database_head_sequence=database_head_sequence,
            uncheckpointed_events=max(
                database_head_sequence - record.payload.chain_sequence, 0
            ),
        )

    return _checkpoint_chain_result(
        record,
        organization_id=organization_id,
        database_head_sequence=database_head_sequence,
        database_hash_at_checkpoint=database_hash_at_checkpoint,
        database_serialization_version=database_serialization_version,
    )


def verify_checkpoint_against_database(
    connection: object,
    record: SignedAuditCheckpoint,
    verifier: CheckpointSignatureVerifier,
    *,
    key_registry: CheckpointKeyRegistry,
) -> CheckpointChainVerification:
    """Verify a signed checkpoint against a trusted stable PostgreSQL snapshot.

    The caller must pass a trusted security connection already inside an
    explicit REPEATABLE READ or SERIALIZABLE transaction. The snapshot reader
    recomputes the local chain and reads the exact checkpoint prefix in that
    same transaction. Signature verification occurs before any DB read.
    """
    if not verify_checkpoint_signature(record, verifier, key_registry=key_registry):
        return CheckpointChainVerification(
            status="invalid_signature",
            signature_valid=False,
            checkpoint_matches=False,
            latest_head_checkpointed=False,
            checkpoint_sequence=record.payload.chain_sequence,
            database_head_sequence=0,
            uncheckpointed_events=0,
        )

    # Lazy import keeps the provider-neutral checkpoint contracts independent
    # of SQLAlchemy and avoids coupling pure signature tests to database code.
    from app.audit_chain import read_audit_chain_checkpoint_snapshot

    snapshot = read_audit_chain_checkpoint_snapshot(
        connection,
        record.payload.organization_id,
        checkpoint_sequence=record.payload.chain_sequence,
    )
    if snapshot["status"] != "snapshot_verified":
        return CheckpointChainVerification(
            status="local_chain_invalid",
            signature_valid=True,
            checkpoint_matches=False,
            latest_head_checkpointed=False,
            checkpoint_sequence=record.payload.chain_sequence,
            database_head_sequence=snapshot["database_head_sequence"],
            uncheckpointed_events=max(
                snapshot["database_head_sequence"] - record.payload.chain_sequence, 0
            ),
        )

    return _checkpoint_chain_result(
        record,
        organization_id=snapshot["org_id"],
        database_head_sequence=snapshot["database_head_sequence"],
        database_hash_at_checkpoint=snapshot["database_hash_at_checkpoint"],
        database_serialization_version=snapshot["database_serialization_version"],
    )

def build_checkpoint_payload_from_database(
    connection: object,
    organization_id: str,
    *,
    signing_key_id: str,
    signature_algorithm: str,
    created_at: datetime,
) -> CheckpointPayload:
    """Capture verified checkpoint material without making external calls.

    The caller must use a trusted security connection in an explicit
    REPEATABLE READ or SERIALIZABLE transaction. This function performs only
    database reads; close the transaction before signing or storing the result.
    created_at must be a durable, retry-stable timestamp supplied by the
    checkpoint execution record.
    """
    if not isinstance(organization_id, str) or not organization_id.strip():
        raise ValueError("organization_id must be a non-empty string")
    if (
        not isinstance(created_at, datetime)
        or created_at.tzinfo is None
        or created_at.utcoffset() is None
    ):
        raise ValueError("created_at must be a timezone-aware datetime")
    if not isinstance(signing_key_id, str) or not _IDENTIFIER_PATTERN.fullmatch(signing_key_id):
        raise ValueError("signing_key_id must be a safe non-empty identifier")
    if not callable(getattr(connection, "in_transaction", None)) or not connection.in_transaction():
        raise RuntimeError("checkpoint production requires an active stable database transaction")

    try:
        from sqlalchemy import text

        isolation_level = connection.execute(text("SHOW transaction_isolation")).scalar_one()
    except Exception as exc:
        raise RuntimeError("checkpoint database snapshot is unavailable") from exc
    if str(isolation_level).lower() not in {"repeatable read", "serializable"}:
        raise RuntimeError(
            "checkpoint production requires REPEATABLE READ or SERIALIZABLE isolation"
        )

    from app.audit_chain import (
        read_audit_chain_checkpoint_snapshot,
        verify_audit_chain,
    )

    local = verify_audit_chain(connection, organization_id)
    if not local.get("valid"):
        raise ValueError("local audit chain is invalid; checkpoint production refused")
    sequence = local.get("head_sequence")
    head_hash = local.get("head_hash")
    if (
        isinstance(sequence, bool)
        or not isinstance(sequence, int)
        or sequence < 1
        or not isinstance(head_hash, str)
        or not _HASH_PATTERN.fullmatch(head_hash)
    ):
        raise ValueError("local audit chain has no checkpointable event head")

    snapshot = read_audit_chain_checkpoint_snapshot(
        connection, organization_id, checkpoint_sequence=sequence,
    )
    if (
        snapshot.get("status") != "snapshot_verified"
        or snapshot.get("org_id") != organization_id
        or snapshot.get("database_head_sequence") != sequence
        or snapshot.get("database_head_hash") != head_hash
        or snapshot.get("database_hash_at_checkpoint") != head_hash
    ):
        raise ValueError("stable audit-chain snapshot does not match the verified local head")

    serialization_version = snapshot.get("database_serialization_version")
    if (
        isinstance(serialization_version, bool)
        or not isinstance(serialization_version, int)
        or serialization_version < 1
    ):
        raise ValueError("audit-chain serialization version is invalid")

    return CheckpointPayload(
        checkpoint_format_version=1,
        organization_id=organization_id,
        chain_sequence=sequence,
        chain_head_hash=head_hash,
        chain_serialization_version=serialization_version,
        checkpoint_created_at=created_at,
        signing_key_id=signing_key_id,
        signature_algorithm=signature_algorithm,
    )


def sign_and_persist_checkpoint(
    payload: CheckpointPayload,
    *,
    signer: CheckpointSigner,
    verifier: CheckpointSignatureVerifier,
    key_registry: CheckpointKeyRegistry,
    store: ImmutableCheckpointStore,
) -> tuple[SignedAuditCheckpoint, str]:
    """Sign and persist previously captured material outside DB transactions.

    The caller must close the snapshot transaction before invoking this
    function. The signer, trusted key registry, and immutable store are
    independent provider boundaries and must never be called while a database
    transaction is open.
    """
    if not isinstance(payload, CheckpointPayload):
        raise TypeError("payload must be a validated CheckpointPayload")

    checkpoint_id = checkpoint_identity(payload)
    existing = store.get(checkpoint_id)
    if existing is not None:
        if (
            existing.payload.organization_id != payload.organization_id
            or existing.payload.chain_sequence != payload.chain_sequence
            or existing.payload.chain_head_hash != payload.chain_head_hash
            or existing.payload.chain_serialization_version != payload.chain_serialization_version
            or existing.payload.checkpoint_format_version != payload.checkpoint_format_version
        ):
            raise CheckpointConflictError(
                "existing checkpoint identity does not match the verified database head"
            )
        if not verify_checkpoint_signature(
            existing, verifier, key_registry=key_registry,
        ):
            raise CheckpointSignatureInvalidError(
                "existing checkpoint failed trusted signature verification"
            )
        return existing, "already_present"

    signature = sign_checkpoint(payload, signer)
    encoded_signature = base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
    record = SignedAuditCheckpoint(payload=payload, signature=encoded_signature)
    persistence = persist_checkpoint_idempotently(
        store, record, verifier, key_registry=key_registry,
    )
    return record, persistence
