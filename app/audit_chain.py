"""Read-only verification for the PostgreSQL audit event hash chain."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

_ZERO_HASH = bytes(32)
_SERIALIZATION_VERSION = 1

_VERIFY_SQL = text("""
    SELECT e.id AS event_id, c.chain_sequence, c.previous_hash,
           c.event_hash, c.serialization_version,
           CASE WHEN c.event_id IS NULL THEN NULL ELSE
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
      FROM public.audit_events AS e
      LEFT JOIN agency_os_private.audit_event_chain AS c
        ON c.event_id = e.id AND c.org_id = e.org_id
     WHERE e.org_id = :org_id
     ORDER BY c.chain_sequence NULLS LAST, e.created_at, e.id
""")

_HEAD_SQL = text("""
    SELECT last_sequence, last_hash
      FROM agency_os_private.audit_event_chain_heads
     WHERE org_id = :org_id
""")


def verify_audit_chain(connection: Connection, org_id: str) -> dict:
    """Recompute an organization's chain using the database's canonical JSONB.

    Use a trusted read connection with access to agency_os_private. This is an
    internal verification primitive, not an HTTP authorization boundary.
    A valid local chain is not an independently retained signed checkpoint.
    """
    if not isinstance(org_id, str) or not org_id.strip():
        raise ValueError("org_id must be a non-empty string")

    rows = connection.execute(_VERIFY_SQL, {"org_id": org_id}).mappings().all()
    head = connection.execute(_HEAD_SQL, {"org_id": org_id}).mappings().first()
    failures: list[dict] = []
    expected_sequence = 1
    previous_hash = _ZERO_HASH
    checked_events = 0
    final_sequence = 0
    final_hash = _ZERO_HASH

    for row in rows:
        event_id = row["event_id"]
        sequence = row["chain_sequence"]
        if sequence is None:
            failures.append({"code": "MISSING_CHAIN_ENTRY", "event_id": event_id})
            continue

        checked_events += 1
        if sequence != expected_sequence:
            failures.append({
                "code": "SEQUENCE_GAP", "event_id": event_id,
                "expected": expected_sequence, "actual": sequence,
            })
        stored_previous = bytes(row["previous_hash"])
        if stored_previous != previous_hash:
            failures.append({
                "code": "PREVIOUS_HASH_MISMATCH",
                "event_id": event_id, "sequence": sequence,
            })

        if row["serialization_version"] != _SERIALIZATION_VERSION:
            failures.append({
                "code": "UNSUPPORTED_SERIALIZATION_VERSION",
                "event_id": event_id, "actual": row["serialization_version"],
            })
        elif bytes(row["recomputed_hash"]) != bytes(row["event_hash"]):
            failures.append({
                "code": "EVENT_HASH_MISMATCH",
                "event_id": event_id, "sequence": sequence,
            })

        previous_hash = bytes(row["event_hash"])
        final_sequence = sequence
        final_hash = previous_hash
        expected_sequence = sequence + 1

    if rows and head is None:
        failures.append({"code": "CHAIN_HEAD_MISSING"})
    elif head is not None:
        if head["last_sequence"] != final_sequence:
            failures.append({
                "code": "CHAIN_HEAD_SEQUENCE_MISMATCH",
                "expected": final_sequence, "actual": head["last_sequence"],
            })
        if bytes(head["last_hash"]) != final_hash:
            failures.append({"code": "CHAIN_HEAD_HASH_MISMATCH"})
    if not rows and head is not None and head["last_sequence"] != 0:
        failures.append({
            "code": "CHAIN_HEAD_SEQUENCE_MISMATCH",
            "expected": 0, "actual": head["last_sequence"],
        })

    return {
        "valid": not failures,
        "org_id": org_id,
        "checked_events": checked_events,
        "head_sequence": head["last_sequence"] if head is not None else 0,
        "failures": failures,
    }
