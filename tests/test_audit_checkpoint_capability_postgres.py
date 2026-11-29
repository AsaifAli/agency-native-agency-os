"""PostgreSQL proof for event-bound organization audit checkpoint capabilities."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError


ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
CHECKPOINT_URL = os.getenv("AGENCY_OS_TEST_CHECKPOINT_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and CHECKPOINT_URL),
    reason="Requires isolated migration and checkpoint PostgreSQL roles",
)


def _engines():
    for url in (ADMIN_URL, CHECKPOINT_URL):
        parsed = make_url(url)
        assert parsed.get_backend_name() == "postgresql"
        assert parsed.database == "agency_os_worker_test"
    return create_engine(ADMIN_URL, pool_pre_ping=True), create_engine(
        CHECKPOINT_URL, pool_pre_ping=True,
    )


def _create_checkpoint_event(admin, *, suffix: str):
    org_id = str(uuid.uuid4())
    audit_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    with admin.begin() as connection:
        connection.execute(text("""
            INSERT INTO public.organizations (id, name, created_at)
            VALUES (:id, :name, clock_timestamp())
        """), {"id": org_id, "name": f"Checkpoint capability {suffix}"})
        connection.execute(text("""
            INSERT INTO public.audit_events (
                id, org_id, workspace_id, actor_user_id, event_type,
                resource_type, resource_id, payload, created_at
            ) VALUES (
                :id, :org_id, NULL, NULL, 'test.audit_checkpoint',
                'test', :resource_id, CAST(:payload AS json),
                clock_timestamp()
            )
        """), {
            "id": audit_id,
            "org_id": org_id,
            "resource_id": audit_id,
            "payload": '{"synthetic":true}',
        })
        chain = connection.execute(text("""
            SELECT chain_sequence
              FROM agency_os_private.audit_event_chain
             WHERE event_id = :event_id
        """), {"event_id": audit_id}).scalar_one()
        connection.execute(text("""
            INSERT INTO public.outbox_events (
                id, org_id, workspace_id, event_type, schema_version,
                aggregate_type, aggregate_id, idempotency_key, payload,
                status, attempts, max_attempts, available_at, created_at
            ) VALUES (
                :id, :org_id, NULL, 'security.audit_checkpoint.requested', 1,
                'audit_chain', :aggregate_id, :idempotency_key,
                json_build_object(
                    'organization_id', CAST(:payload_org_id AS text),
                    'chain_sequence', CAST(:chain_sequence AS bigint)
                ),
                'pending', 0, 8, clock_timestamp(), clock_timestamp()
            )
        """), {
            "id": event_id,
            "org_id": org_id,
            "aggregate_id": org_id,
            "payload_org_id": org_id,
            "idempotency_key": f"audit-checkpoint:v1:{org_id}:{chain}:1",
            "chain_sequence": chain,
        })
    return org_id, audit_id, event_id, chain


def _claim(checkpoint, *, worker_id: str):
    token = secrets.token_bytes(32)
    with checkpoint.begin() as connection:
        row = connection.execute(text("""
            SELECT *
              FROM agency_os_checkpoint.claim_audit_checkpoint(
                  :worker_id, :token_hash, 120
              )
        """), {
            "worker_id": worker_id,
            "token_hash": hashlib.sha256(token).digest(),
        }).mappings().one_or_none()
    return token, row


def test_checkpoint_claim_and_material_are_bound_to_one_null_workspace_event():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    token = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, chain = _create_checkpoint_event(
            admin, suffix=suffix,
        )
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None
        assert claim["event_id"] == event_id
        assert claim["org_id"] == org_id
        assert claim["chain_sequence"] == chain
        assert claim["lease_generation"] == 1

        with checkpoint.connect() as connection:
            material = connection.execute(text("""
                SELECT *
                  FROM agency_os_checkpoint.read_audit_checkpoint_material(
                      :event_id, :token_hash, :worker_id, :generation
                  )
            """), {
                "event_id": event_id,
                "token_hash": hashlib.sha256(token).digest(),
                "worker_id": worker_id,
                "generation": claim["lease_generation"],
            }).mappings().one()

        assert material["org_id"] == org_id
        assert material["chain_sequence"] == chain
        assert material["head_sequence"] == chain
        assert len(bytes(material["event_hash"])) == 32
        assert len(bytes(material["head_hash"])) == 32
        with admin.connect() as connection:
            expected_created_at = connection.execute(text("""
                SELECT created_at FROM public.outbox_events WHERE id = :event_id
            """), {"event_id": event_id}).scalar_one()
        with checkpoint.connect() as connection:
            capability_created_at = connection.execute(text("""
                SELECT agency_os_checkpoint.read_audit_checkpoint_created_at(
                    :event_id, :token_hash, :worker_id, :generation
                )
            """), {
                "event_id": event_id,
                "token_hash": hashlib.sha256(token).digest(),
                "worker_id": worker_id,
                "generation": claim["lease_generation"],
            }).scalar_one()
        assert capability_created_at == expected_created_at
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()


def test_checkpoint_capability_rejects_event_substitution_and_stale_generation():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_a = audit_a = event_a = None
    org_b = audit_b = event_b = None
    token_a = token_b = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_a, audit_a, event_a, _ = _create_checkpoint_event(
            admin, suffix=f"{suffix}-a",
        )
        org_b, audit_b, event_b, _ = _create_checkpoint_event(
            admin, suffix=f"{suffix}-b",
        )
        token_a, claim_a = _claim(checkpoint, worker_id=worker_id)
        token_b, claim_b = _claim(checkpoint, worker_id=worker_id)
        assert claim_a is not None and claim_b is not None
        assert {claim_a["event_id"], claim_b["event_id"]} == {event_a, event_b}

        with checkpoint.connect() as connection:
            substituted = connection.execute(text("""
                SELECT count(*)
                  FROM agency_os_checkpoint.read_audit_checkpoint_material(
                      :event_id, :token_hash, :worker_id, :generation
                  )
            """), {
                "event_id": event_b,
                "token_hash": hashlib.sha256(token_a).digest(),
                "worker_id": worker_id,
                "generation": claim_a["lease_generation"],
            }).scalar_one()
            assert substituted == 0

        # Expire the first lease, reclaim the exact event, and prove the
        # previous generation cannot read or renew after the replacement.
        with admin.begin() as connection:
            connection.execute(text("""
                UPDATE agency_os_private.audit_checkpoint_capabilities
                   SET expires_at = clock_timestamp() - interval '1 second'
                 WHERE event_id = :event_id
            """), {"event_id": event_a})
            connection.execute(text("""
                UPDATE public.outbox_events
                   SET lease_expires_at = clock_timestamp() - interval '1 second'
                 WHERE id = :event_id
            """), {"event_id": event_a})

        with checkpoint.connect() as connection:
            expired_material = connection.execute(text("""
                SELECT count(*)
                  FROM agency_os_checkpoint.read_audit_checkpoint_material(
                      :event_id, :token_hash, :worker_id, :generation
                  )
            """), {
                "event_id": event_a,
                "token_hash": hashlib.sha256(token_a).digest(),
                "worker_id": worker_id,
                "generation": claim_a["lease_generation"],
            }).scalar_one()
            expired_renewal = connection.execute(text("""
                SELECT agency_os_checkpoint.renew_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation, 120
                )
            """), {
                "event_id": event_a,
                "token_hash": hashlib.sha256(token_a).digest(),
                "worker_id": worker_id,
                "generation": claim_a["lease_generation"],
            }).scalar_one()
        assert expired_material == 0
        assert expired_renewal is False

        token_new, claim_new = _claim(checkpoint, worker_id=worker_id)
        assert claim_new is not None
        assert claim_new["event_id"] == event_a
        assert claim_new["lease_generation"] == claim_a["lease_generation"] + 1

        with checkpoint.connect() as connection:
            old_material = connection.execute(text("""
                SELECT count(*)
                  FROM agency_os_checkpoint.read_audit_checkpoint_material(
                      :event_id, :token_hash, :worker_id, :generation
                  )
            """), {
                "event_id": event_a,
                "token_hash": hashlib.sha256(token_a).digest(),
                "worker_id": worker_id,
                "generation": claim_a["lease_generation"],
            }).scalar_one()
            old_renewal = connection.execute(text("""
                SELECT agency_os_checkpoint.renew_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation, 120
                )
            """), {
                "event_id": event_a,
                "token_hash": hashlib.sha256(token_a).digest(),
                "worker_id": worker_id,
                "generation": claim_a["lease_generation"],
            }).scalar_one()
        assert old_material == 0
        assert old_renewal is False
        assert len(token_new) == 32
    finally:
        _cleanup(admin, org_a, audit_a, event_a)
        _cleanup(admin, org_b, audit_b, event_b)
        checkpoint.dispose()
        admin.dispose()





def test_expired_exhausted_checkpoint_lease_dead_letters_and_invalidates_capability():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(
            admin, suffix=suffix,
        )
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None
        with admin.begin() as connection:
            connection.execute(text("""
                UPDATE public.outbox_events
                   SET attempts = max_attempts,
                       lease_expires_at = clock_timestamp() - interval '1 second'
                 WHERE id = :event_id
            """), {"event_id": event_id})
            connection.execute(text("""
                UPDATE agency_os_private.audit_checkpoint_capabilities
                   SET expires_at = clock_timestamp() - interval '1 second'
                 WHERE event_id = :event_id
            """), {"event_id": event_id})

        _claim(checkpoint, worker_id=worker_id)

        with admin.connect() as connection:
            event = connection.execute(text("""
                SELECT status, claimed_by, lease_expires_at
                  FROM public.outbox_events WHERE id = :event_id
            """), {"event_id": event_id}).mappings().one()
            capability = connection.execute(text("""
                SELECT invalidated_at
                  FROM agency_os_private.audit_checkpoint_capabilities
                 WHERE event_id = :event_id
            """), {"event_id": event_id}).mappings().one()
        assert event["status"] == "dead_letter"
        assert event["claimed_by"] is None
        assert event["lease_expires_at"] is None
        assert capability["invalidated_at"] is not None
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()



def test_checkpoint_completion_publishes_only_the_active_event_and_invalidates_capability():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    token = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(
            admin, suffix=suffix,
        )
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None

        with checkpoint.begin() as connection:
            completed = connection.execute(text("""
                SELECT agency_os_checkpoint.complete_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation
                )
            """), {
                "event_id": event_id,
                "token_hash": hashlib.sha256(token).digest(),
                "worker_id": worker_id,
                "generation": claim["lease_generation"],
            }).scalar_one()
        assert completed is True

        with admin.connect() as connection:
            event = connection.execute(text("""
                SELECT status, claimed_by, lease_expires_at, published_at
                  FROM public.outbox_events WHERE id = :event_id
            """), {"event_id": event_id}).mappings().one()
            capability = connection.execute(text("""
                SELECT invalidated_at, completed_at
                  FROM agency_os_private.audit_checkpoint_capabilities
                 WHERE event_id = :event_id
            """), {"event_id": event_id}).mappings().one()
        assert event["status"] == "published"
        assert event["claimed_by"] is None
        assert event["lease_expires_at"] is None
        assert event["published_at"] is not None
        assert capability["invalidated_at"] is not None
        assert capability["completed_at"] is not None
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()


def test_checkpoint_failure_requeues_with_bounded_backoff_and_safe_error_code():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    token = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(
            admin, suffix=suffix,
        )
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None

        with checkpoint.begin() as connection:
            state = connection.execute(text("""
                SELECT agency_os_checkpoint.fail_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation,
                    'provider_timeout', 2, 30
                )
            """), {
                "event_id": event_id,
                "token_hash": hashlib.sha256(token).digest(),
                "worker_id": worker_id,
                "generation": claim["lease_generation"],
            }).scalar_one()
        assert state == "pending"

        with admin.connect() as connection:
            event = connection.execute(text("""
                SELECT status, attempts, claimed_by, lease_expires_at,
                       available_at, last_error
                  FROM public.outbox_events WHERE id = :event_id
            """), {"event_id": event_id}).mappings().one()
            capability = connection.execute(text("""
                SELECT invalidated_at, completed_at
                  FROM agency_os_private.audit_checkpoint_capabilities
                 WHERE event_id = :event_id
            """), {"event_id": event_id}).mappings().one()
        assert event["status"] == "pending"
        assert event["attempts"] == 1
        assert event["claimed_by"] is None
        assert event["lease_expires_at"] is None
        assert event["available_at"] > datetime.now(timezone.utc)
        assert event["last_error"] == "CheckpointDeliveryError: provider_timeout"
        assert capability["invalidated_at"] is not None
        assert capability["completed_at"] is None
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()


def test_checkpoint_failure_dead_letters_after_attempt_budget_is_exhausted():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    token = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(
            admin, suffix=suffix,
        )
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None
        with admin.begin() as connection:
            connection.execute(text("""
                UPDATE public.outbox_events
                   SET attempts = max_attempts
                 WHERE id = :event_id
            """), {"event_id": event_id})

        with checkpoint.begin() as connection:
            state = connection.execute(text("""
                SELECT agency_os_checkpoint.fail_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation,
                    'provider_permanent_failure', 2, 30
                )
            """), {
                "event_id": event_id,
                "token_hash": hashlib.sha256(token).digest(),
                "worker_id": worker_id,
                "generation": claim["lease_generation"],
            }).scalar_one()
        assert state == "dead_letter"

        with admin.connect() as connection:
            event = connection.execute(text("""
                SELECT status, claimed_by, lease_expires_at
                  FROM public.outbox_events WHERE id = :event_id
            """), {"event_id": event_id}).mappings().one()
        assert event["status"] == "dead_letter"
        assert event["claimed_by"] is None
        assert event["lease_expires_at"] is None
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()



def test_concurrent_checkpoint_claims_never_issue_the_same_event_twice():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(
            admin, suffix=suffix,
        )
        worker_ids = (
            f"checkpoint-worker-a-{suffix}",
            f"checkpoint-worker-b-{suffix}",
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(_claim, checkpoint, worker_id=worker_id)
                for worker_id in worker_ids
            ]
            results = [future.result(timeout=15) for future in futures]

        claimed_event_ids = [
            claim["event_id"] for _, claim in results if claim is not None
        ]
        assert claimed_event_ids.count(event_id) == 1
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()



def test_workspace_worker_cannot_claim_organization_checkpoint_event():
    # The regular worker role must never gain these organization-wide RPCs.
    worker_url = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
    if not worker_url:
        pytest.skip("Requires the isolated agency_os_worker role")
    engine = create_engine(worker_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.claim_audit_checkpoint(
                          'ordinary-worker', :token_hash, 120
                      )
                """), {"token_hash": bytes(32)})
            connection.rollback()

            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    SELECT agency_os_checkpoint.complete_audit_checkpoint(
                        '00000000-0000-0000-0000-000000000000',
                        :token_hash, 'ordinary-worker', 1
                    )
                """), {"token_hash": bytes(32)})
            connection.rollback()

            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    SELECT agency_os_checkpoint.fail_audit_checkpoint(
                        '00000000-0000-0000-0000-000000000000',
                        :token_hash, 'ordinary-worker', 1,
                        'test_failure', 1, 10
                    )
                """), {"token_hash": bytes(32)})
            connection.rollback()
    finally:
        engine.dispose()


