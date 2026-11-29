"""Unit tests for provider-neutral signed audit checkpoint contracts."""

from datetime import datetime, timezone
import base64
import hashlib
import hmac

import pytest
from pydantic import ValidationError

from app.audit_checkpoints import (
    CheckpointConflictError,
    CheckpointPayload,
    SignedAuditCheckpoint,
    canonical_checkpoint_bytes,
    checkpoint_identity,
    persist_checkpoint_idempotently,
    verify_checkpoint_signature,
)


def payload(**overrides):
    values = {
        "checkpoint_format_version": 1,
        "organization_id": "org-synthetic-001",
        "chain_sequence": 42,
        "chain_head_hash": "a" * 64,
        "chain_serialization_version": 1,
        "checkpoint_created_at": datetime(2026, 11, 29, 10, 30, 0, 123456, tzinfo=timezone.utc),
        "signing_key_id": "test-key-v1",
        "signature_algorithm": "test-hmac-sha256",
    }
    values.update(overrides)
    return CheckpointPayload(**values)


class FakeSigner:
    algorithm = "test-hmac-sha256"

    def __init__(self, secret: bytes):
        self.secret = secret

    def sign(self, message: bytes, *, key_id: str) -> bytes:
        assert key_id == "test-key-v1"
        return hmac.new(self.secret, message, hashlib.sha256).digest()


class FakeVerifier:
    def __init__(self, secret: bytes):
        self.secret = secret

    def verify(
        self, signature: bytes, message: bytes, *, key_id: str,
        algorithm: str, key_fingerprint: str | None = None,
    ) -> bool:
        return (
            key_id == "test-key-v1"
            and algorithm == "test-hmac-sha256"
            and key_fingerprint in (None, "b" * 64)
            and hmac.compare_digest(
                signature, hmac.new(self.secret, message, hashlib.sha256).digest()
            )
        )


class MemoryCheckpointStore:
    def __init__(self):
        self.records = {}

    def put_if_absent_monotonic(self, checkpoint_id, record):
        from app.audit_checkpoints import CheckpointMonotonicityError

        if checkpoint_id in self.records:
            return False
        org_records = [
            item for item in self.records.values()
            if item.payload.organization_id == record.payload.organization_id
        ]
        latest_sequence = max(
            (item.payload.chain_sequence for item in org_records), default=0
        )
        if record.payload.chain_sequence <= latest_sequence:
            raise CheckpointMonotonicityError(
                "checkpoint sequence must increase for each organization"
            )
        self.records[checkpoint_id] = record
        return True

    # Used only by tests that deliberately seed a pre-existing object.
    def put_if_absent(self, checkpoint_id, record):
        if checkpoint_id in self.records:
            return False
        self.records[checkpoint_id] = record
        return True

    def get(self, checkpoint_id):
        return self.records.get(checkpoint_id)

    def list_for_org(self, organization_id):
        return [
            record for record in self.records.values()
            if record.payload.organization_id == organization_id
        ]


def signed_record(secret=b"unit-test-only-secret"):
    from app.audit_checkpoints import sign_checkpoint

    checkpoint_payload = payload()
    signature = sign_checkpoint(checkpoint_payload, FakeSigner(secret))
    encoded = base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
    return SignedAuditCheckpoint(payload=checkpoint_payload, signature=encoded)

class TestKeyRegistry:
    def resolve(self, key_id):
        from app.audit_checkpoints import TrustedCheckpointKey

        return TrustedCheckpointKey(
            key_id=key_id,
            signature_algorithm="test-hmac-sha256",
            public_key_fingerprint="b" * 64,
            status="active",
            valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )


def persist_for_test(store, record, verifier):
    return persist_checkpoint_idempotently(
        store, record, verifier, key_registry=TestKeyRegistry()
    )



def test_checkpoint_canonical_bytes_are_stable_and_domain_separated():
    first = payload()
    second = payload(checkpoint_created_at=datetime(
        2026, 11, 29, 12, 30, 0, 123456, tzinfo=timezone.utc
    ))

    canonical = canonical_checkpoint_bytes(first)
    assert canonical.startswith(b"agency-os.audit-checkpoint.v1\n")
    assert b'"checkpoint_created_at":"2026-11-29T10:30:00.123456Z"' in canonical
    assert canonical == canonical_checkpoint_bytes(first)
    assert canonical != canonical_checkpoint_bytes(second)


