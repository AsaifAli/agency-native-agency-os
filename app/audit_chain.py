"""Read-only verification for the PostgreSQL audit event hash chain.

Run with a trusted migration/security database connection. Runtime app and
worker roles intentionally cannot read the private chain ledger.
"""

from sqlalchemy import text


_CHAIN_ROWS = text("""
    SELECT
        c.org_id AS chain_org_id,
        c.chain_sequence,
        c.event_id,
        c.previous_hash,
        c.event_hash,
        c.serialization_version,
        e.id AS stored_event_id,
        e.org_id AS event_org_id,
        e.workspace_id,
        e.actor_user_id,
        e.event_type,
        e.resource_type,
        e.resource_id,
        e.payload,
        e.created_at,
        CASE WHEN e.id IS NULL THEN NULL ELSE
            agency_os_private.audit_event_digest(
                c.serialization_version, e.org_id, c.chain_sequence,
                c.previous_hash, e.id, e.workspace_id, e.actor_user_id,
                e.event_type, e.resource_type, e.resource_id, e.payload, e.created_at
            )
        END AS recomputed_hash
    FROM agency_os_private.audit_event_chain AS c
    LEFT JOIN public.audit_events AS e ON e.id = c.event_id
    WHERE c.org_id = :org_id
    ORDER BY c.chain_sequence
""")

_MISSING_CHAIN_ROWS = text("""
    SELECT e.id
      FROM public.audit_events AS e
      LEFT JOIN agency_os_private.audit_event_chain AS c
        ON c.event_id = e.id
     WHERE e.org_id = :org_id
       AND c.event_id IS NULL
     ORDER BY e.created_at, e.id
""")

_HEAD_ROW = text("""
    SELECT last_sequence, last_hash
      FROM agency_os_private.audit_event_chain_heads
     WHERE org_id = :org_id
""")


def verify_audit_chain(connection, org_id: str) -> dict:
    """Recompute one organization's chain and return structured failures.

    A valid result establishes internal consistency only. It is not proof
    against a database superuser unless compared with a trusted external
    checkpoint retained outside this database.
    """
    if not isinstance(org_id, str) or not org_id.strip():
        raise ValueError("org_id must be a non-empty string")

    rows = connection.execute(_CHAIN_ROWS, {"org_id": org_id}).mappings().all()
    failures: list[dict] = []
    previous_hash = bytes(32)
    expected_sequence = 1

    for row in rows:
        event_id = row["event_id"]
        sequence = row["chain_sequence"]
        stored_previous = bytes(row["previous_hash"])
        stored_hash = bytes(row["event_hash"])

        if sequence != expected_sequence:
            failures.append({
                "code": "SEQUENCE_GAP",
                "event_id": event_id,
                "expected": expected_sequence,
                "actual": sequence,
            })
        if stored_previous != previous_hash:
            failures.append({
                "code": "PREVIOUS_HASH_MISMATCH",
                "event_id": event_id,
                "sequence": sequence,
            })
        if row["stored_event_id"] is None:
            failures.append({"code": "EVENT_MISSING", "event_id": event_id})
        elif row["event_org_id"] != row["chain_org_id"]:
            failures.append({"code": "EVENT_ORG_MISMATCH", "event_id": event_id})
        elif row["serialization_version"] != 1:
            failures.append({
                "code": "UNSUPPORTED_SERIALIZATION_VERSION",
                "event_id": event_id,
                "version": row["serialization_version"],
            })
        elif bytes(row["recomputed_hash"]) != stored_hash:
            failures.append({
                "code": "EVENT_HASH_MISMATCH",
                "event_id": event_id,
                "sequence": sequence,
            })

        previous_hash = stored_hash
        expected_sequence += 1

    missing_events = connection.execute(
        _MISSING_CHAIN_ROWS, {"org_id": org_id}
    ).scalars().all()
    for event_id in missing_events:
        failures.append({"code": "CHAIN_ENTRY_MISSING", "event_id": event_id})

    head = connection.execute(_HEAD_ROW, {"org_id": org_id}).mappings().first()
    if rows and head is None:
        failures.append({"code": "CHAIN_HEAD_MISSING", "org_id": org_id})
    elif head is not None and not rows:
        failures.append({"code": "CHAIN_HEAD_WITHOUT_EVENTS", "org_id": org_id})
    elif rows and head is not None:
        last_row = rows[-1]
        if head["last_sequence"] != last_row["chain_sequence"]:
            failures.append({
                "code": "CHAIN_HEAD_SEQUENCE_MISMATCH",
                "expected": last_row["chain_sequence"],
                "actual": head["last_sequence"],
            })
        if bytes(head["last_hash"]) != bytes(last_row["event_hash"]):
            failures.append({"code": "CHAIN_HEAD_HASH_MISMATCH", "org_id": org_id})

    return {
        "org_id": org_id,
        "valid": not failures,
        "checked_events": len(rows),
        "head_sequence": head["last_sequence"] if head is not None else 0,
        "head_hash": bytes(head["last_hash"]).hex() if head is not None else None,
        "failures": failures,
        "checkpoint_verified": False,
        "checkpoint_status": "unconfigured",
    }
