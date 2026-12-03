"""Read-only verification for the PostgreSQL audit event hash chain."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

_ZERO_HASH = bytes(32)
_SERIALIZATION_VERSION = 1

_VERIFY_SQL = text("""
    SELECT
        c.org_id AS chain_org_id,
        c.event_id AS chain_event_id,
        e.id AS stored_event_id,
        COALESCE(e.id, c.event_id) AS event_id,
        c.chain_sequence,
        c.previous_hash,
        c.event_hash,
        c.serialization_version,
        e.org_id AS event_org_id,
        e.workspace_id,
        e.actor_user_id,
        e.event_type,
        e.resource_type,
        e.resource_id,
        e.payload,
        e.created_at,
        CASE WHEN e.id IS NULL OR c.event_id IS NULL THEN NULL ELSE
            pg_catalog.sha256(pg_catalog.convert_to(
                pg_catalog.jsonb_build_array(
                    c.serialization_version, e.org_id, c.chain_sequence,
                    pg_catalog.encode(c.previous_hash, 'hex'), e.id,
                    e.workspace_id, e.actor_user_id, e.event_type,
                    e.resource_type, e.resource_id, e.payload::jsonb,
                    pg_catalog.to_char(
                        e.created_at AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
                    )
                )::text, 'UTF8'
            ))
        END AS recomputed_hash
    FROM agency_os_private.audit_event_chain AS c
    FULL OUTER JOIN public.audit_events AS e
      ON c.event_id = e.id AND c.org_id = e.org_id
    WHERE c.org_id = :org_id OR e.org_id = :org_id
    ORDER BY c.chain_sequence NULLS LAST, e.created_at NULLS LAST,
             COALESCE(e.id, c.event_id)
""")

_HEAD_SQL = text("""
    SELECT last_sequence, last_hash
      FROM agency_os_private.audit_event_chain_heads
     WHERE org_id = :org_id
""")


def verify_audit_chain(connection: Connection, org_id: str) -> dict:
    """Recompute one organization's chain and report missing/orphaned evidence.

    A valid local chain establishes internal consistency only. It is not proof
    against a database superuser unless compared with an independently
    retained signed checkpoint. Runtime app/worker roles cannot read the
    private ledger; use a trusted security/migration connection.
    """
    if not isinstance(org_id, str) or not org_id.strip():
        raise ValueError("org_id must be a non-empty string")

    rows = connection.execute(_VERIFY_SQL, {"org_id": org_id}).mappings().all()
    head = connection.execute(_HEAD_SQL, {"org_id": org_id}).mappings().first()
    failures: list[dict] = []
    expected_sequence = 1
    previous_hash = _ZERO_HASH
    checked_events = 0
    chain_entries = 0
    final_sequence = 0
    final_hash = _ZERO_HASH

    for row in rows:
        event_id = row["event_id"]
        sequence = row["chain_sequence"]

        if sequence is None:
            failures.append({"code": "MISSING_CHAIN_ENTRY", "event_id": event_id})
            continue

        chain_entries += 1
        if sequence != expected_sequence:
            failures.append({
                "code": "SEQUENCE_GAP", "event_id": event_id,
                "expected": expected_sequence, "actual": sequence,
            })

        stored_previous = bytes(row["previous_hash"])
        stored_hash = bytes(row["event_hash"])
        if stored_previous != previous_hash:
            failures.append({
                "code": "PREVIOUS_HASH_MISMATCH",
                "event_id": event_id, "sequence": sequence,
            })

        if row["stored_event_id"] is None:
            failures.append({"code": "ORPHANED_CHAIN_ENTRY", "event_id": event_id})
        elif row["event_org_id"] != row["chain_org_id"]:
            failures.append({"code": "EVENT_ORG_MISMATCH", "event_id": event_id})
        elif row["serialization_version"] != _SERIALIZATION_VERSION:
            failures.append({
                "code": "UNSUPPORTED_SERIALIZATION_VERSION",
                "event_id": event_id, "actual": row["serialization_version"],
            })
        elif bytes(row["recomputed_hash"]) != stored_hash:
            failures.append({
                "code": "EVENT_HASH_MISMATCH",
                "event_id": event_id, "sequence": sequence,
            })
        else:
            checked_events += 1

        previous_hash = stored_hash
        final_sequence = sequence
        final_hash = stored_hash
        expected_sequence = sequence + 1

    if chain_entries and head is None:
        failures.append({"code": "CHAIN_HEAD_MISSING"})
    elif head is not None:
        if head["last_sequence"] != final_sequence:
            failures.append({
                "code": "CHAIN_HEAD_SEQUENCE_MISMATCH",
                "expected": final_sequence, "actual": head["last_sequence"],
            })
        if bytes(head["last_hash"]) != final_hash:
            failures.append({"code": "CHAIN_HEAD_HASH_MISMATCH"})

    return {
        "valid": not failures,
        "org_id": org_id,
        "checked_events": checked_events,
        "chain_entries": chain_entries,
        "head_sequence": head["last_sequence"] if head is not None else 0,
        "head_hash": bytes(head["last_hash"]).hex() if head is not None else None,
        "failures": failures,
        "checkpoint_verified": False,
        "checkpoint_status": "unconfigured",
    }


_CHECKPOINT_PREFIX_SQL = text("""
    SELECT event_hash, serialization_version
      FROM agency_os_private.audit_event_chain
     WHERE org_id = :org_id
       AND chain_sequence = :sequence