def test_checkpoint_identity_is_deterministic_and_scoped_to_org_sequence_and_format():
    original = payload()
    assert checkpoint_identity(original) == checkpoint_identity(original)
    assert checkpoint_identity(original) != checkpoint_identity(
        payload(organization_id="org-synthetic-002")
    )
    assert checkpoint_identity(original) != checkpoint_identity(
        payload(chain_sequence=43)
    )
    assert checkpoint_identity(original) != checkpoint_identity(
        payload(checkpoint_format_version=2)
    )


@pytest.mark.parametrize("overrides", [
    {"chain_sequence": 0},
    {"chain_head_hash": "not-a-hash"},
    {"chain_head_hash": "A" * 64},
    {"checkpoint_created_at": datetime(2026, 11, 29, 10, 30)},
    {"signing_key_id": "../private-key"},
    {"signature_algorithm": ""},
])
def test_checkpoint_payload_rejects_invalid_security_fields(overrides):
    with pytest.raises(ValidationError):
        payload(**overrides)


def test_signature_verification_uses_injected_verifier_and_canonical_payload():
    record = signed_record()
    assert verify_checkpoint_signature(record, FakeVerifier(b"unit-test-only-secret")) is True
    assert verify_checkpoint_signature(record, FakeVerifier(b"wrong-secret")) is False


def test_signature_verification_rejects_noncanonical_or_malformed_signature():
    record = signed_record()
    malformed = record.model_copy(update={"signature": "not base64!"})
    assert verify_checkpoint_signature(
        malformed, FakeVerifier(b"unit-test-only-secret")
    ) is False


def test_store_retry_accepts_identical_existing_record_without_replacement():
    from app.audit_checkpoints import persist_checkpoint_idempotently

    store = MemoryCheckpointStore()
    record = signed_record()
    first = persist_for_test(store, record, FakeVerifier(b"unit-test-only-secret"))
    retry = persist_for_test(store, record, FakeVerifier(b"unit-test-only-secret"))
    assert first == "created"
    assert retry == "already_present"
    assert len(store.records) == 1


def test_store_rejects_conflicting_payload_at_same_deterministic_identity():
    store = MemoryCheckpointStore()
    record = signed_record()
    store.put_if_absent(checkpoint_identity(record.payload), record)

    conflicting_payload = payload(chain_head_hash="b" * 64)
    from app.audit_checkpoints import sign_checkpoint
    conflicting_signature = sign_checkpoint(
        conflicting_payload, FakeSigner(b"unit-test-only-secret")
    )
    conflicting_record = SignedAuditCheckpoint(
        payload=conflicting_payload,
        signature=base64.urlsafe_b64encode(conflicting_signature).rstrip(b"=").decode("ascii"),
    )
    with pytest.raises(CheckpointConflictError):
        persist_for_test(store, conflicting_record, FakeVerifier(b"unit-test-only-secret"))


def test_store_detects_put_if_absent_without_read_after_write_record():
    class BrokenStore(MemoryCheckpointStore):
        def put_if_absent_monotonic(self, checkpoint_id, record):
            return False

    with pytest.raises(RuntimeError, match="not readable"):
        persist_for_test(BrokenStore(), signed_record(), FakeVerifier(b"unit-test-only-secret"))


def test_store_created_record_requires_successful_read_after_write():
    class WriteWithoutVisibilityStore(MemoryCheckpointStore):
        def put_if_absent_monotonic(self, checkpoint_id, record):
            # Simulates an adapter claiming success without making the object
            # readable (or a write whose visibility outcome is unknown).
            return True

    with pytest.raises(RuntimeError, match="not readable"):
        persist_for_test(
            WriteWithoutVisibilityStore(), signed_record(), FakeVerifier(b"unit-test-only-secret")
        )


def test_store_created_record_rejects_mismatched_read_after_write():
    class CorruptingStore(MemoryCheckpointStore):
        def put_if_absent_monotonic(self, checkpoint_id, record):
            self.records[checkpoint_id] = record
            # Simulate a faulty/misconfigured adapter returning different
            # bytes from the object that was just conditionally created.
            self.records[checkpoint_id] = signed_record(
                secret=b"different-unit-test-secret"
            )
            return True

    with pytest.raises(CheckpointConflictError):
        persist_for_test(CorruptingStore(), signed_record(), FakeVerifier(b"unit-test-only-secret"))


