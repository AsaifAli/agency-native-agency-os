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
from typing import Protocol, runtime_checkable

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


@runtime_checkable
class CheckpointSigner(Protocol):
    """Remote signer; implementations must never return private key material."""

    algorithm: str

    def sign(self, message: bytes, *, key_id: str) -> bytes: ...


@runtime_checkable
class CheckpointSignatureVerifier(Protocol):
    """Verifier resolves historical public keys internally by key identifier."""

    def verify(
        self, signature: bytes, message: bytes, *, key_id: str, algorithm: str
    ) -> bool: ...


@runtime_checkable
class ImmutableCheckpointStore(Protocol):
    """Independent store with atomic conditional create and read-after-write."""

    def put_if_absent(self, checkpoint_id: str, record: SignedAuditCheckpoint) -> bool: ...

    def get(self, checkpoint_id: str) -> SignedAuditCheckpoint | None: ...

    def list_for_org(self, organization_id: str) -> list[SignedAuditCheckpoint]: ...


class CheckpointConflictError(RuntimeError):
    """A deterministic checkpoint identity already contains different content."""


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


def verify_checkpoint_signature(
    record: SignedAuditCheckpoint,
    verifier: CheckpointSignatureVerifier,
) -> bool:
    """Verify detached signature using an injected public-key resolver adapter."""
    signature = _decode_signature(record.signature)
    if signature is None:
        return False
    try:
        result = verifier.verify(
            signature,
            canonical_checkpoint_bytes(record.payload),
            key_id=record.payload.signing_key_id,
            algorithm=record.payload.signature_algorithm,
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
) -> str:
    """Conditionally create and read back a record with trusted signature checks."""
    if not verify_checkpoint_signature(record, verifier):
        raise CheckpointSignatureInvalidError(
            "checkpoint signature failed verification before persistence"
        )

    checkpoint_id = record.checkpoint_id
    created = store.put_if_absent(checkpoint_id, record)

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
    if not verify_checkpoint_signature(existing, verifier):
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


def verify_checkpoint_against_chain(
    record: SignedAuditCheckpoint,
    verifier: CheckpointSignatureVerifier,
    *,
    organization_id: str,
    database_head_sequence: int,
    database_hash_at_checkpoint: str | None,
    database_serialization_version: int,
) -> CheckpointChainVerification:
    """Verify signature, then compare the DB's exact checkpoint prefix.

    The caller must obtain database_hash_at_checkpoint by recomputing the
    local chain through the checkpoint's exact sequence using a trusted,
    consistent database snapshot. database_head_sequence is the latest
    committed sequence from that same snapshot. This function does not query
    PostgreSQL and must not be treated as a substitute for local-chain checks.
    """
    if database_head_sequence < 0:
        raise ValueError("database_head_sequence cannot be negative")

    payload = record.payload
    checkpoint_sequence = payload.chain_sequence

    # Cryptographic verification always precedes accepting any DB comparison.
    if not verify_checkpoint_signature(record, verifier):
        return CheckpointChainVerification(
            status="invalid_signature",
            signature_valid=False,
            checkpoint_matches=False,
            latest_head_checkpointed=False,
            checkpoint_sequence=checkpoint_sequence,
            database_head_sequence=database_head_sequence,
            uncheckpointed_events=max(database_head_sequence - checkpoint_sequence, 0),
        )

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