def _cleanup(admin, org_id, audit_id, event_id):
    if not org_id:
        return
    with admin.begin() as connection:
        if event_id:
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_checkpoint_capabilities
                 WHERE event_id = :event_id
            """), {"event_id": event_id})
            connection.execute(text(
                "DELETE FROM public.outbox_events WHERE id = :event_id"
            ), {"event_id": event_id})
        if audit_id:
            connection.execute(text("""
                DELETE FROM agency_os_private.audit_event_chain
                 WHERE event_id = :event_id
            """), {"event_id": audit_id})
            connection.execute(text("""
                DELETE FROM public.audit_events WHERE id = :event_id
            """), {"event_id": audit_id})
        connection.execute(text("""
            DELETE FROM agency_os_private.audit_event_chain_heads
             WHERE org_id = :org_id
               AND NOT EXISTS (
                   SELECT 1 FROM agency_os_private.audit_event_chain
                    WHERE org_id = :org_id
               )
        """), {"org_id": org_id})
        connection.execute(text(
            "DELETE FROM public.organizations WHERE id = :org_id"
        ), {"org_id": org_id})


def test_checkpoint_completion_retry_is_idempotent_after_lost_ack_response():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(
            admin, suffix=suffix,
        )
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None
        args = {
            "event_id": event_id,
            "token_hash": hashlib.sha256(token).digest(),
            "worker_id": worker_id,
            "generation": claim["lease_generation"],
        }
        with checkpoint.begin() as connection:
            first = connection.execute(text("""
                SELECT agency_os_checkpoint.complete_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation
                )
            """), args).scalar_one()
        assert first is True

        # Simulate the DB commit succeeding while the worker loses the response.
        with checkpoint.begin() as connection:
            retry = connection.execute(text("""
                SELECT agency_os_checkpoint.complete_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation
                )
            """), args).scalar_one()
        assert retry is True
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()


def test_checkpoint_failure_retry_is_idempotent_after_lost_ack_response():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(
            admin, suffix=suffix,
        )
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None
        args = {
            "event_id": event_id,
            "token_hash": hashlib.sha256(token).digest(),
            "worker_id": worker_id,
            "generation": claim["lease_generation"],
        }
        with checkpoint.begin() as connection:
            first = connection.execute(text("""
                SELECT agency_os_checkpoint.fail_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation,
                    'provider_timeout', 2, 30
                )
            """), args).scalar_one()
        assert first == "pending"

        with admin.connect() as connection:
            before = connection.execute(text("""
                SELECT status, attempts, available_at, last_error
                  FROM public.outbox_events WHERE id = :event_id
            """), {"event_id": event_id}).mappings().one()

        # The retry must report the persisted outcome, not schedule a second
        # failure or consume another attempt after a lost DB response.
        with checkpoint.begin() as connection:
            retry = connection.execute(text("""
                SELECT agency_os_checkpoint.fail_audit_checkpoint(
                    :event_id, :token_hash, :worker_id, :generation,
                    'provider_timeout', 2, 30
                )
            """), args).scalar_one()
        assert retry == "pending"

        with admin.connect() as connection:
            after = connection.execute(text("""
                SELECT status, attempts, available_at, last_error
                  FROM public.outbox_events WHERE id = :event_id
            """), {"event_id": event_id}).mappings().one()
        assert after == before
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()


def test_checkpoint_snapshot_rpc_recomputes_chain_without_exposing_audit_payloads():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, chain_sequence = _create_checkpoint_event(
            admin, suffix=suffix,
        )
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None

        # The request is deliberately stale: append another audit event after
        # the claim and require the snapshot RPC to coalesce to the current head.
        later_audit_id = str(uuid.uuid4())
        with admin.begin() as connection:
            connection.execute(text("""
                INSERT INTO public.audit_events (
                    id, org_id, workspace_id, actor_user_id, event_type,
                    resource_type, resource_id, payload, created_at
                ) VALUES (
                    :id, :org_id, NULL, NULL, 'test.audit_checkpoint.followup',
                    'test', :resource_id, CAST(:payload AS json), clock_timestamp()
                )
            """), {
                "id": later_audit_id,
                "org_id": org_id,
                "resource_id": later_audit_id,
                "payload": '{"synthetic":true}',
            })
        with admin.connect() as connection:
            latest_sequence = connection.execute(text("""
                SELECT chain_sequence
                  FROM agency_os_private.audit_event_chain
                 WHERE event_id = :event_id
            """), {"event_id": later_audit_id}).scalar_one()

        args = {
            "event_id": event_id,
            "token_hash": hashlib.sha256(token).digest(),
            "worker_id": worker_id,
            "generation": claim["lease_generation"],
        }

        with checkpoint.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            with connection.begin():
                snapshot = connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.verify_audit_checkpoint_snapshot(
                          :event_id, :token_hash, :worker_id, :generation
                      )
                """), args).mappings().one()
        assert snapshot["org_id"] == org_id
        assert snapshot["checkpoint_sequence"] == latest_sequence
        assert snapshot["head_sequence"] == latest_sequence
        assert snapshot["checkpoint_sequence"] > claim["chain_sequence"]
        assert snapshot["event_created_at"].tzinfo is not None
        assert snapshot["chain_valid"] is True
        assert len(bytes(snapshot["checkpoint_hash"])) == 32
        assert len(bytes(snapshot["head_hash"])) == 32
        assert "payload" not in snapshot.keys()
        assert "event_type" not in snapshot.keys()

        # Corrupting the private ledger hash must make the verification
        # RPC fail closed even when the source audit event is unchanged.
        with admin.begin() as connection:
            connection.execute(text("""
                UPDATE agency_os_private.audit_event_chain
                   SET event_hash = :tampered_hash
                 WHERE event_id = :audit_id
            """), {
                "tampered_hash": bytes(32),
                "audit_id": audit_id,
            })

        with checkpoint.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            with connection.begin():
                tampered = connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.verify_audit_checkpoint_snapshot(
                          :event_id, :token_hash, :worker_id, :generation
                      )
                """), args).mappings().one()
        assert tampered["chain_valid"] is False
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()


def test_checkpoint_snapshot_rpc_requires_stable_transaction_isolation():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(admin, suffix=suffix)
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None
        with checkpoint.begin() as connection:
            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.verify_audit_checkpoint_snapshot(
                          :event_id, :token_hash, :worker_id, :generation
                      )
                """), {
                    "event_id": event_id,
                    "token_hash": hashlib.sha256(token).digest(),
                    "worker_id": worker_id,
                    "generation": claim["lease_generation"],
                }).mappings().all()
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()