def test_signature_verification_distinguishes_provider_unavailability_from_bad_signature():
    from app.audit_checkpoints import CheckpointVerificationUnavailable

    class UnavailableVerifier:
        def verify(self, signature, message, *, key_id, algorithm, key_fingerprint=None):
            raise TimeoutError("synthetic key service timeout")

    with pytest.raises(CheckpointVerificationUnavailable):
        verify_checkpoint_signature(signed_record(), UnavailableVerifier())


def test_checkpoint_chain_verification_rejects_wrong_organization():
    from app.audit_checkpoints import verify_checkpoint_against_chain

    result = verify_checkpoint_against_chain(
        signed_record(), FakeVerifier(b"unit-test-only-secret"),
        organization_id="org-synthetic-999",
        database_head_sequence=42,
        database_hash_at_checkpoint="a" * 64,
        database_serialization_version=1,
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "organization_mismatch"
    assert result.checkpoint_matches is False


def test_checkpoint_chain_verification_detects_database_rollback():
    from app.audit_checkpoints import verify_checkpoint_against_chain

    result = verify_checkpoint_against_chain(
        signed_record(), FakeVerifier(b"unit-test-only-secret"),
        organization_id="org-synthetic-001",
        database_head_sequence=41,
        database_hash_at_checkpoint="a" * 64,
        database_serialization_version=1,
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "database_rollback"
    assert result.checkpoint_matches is False


def test_checkpoint_chain_verification_detects_exact_sequence_hash_mismatch():
    from app.audit_checkpoints import verify_checkpoint_against_chain

    result = verify_checkpoint_against_chain(
        signed_record(), FakeVerifier(b"unit-test-only-secret"),
        organization_id="org-synthetic-001",
        database_head_sequence=42,
        database_hash_at_checkpoint="b" * 64,
        database_serialization_version=1,
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "chain_hash_mismatch"
    assert result.checkpoint_matches is False


def test_checkpoint_chain_verification_marks_newer_database_head_as_historical():
    from app.audit_checkpoints import verify_checkpoint_against_chain

    result = verify_checkpoint_against_chain(
        signed_record(), FakeVerifier(b"unit-test-only-secret"),
        organization_id="org-synthetic-001",
        database_head_sequence=57,
        database_hash_at_checkpoint="a" * 64,
        database_serialization_version=1,
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "verified_historical"
    assert result.checkpoint_matches is True
    assert result.latest_head_checkpointed is False
    assert result.uncheckpointed_events == 15


def test_checkpoint_chain_verification_requires_signature_before_chain_match():
    from app.audit_checkpoints import verify_checkpoint_against_chain

    result = verify_checkpoint_against_chain(
        signed_record(), FakeVerifier(b"wrong-secret"),
        organization_id="org-synthetic-001",
        database_head_sequence=42,
        database_hash_at_checkpoint="a" * 64,
        database_serialization_version=1,
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "invalid_signature"
    assert result.checkpoint_matches is False


def test_checkpoint_chain_verification_reports_current_head_only_when_exactly_anchored():
    from app.audit_checkpoints import verify_checkpoint_against_chain

    result = verify_checkpoint_against_chain(
        signed_record(), FakeVerifier(b"unit-test-only-secret"),
        organization_id="org-synthetic-001",
        database_head_sequence=42,
        database_hash_at_checkpoint="a" * 64,
        database_serialization_version=1,
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "verified_current"
    assert result.latest_head_checkpointed is True
    assert result.uncheckpointed_events == 0


def test_checkpoint_chain_verification_rejects_serialization_version_mismatch():
    from app.audit_checkpoints import verify_checkpoint_against_chain

    result = verify_checkpoint_against_chain(
        signed_record(), FakeVerifier(b"unit-test-only-secret"),
        organization_id="org-synthetic-001",
        database_head_sequence=42,
        database_hash_at_checkpoint="a" * 64,
        database_serialization_version=2,
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "serialization_version_mismatch"
    assert result.checkpoint_matches is False


def test_store_rejects_invalid_signature_before_writing():
    from app.audit_checkpoints import (
        CheckpointSignatureInvalidError,
        persist_checkpoint_idempotently,
    )

    store = MemoryCheckpointStore()
    with pytest.raises(CheckpointSignatureInvalidError):
        persist_for_test(
            store,
            signed_record(secret=b"untrusted-signing-secret"),
            FakeVerifier(b"unit-test-only-secret"),
        )
    assert store.records == {}


def test_database_checkpoint_verification_uses_snapshot_reader_and_verified_signature(monkeypatch):
    from app import audit_chain
    from app.audit_checkpoints import verify_checkpoint_against_database

    monkeypatch.setattr(
        audit_chain,
        "read_audit_chain_checkpoint_snapshot",
        lambda connection, organization_id, *, checkpoint_sequence: {
            "status": "snapshot_verified",
            "org_id": organization_id,
            "database_head_sequence": 57,
            "database_head_hash": "c" * 64,
            "database_hash_at_checkpoint": "a" * 64,
            "database_serialization_version": 1,
            "failures": [],
        },
    )
    result = verify_checkpoint_against_database(
        object(), signed_record(), FakeVerifier(b"unit-test-only-secret"),
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "verified_historical"
    assert result.checkpoint_matches is True
    assert result.uncheckpointed_events == 15


def test_database_checkpoint_verification_fails_closed_on_invalid_local_chain(monkeypatch):
    from app import audit_chain
    from app.audit_checkpoints import verify_checkpoint_against_database

    monkeypatch.setattr(
        audit_chain,
        "read_audit_chain_checkpoint_snapshot",
        lambda connection, organization_id, *, checkpoint_sequence: {
            "status": "local_chain_invalid",
            "org_id": organization_id,
            "database_head_sequence": 42,
            "database_head_hash": "a" * 64,
            "database_hash_at_checkpoint": None,
            "database_serialization_version": None,
            "failures": [{"code": "EVENT_HASH_MISMATCH"}],
        },
    )
    result = verify_checkpoint_against_database(
        object(), signed_record(), FakeVerifier(b"unit-test-only-secret"),
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "local_chain_invalid"
    assert result.signature_valid is True
    assert result.checkpoint_matches is False


def test_database_checkpoint_verification_rejects_bad_signature_before_database_read(monkeypatch):
    from app import audit_chain
    from app.audit_checkpoints import verify_checkpoint_against_database

    def unexpected_read(*args, **kwargs):
        raise AssertionError("database snapshot must not be read for invalid signature")

    monkeypatch.setattr(audit_chain, "read_audit_chain_checkpoint_snapshot", unexpected_read)
    result = verify_checkpoint_against_database(
        object(), signed_record(), FakeVerifier(b"wrong-secret"),
        key_registry=TestKeyRegistry(),
    )
    assert result.status == "invalid_signature"
    assert result.checkpoint_matches is False


def test_store_rejects_new_checkpoint_below_latest_org_sequence():
    from app.audit_checkpoints import CheckpointMonotonicityError, sign_checkpoint

    store = MemoryCheckpointStore()
    latest_payload = payload(chain_sequence=50)
    latest_signature = sign_checkpoint(latest_payload, FakeSigner(b"unit-test-only-secret"))
    latest = SignedAuditCheckpoint(
        payload=latest_payload,
        signature=base64.urlsafe_b64encode(latest_signature).rstrip(b"=").decode("ascii"),
    )
    persist_for_test(
        store, latest, FakeVerifier(b"unit-test-only-secret")
    )

    stale_payload = payload(chain_sequence=49)
    stale_signature = sign_checkpoint(stale_payload, FakeSigner(b"unit-test-only-secret"))
    stale = SignedAuditCheckpoint(
        payload=stale_payload,
        signature=base64.urlsafe_b64encode(stale_signature).rstrip(b"=").decode("ascii"),
    )
    with pytest.raises(CheckpointMonotonicityError):
        persist_for_test(
            store, stale, FakeVerifier(b"unit-test-only-secret")
        )


def test_monotonic_checkpoint_store_allows_sequence_gaps():
    from app.audit_checkpoints import sign_checkpoint

    store = MemoryCheckpointStore()
    for sequence in (10, 25):
        checkpoint_payload = payload(chain_sequence=sequence)
        signature = sign_checkpoint(
            checkpoint_payload, FakeSigner(b"unit-test-only-secret")
        )
        record = SignedAuditCheckpoint(
            payload=checkpoint_payload,
            signature=base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii"),
        )
        assert persist_for_test(
            store, record, FakeVerifier(b"unit-test-only-secret")
        ) == "created"
    assert sorted(item.payload.chain_sequence for item in store.records.values()) == [10, 25]


@pytest.mark.parametrize("key_status,retired_at,revoked_at,compromised_at,expected", [
    ("active", None, None, None, "accepted"),
    ("retired", datetime(2026, 12, 1, tzinfo=timezone.utc), None, None, "accepted"),
    ("retired", datetime(2026, 11, 28, tzinfo=timezone.utc), None, None, "not_trusted"),
    ("revoked", None, datetime(2026, 11, 30, tzinfo=timezone.utc), datetime(2026, 11, 30, tzinfo=timezone.utc), "accepted"),
    ("revoked", None, datetime(2026, 11, 30, tzinfo=timezone.utc), datetime(2026, 11, 28, tzinfo=timezone.utc), "revoked"),
    ("revoked", None, datetime(2026, 11, 30, tzinfo=timezone.utc), None, "revoked"),
])
def test_checkpoint_key_lifecycle_policy(key_status, retired_at, revoked_at, compromised_at, expected):
    from app.audit_checkpoints import (
        CheckpointKeyNotTrustedError,
        CheckpointKeyRevokedError,
        TrustedCheckpointKey,
        validate_checkpoint_key_for_record,
    )

    record = signed_record()
    key = TrustedCheckpointKey(
        key_id="test-key-v1",
        signature_algorithm="test-hmac-sha256",
        public_key_fingerprint="b" * 64,
        status=key_status,
        valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        retired_at=retired_at,
        revoked_at=revoked_at,
        compromised_at=compromised_at,
    )
    if expected == "accepted":
        validate_checkpoint_key_for_record(record, key)
    elif expected == "not_trusted":
        with pytest.raises(CheckpointKeyNotTrustedError):
            validate_checkpoint_key_for_record(record, key)
    else:
        with pytest.raises(CheckpointKeyRevokedError):
            validate_checkpoint_key_for_record(record, key)


def test_checkpoint_key_lifecycle_rejects_unknown_key_id_and_algorithm_mismatch():
    from app.audit_checkpoints import (
        CheckpointKeyNotTrustedError,
        TrustedCheckpointKey,
        validate_checkpoint_key_for_record,
    )

    record = signed_record()
    unknown = TrustedCheckpointKey(
        key_id="different-key",
        signature_algorithm="test-hmac-sha256",
        public_key_fingerprint="b" * 64,
        status="active",
        valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    with pytest.raises(CheckpointKeyNotTrustedError):
        validate_checkpoint_key_for_record(record, unknown)

    wrong_algorithm = unknown.model_copy(update={
        "key_id": "test-key-v1",
        "signature_algorithm": "other-algorithm",
    })
    with pytest.raises(CheckpointKeyNotTrustedError):
        validate_checkpoint_key_for_record(record, wrong_algorithm)


def test_signature_verification_applies_independent_key_registry_policy():
    from app.audit_checkpoints import (
        CheckpointKeyNotTrustedError,
        TrustedCheckpointKey,
        verify_checkpoint_signature,
    )

    record = signed_record()

    class Registry:
        def resolve(self, key_id):
            assert key_id == "test-key-v1"
            return TrustedCheckpointKey(
                key_id=key_id,
                signature_algorithm="test-hmac-sha256",
                public_key_fingerprint="b" * 64,
                status="retired",
                valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
                retired_at=datetime(2026, 11, 28, tzinfo=timezone.utc),
            )

    with pytest.raises(CheckpointKeyNotTrustedError):
        verify_checkpoint_signature(
            record, FakeVerifier(b"unit-test-only-secret"), key_registry=Registry()
        )


def test_signature_verification_distinguishes_key_registry_outage():
    from app.audit_checkpoints import CheckpointVerificationUnavailable, verify_checkpoint_signature

    class UnavailableRegistry:
        def resolve(self, key_id):
            raise TimeoutError("synthetic registry timeout")

    with pytest.raises(CheckpointVerificationUnavailable):
        verify_checkpoint_signature(
            signed_record(), FakeVerifier(b"unit-test-only-secret"),
            key_registry=UnavailableRegistry(),
        )


def test_signature_verifier_is_bound_to_registry_public_key_fingerprint():
    from app.audit_checkpoints import TrustedCheckpointKey, verify_checkpoint_signature

    record = signed_record()

    class Registry:
        def __init__(self, fingerprint):
            self.fingerprint = fingerprint

        def resolve(self, key_id):
            return TrustedCheckpointKey(
                key_id=key_id,
                signature_algorithm="test-hmac-sha256",
                public_key_fingerprint=self.fingerprint,
                status="active",
                valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )

    verifier = FakeVerifier(b"unit-test-only-secret")
    assert verify_checkpoint_signature(
        record, verifier, key_registry=Registry("b" * 64)
    ) is True
    assert verify_checkpoint_signature(
        record, verifier, key_registry=Registry("c" * 64)
    ) is False


def test_checkpoint_persistence_requires_explicit_trusted_key_registry():
    import inspect
    from app.audit_checkpoints import persist_checkpoint_idempotently

    parameter = inspect.signature(persist_checkpoint_idempotently).parameters["key_registry"]
    assert parameter.default is inspect.Parameter.empty


@pytest.mark.parametrize(
    "status,retired_at,revoked_at,compromised_at",
    [
        ("active", datetime(2026, 11, 28, tzinfo=timezone.utc), None, None),
        ("retired", datetime(2026, 11, 28, tzinfo=timezone.utc), datetime(2026, 11, 29, tzinfo=timezone.utc), None),
        ("revoked", datetime(2026, 11, 28, tzinfo=timezone.utc), datetime(2026, 11, 29, tzinfo=timezone.utc), None),
        ("active", None, datetime(2026, 11, 29, tzinfo=timezone.utc), None),
    ],
)
def test_checkpoint_key_rejects_inconsistent_lifecycle_metadata(
    status, retired_at, revoked_at, compromised_at
):
    from pydantic import ValidationError
    from app.audit_checkpoints import TrustedCheckpointKey

    with pytest.raises(ValidationError):
        TrustedCheckpointKey(
            key_id="test-key-v1",
            signature_algorithm="test-hmac-sha256",
            public_key_fingerprint="b" * 64,
            status=status,
            valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
            retired_at=retired_at,
            revoked_at=revoked_at,
            compromised_at=compromised_at,
        )


@pytest.mark.parametrize(
    "function_name",
    ["verify_checkpoint_against_chain", "verify_checkpoint_against_database"],
)
def test_checkpoint_verification_entrypoints_require_explicit_trusted_registry(function_name):
    import inspect
    import app.audit_checkpoints as checkpoints

    parameter = inspect.signature(getattr(checkpoints, function_name)).parameters["key_registry"]
    assert parameter.default is inspect.Parameter.empty


def test_checkpoint_key_validity_window_includes_exact_until_boundary():
    from app.audit_checkpoints import (
        CheckpointKeyNotTrustedError,
        TrustedCheckpointKey,
        validate_checkpoint_key_for_record,
    )

    record = signed_record()
    key = TrustedCheckpointKey(
        key_id="test-key-v1",
        signature_algorithm="test-hmac-sha256",
        public_key_fingerprint="b" * 64,
        status="active",
        valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        valid_until=record.payload.checkpoint_created_at,
    )
    validate_checkpoint_key_for_record(record, key)

    expired_key = key.model_copy(update={
        "valid_until": datetime(2026, 11, 29, 10, 30, 0, 123455, tzinfo=timezone.utc)
    })
    with pytest.raises(CheckpointKeyNotTrustedError):
        validate_checkpoint_key_for_record(record, expired_key)


def test_checkpoint_key_rejects_timezone_naive_lifecycle_timestamp():
    with pytest.raises(ValidationError):
        from app.audit_checkpoints import TrustedCheckpointKey

        TrustedCheckpointKey(
            key_id="test-key-v1",
            signature_algorithm="test-hmac-sha256",
            public_key_fingerprint="b" * 64,
            status="active",
            valid_from=datetime(2026, 1, 1),
        )


def test_persistence_rechecks_registry_after_write_and_fails_closed_on_registry_outage():
    from app.audit_checkpoints import CheckpointVerificationUnavailable

    class FlakyRegistry:
        def __init__(self):
            self.calls = 0

        def resolve(self, key_id):
            self.calls += 1
            if self.calls == 2:
                raise TimeoutError("synthetic post-write registry outage")
            return TestKeyRegistry().resolve(key_id)

    store = MemoryCheckpointStore()
    registry = FlakyRegistry()
    with pytest.raises(CheckpointVerificationUnavailable):
        persist_checkpoint_idempotently(
            store,
            signed_record(),
            FakeVerifier(b"unit-test-only-secret"),
            key_registry=registry,
        )

    assert registry.calls == 2
    assert len(store.records) == 1


def test_persistence_rejects_registry_fingerprint_change_after_write():
    from app.audit_checkpoints import CheckpointSignatureInvalidError, TrustedCheckpointKey

    class RotatingRegistry:
        def __init__(self):
            self.calls = 0

        def resolve(self, key_id):
            self.calls += 1
            return TrustedCheckpointKey(
                key_id=key_id,
                signature_algorithm="test-hmac-sha256",
                public_key_fingerprint=("b" if self.calls == 1 else "c") * 64,
                status="active",
                valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )

    store = MemoryCheckpointStore()
    registry = RotatingRegistry()
    with pytest.raises(CheckpointSignatureInvalidError):
        persist_checkpoint_idempotently(
            store,
            signed_record(),
            FakeVerifier(b"unit-test-only-secret"),
            key_registry=registry,
        )

    assert registry.calls == 2
    assert len(store.records) == 1


def test_persistence_recovers_ambiguous_write_by_retrying_same_identity():
    class AmbiguousWriteStore(MemoryCheckpointStore):
        def __init__(self):
            super().__init__()
            self.fail_after_first_write = True

        def put_if_absent_monotonic(self, checkpoint_id, record):
            created = super().put_if_absent_monotonic(checkpoint_id, record)
            if created and self.fail_after_first_write:
                self.fail_after_first_write = False
                raise TimeoutError("synthetic response lost after durable write")
            return created

    store = AmbiguousWriteStore()
    record = signed_record()
    verifier = FakeVerifier(b"unit-test-only-secret")

    with pytest.raises(TimeoutError):
        persist_checkpoint_idempotently(
            store, record, verifier, key_registry=TestKeyRegistry()
        )

    assert len(store.records) == 1
    assert persist_checkpoint_idempotently(
        store, record, verifier, key_registry=TestKeyRegistry()
    ) == "already_present"
    assert len(store.records) == 1


def test_database_checkpoint_verification_rejects_unknown_key_before_database_read(monkeypatch):
    from app import audit_chain
    from app.audit_checkpoints import CheckpointKeyNotTrustedError, verify_checkpoint_against_database

    def unexpected_read(*args, **kwargs):
        raise AssertionError("database snapshot must not be read for an untrusted key")

    class UnknownRegistry:
        def resolve(self, key_id):
            return None

    monkeypatch.setattr(audit_chain, "read_audit_chain_checkpoint_snapshot", unexpected_read)
    with pytest.raises(CheckpointKeyNotTrustedError):
        verify_checkpoint_against_database(
            object(),
            signed_record(),
            FakeVerifier(b"unit-test-only-secret"),
            key_registry=UnknownRegistry(),
        )


def test_database_checkpoint_verification_fails_closed_on_registry_outage_before_database_read(monkeypatch):
    from app import audit_chain
    from app.audit_checkpoints import CheckpointVerificationUnavailable, verify_checkpoint_against_database

    def unexpected_read(*args, **kwargs):
        raise AssertionError("database snapshot must not be read when key trust is unavailable")

    class UnavailableRegistry:
        def resolve(self, key_id):
            raise TimeoutError("synthetic key registry outage")

    monkeypatch.setattr(audit_chain, "read_audit_chain_checkpoint_snapshot", unexpected_read)
    with pytest.raises(CheckpointVerificationUnavailable):
        verify_checkpoint_against_database(
            object(),
            signed_record(),
            FakeVerifier(b"unit-test-only-secret"),
            key_registry=UnavailableRegistry(),
        )



class StableSnapshotConnection:
    def in_transaction(self):
        return True

    def execute(self, _statement):
        return type("Result", (), {"scalar_one": lambda _self: "repeatable read"})()


def test_database_checkpoint_producer_signs_and_persists_only_verified_stable_head(monkeypatch):
    from app import audit_chain
    from app.audit_checkpoints import create_checkpoint_from_database

    head_hash = "a" * 64
    local_chain = {
        "valid": True, "head_sequence": 42, "head_hash": head_hash, "failures": [],
    }
    snapshot = {
        "status": "snapshot_verified",
        "org_id": "org-synthetic-001",
        "database_head_sequence": 42,
        "database_head_hash": head_hash,
        "database_hash_at_checkpoint": head_hash,
        "database_serialization_version": 1,
        "failures": [],
    }
    monkeypatch.setattr(audit_chain, "verify_audit_chain", lambda _connection, _org: local_chain)
    monkeypatch.setattr(
        audit_chain, "read_audit_chain_checkpoint_snapshot",
        lambda _connection, _org, *, checkpoint_sequence: (
            snapshot if checkpoint_sequence == 42 else pytest.fail("wrong checkpoint sequence")
        ),
    )

    store = MemoryCheckpointStore()
    record, persistence = create_checkpoint_from_database(
        StableSnapshotConnection(),
        "org-synthetic-001",
        signer=FakeSigner(b"unit-test-only-secret"),
        signing_key_id="test-key-v1",
        verifier=FakeVerifier(b"unit-test-only-secret"),
        key_registry=TestKeyRegistry(),
        store=store,
        created_at=datetime(2026, 11, 29, 10, 30, 0, 123456, tzinfo=timezone.utc),
    )

    assert persistence == "created"
    assert record.payload.chain_sequence == 42
    assert record.payload.chain_head_hash == head_hash
    assert store.get(record.checkpoint_id) == record


def test_database_checkpoint_producer_refuses_invalid_or_unstable_chain(monkeypatch):
    from app import audit_chain
    from app.audit_checkpoints import create_checkpoint_from_database

    monkeypatch.setattr(
        audit_chain, "verify_audit_chain",
        lambda _connection, _org: {
            "valid": False, "head_sequence": 42, "head_hash": "a" * 64,
            "failures": [{"code": "EVENT_HASH_MISMATCH"}],
        },
    )
    signer = Mock(side_effect=AssertionError("invalid chain must not be signed"))
    with pytest.raises(ValueError, match="local audit chain"):
        create_checkpoint_from_database(
            StableSnapshotConnection(),
            "org-synthetic-001",
            signer=signer,
            signing_key_id="test-key-v1",
            verifier=FakeVerifier(b"unit-test-only-secret"),
            key_registry=TestKeyRegistry(),
            store=MemoryCheckpointStore(),
            created_at=datetime(2026, 11, 29, 10, 30, tzinfo=timezone.utc),
        )
    signer.assert_not_called()


def test_database_checkpoint_producer_reuses_existing_checkpoint_for_same_head(monkeypatch):
    from app import audit_chain
    from app.audit_checkpoints import create_checkpoint_from_database

    existing = signed_record()
    head_hash = existing.payload.chain_head_hash
    monkeypatch.setattr(
        audit_chain, "verify_audit_chain",
        lambda _connection, _org: {
            "valid": True, "head_sequence": 42, "head_hash": head_hash, "failures": [],
        },
    )
    monkeypatch.setattr(
        audit_chain, "read_audit_chain_checkpoint_snapshot",
        lambda _connection, _org, *, checkpoint_sequence: {
            "status": "snapshot_verified", "org_id": "org-synthetic-001",
            "database_head_sequence": 42, "database_head_hash": head_hash,
            "database_hash_at_checkpoint": head_hash,
            "database_serialization_version": 1, "failures": [],
        },
    )

    class ExistingStore(MemoryCheckpointStore):
        def __init__(self, record):
            super().__init__()
            self.records[record.checkpoint_id] = record

    signer = Mock(side_effect=AssertionError("existing checkpoint must be reused"))
    record, persistence = create_checkpoint_from_database(
        StableSnapshotConnection(),
        "org-synthetic-001",
        signer=signer,
        signing_key_id="test-key-v1",
        verifier=FakeVerifier(b"unit-test-only-secret"),
        key_registry=TestKeyRegistry(),
        store=ExistingStore(existing),
        created_at=datetime(2026, 11, 29, 11, 30, tzinfo=timezone.utc),
    )

    assert record == existing
    assert persistence == "already_present"
    signer.assert_not_called()