""")


def read_audit_chain_checkpoint_snapshot(
    connection: Connection,
    org_id: str,
    *,
    checkpoint_sequence: int,
) -> dict:
    """Return a verified local-chain prefix from one stable PostgreSQL snapshot.

    The caller must open an explicit REPEATABLE READ or SERIALIZABLE
    transaction on a trusted security connection before calling this helper.
    Runtime app/worker roles cannot read the private chain. The function
    recomputes the full local chain and reads the exact prefix hash within the
    same transaction, so the result cannot combine different committed heads.

    This is still only local database evidence. The caller must separately
    verify the signed checkpoint and compare the returned fields.
    """
    if not isinstance(org_id, str) or not org_id.strip():
        raise ValueError("org_id must be a non-empty string")
    if isinstance(checkpoint_sequence, bool) or not isinstance(checkpoint_sequence, int):
        raise ValueError("checkpoint_sequence must be an integer")
    if checkpoint_sequence < 1:
        raise ValueError("checkpoint_sequence must be positive")
    if not connection.in_transaction():
        raise RuntimeError(
            "checkpoint comparison requires an active REPEATABLE READ transaction"
        )

    isolation_level = connection.execute(
        text("SHOW transaction_isolation")
    ).scalar_one()
    if str(isolation_level).lower() not in {"repeatable read", "serializable"}:
        raise RuntimeError(
            "checkpoint comparison requires REPEATABLE READ or SERIALIZABLE isolation"
        )

    local = verify_audit_chain(connection, org_id)
    if not local["valid"]:
        return {
            "status": "local_chain_invalid",
            "org_id": org_id,
            "database_head_sequence": local["head_sequence"],
            "database_head_hash": local["head_hash"],
            "database_hash_at_checkpoint": None,
            "database_serialization_version": None,
            "failures": local["failures"],
        }

    prefix = connection.execute(
        _CHECKPOINT_PREFIX_SQL,
        {"org_id": org_id, "sequence": checkpoint_sequence},
    ).mappings().first()

    return {
        "status": "snapshot_verified",
        "org_id": org_id,
        "database_head_sequence": local["head_sequence"],
        "database_head_hash": local["head_hash"],
        "database_hash_at_checkpoint": (
            bytes(prefix["event_hash"]).hex() if prefix is not None else None
        ),
        "database_serialization_version": (
            prefix["serialization_version"] if prefix is not None else _SERIALIZATION_VERSION
        ),
        "failures": [],
    }