def test_checkpoint_snapshot_rpc_rejects_expired_capability():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(admin, suffix=suffix)
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None
        args = {
            "event_id": event_id,
            "token_hash": hashlib.sha256(token).digest(),
            "worker_id": worker_id,
            "generation": claim["lease_generation"],
        }
        with admin.begin() as connection:
            connection.execute(text("""
                UPDATE agency_os_private.audit_checkpoint_capabilities
                   SET expires_at = now() - interval '1 second'
                 WHERE event_id = :event_id
            """), {"event_id": event_id})
        with checkpoint.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            with connection.begin():
                result = connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.verify_audit_checkpoint_snapshot(
                          :event_id, :token_hash, :worker_id, :generation
                      )
                """), args).mappings().all()
        assert result == []
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()


def test_checkpoint_snapshot_rpc_rejects_cross_event_capability_substitution():
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    first = second = None
    org1 = audit1 = event1 = org2 = audit2 = event2 = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org1, audit1, event1, _ = _create_checkpoint_event(admin, suffix=f"{suffix}-one")
        org2, audit2, event2, _ = _create_checkpoint_event(admin, suffix=f"{suffix}-two")
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None
        claimed_event_id = claim["event_id"]
        substituted_event_id = event2 if claimed_event_id == event1 else event1
        assert substituted_event_id != claimed_event_id
        with checkpoint.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            with connection.begin():
                result = connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.verify_audit_checkpoint_snapshot(
                          :event_id, :token_hash, :worker_id, :generation
                      )
                """), {
                    "event_id": substituted_event_id,
                    "token_hash": hashlib.sha256(token).digest(),
                    "worker_id": worker_id,
                    "generation": claim["lease_generation"],
                }).mappings().all()
        assert result == []
    finally:
        _cleanup(admin, org1, audit1, event1)
        _cleanup(admin, org2, audit2, event2)
        checkpoint.dispose()
        admin.dispose()


@pytest.mark.parametrize(
    "tamper_sql",
    [
        "DELETE FROM agency_os_private.audit_event_chain WHERE event_id = :audit_id",
        "UPDATE agency_os_private.audit_event_chain SET event_hash = :bad_hash WHERE event_id = :audit_id",
        "UPDATE agency_os_private.audit_event_chain_heads SET last_hash = :bad_hash WHERE org_id = :org_id",
    ],
    ids=["missing-chain-entry", "altered-chain-hash", "head-hash-mismatch"],
)
def test_checkpoint_snapshot_rpc_rejects_chain_ledger_and_head_tampering(tamper_sql):
    admin, checkpoint = _engines()
    suffix = uuid.uuid4().hex
    org_id = audit_id = event_id = None
    worker_id = f"checkpoint-worker-{suffix}"
    try:
        org_id, audit_id, event_id, _ = _create_checkpoint_event(admin, suffix=suffix)
        token, claim = _claim(checkpoint, worker_id=worker_id)
        assert claim is not None
        parameters = {"audit_id": audit_id, "org_id": org_id}
        if ":bad_hash" in tamper_sql:
            parameters["bad_hash"] = bytes([0xA5]) * 32
        with admin.begin() as connection:
            connection.execute(text(tamper_sql), parameters)

        with checkpoint.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            with connection.begin():
                result = connection.execute(text("""
                    SELECT *
                      FROM agency_os_checkpoint.verify_audit_checkpoint_snapshot(
                          :event_id, :token_hash, :worker_id, :generation
                      )
                """), {
                    "event_id": event_id,
                    "token_hash": hashlib.sha256(token).digest(),
                    "worker_id": worker_id,
                    "generation": claim["lease_generation"],
                }).mappings().one()
        assert result["chain_valid"] is False
    finally:
        _cleanup(admin, org_id, audit_id, event_id)
        checkpoint.dispose()
        admin.dispose()
