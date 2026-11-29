# Audit event chain design (ADR)

**Status:** Database-local chain and verifier implemented; independent signed checkpoints are not implemented. Production readiness remains NO-GO for tamper-evidence against privileged database rewrites.
**Scope:** Issue #77 — cryptographic tamper-evident audit event chaining and verification.

## Existing boundary

`audit_events` remains append-only for ordinary application and worker roles. A database-local companion ledger now stores per-organization sequence numbers, previous hashes, event hashes, and chain heads. The verifier recomputes the ledger against retained event rows and reports missing/orphaned evidence. A database superuser can still rewrite both event and local ledger state; independent signed checkpoints are not configured, so this is not yet proof against privileged database rewriting.

## Security goals and threat model

The chain must detect accidental or privileged modification of retained audit history when a trusted checkpoint created before the modification is available outside the database.

The database is not its own trust anchor. A database superuser or the trusted migration/table-owner role may rewrite private chain metadata, triggers, and local verifier output. The migration role is also database/schema owner in the current bootstrap configuration. The append-only event trigger rejects direct UPDATE/DELETE while enabled, but `agency_os_migrator` owns the database objects and can disable that trigger before rewriting `audit_events`. The migrator can also rewrite the private ledger. The local verifier detects an event rewrite when the corresponding chain hash is left unchanged; only an independently retained signed checkpoint can reliably detect coordinated privileged rewrites. Consequently, a hash chain or a chain-head row stored only in the same database is insufficient evidence against a database-superuser attacker.

The design does not claim to prevent a superuser from changing the live database. It aims to make such rewriting detectable against independently retained checkpoints.

## Proposed event-chain format

Maintain one independent monotonically increasing sequence per organization in a companion ledger under `agency_os_private`, keyed to the immutable `audit_events.id`. Do **not** add or backfill hash columns on `audit_events`: its append-only trigger rejects UPDATE while enabled, including direct DML by the non-superuser table owner. Because that owner can disable the trigger, this is a guardrail against ordinary DML—not a security boundary against a compromised migration role. The private chain-entry row stores:

- `event_id` (unique event identifier; deliberately no foreign key to `public.audit_events`, so a privileged deletion leaves an orphaned chain entry that the verifier can report)
- `org_id`
- `chain_sequence BIGINT NOT NULL`
- `previous_hash BYTEA NOT NULL` (32 bytes; genesis uses a fixed all-zero value)
- `event_hash BYTEA NOT NULL` (32 bytes)
- `serialization_version SMALLINT NOT NULL`

A separate private per-organization head table stores the latest sequence and hash. Both tables are inaccessible to app/worker roles; a database trigger owns append and head advancement. The current migration role (`agency_os_migrator`) owns the private chain tables and the SECURITY DEFINER trigger function, so it is a trusted privileged principal that can directly rewrite the local ledger. The append-only audit-event trigger rejects direct UPDATE/DELETE while enabled, but the owning migration role can disable it and then rewrite `audit_events`. The migrator can also rewrite the private ledger, so the local chain is not independently tamper-proof against a malicious or compromised migrator. Restrict migration credentials to controlled maintenance, keep them out of runtime services, and treat the migration role and database superusers as inside the privileged-database threat boundary.

The hash input is a versioned canonical serialization of the immutable event fields, sequence, and previous hash:

`SHA256(UTF8(canonical_json_v1([version, org_id, sequence, previous_hash_hex, id, workspace_id, actor_user_id, event_type, resource_type, resource_id, payload, created_at_utc])))`

Canonicalization must be specified in code and migration tests, including UTC timestamp precision, null handling, Unicode, JSON object ordering, numeric representation, and escaping. The serialization version is part of the hashed input so a future format change cannot silently reinterpret historical events.

## Database write boundary

Use the existing `agency_os_private` schema for chain entries, per-organization chain heads, and SECURITY DEFINER trigger functions. A trigger on `public.audit_events` INSERT appends the companion chain row and advances the head in the same transaction. The event trigger must:

1. Ensure a head row exists for the event organization.
2. Lock that organization’s head row with `SELECT ... FOR UPDATE`.
3. Allocate the next sequence and read the previous hash.
4. Compute the event hash inside the database boundary.
5. Overwrite caller-supplied chain metadata rather than trusting it.
6. Insert/update the chain head in the same transaction as the event row.

The application and worker roles must not have direct privileges on private chain tables or functions that mutate them. The migration role is intentionally trusted to own and administer this ledger; PostgreSQL object owners necessarily retain direct mutation authority. The trigger function must use a fixed safe `search_path`, be owned by the trusted migration role, and have EXECUTE revoked from PUBLIC and runtime roles where appropriate. Existing row-level security remains responsible for tenant authorization; the trigger is not a substitute for RLS.

The current migration uses PostgreSQL's built-in `pg_catalog.sha256(bytea)` binary-string function and CI runs PostgreSQL 16. Confirm the declared minimum supported PostgreSQL version before production rollout. Do not silently fall back to application-supplied hashes if the database primitive is unavailable. The `pgcrypto` extension is not required for SHA-256 and should not be installed solely for this feature.

## Verification

Provide a read-only verifier that recomputes each organization’s chain in sequence order and reports structured failures for:

- sequence gaps, duplicates, or reordering;
- previous-hash mismatch;
- event-hash mismatch after payload or immutable-field mutation;
- missing events or a chain head that does not match the final event;
- events whose organization or workspace binding is inconsistent with the authorized scope.

The verifier must distinguish a valid chain from a verified checkpoint. A chain that recomputes successfully without a previously trusted checkpoint proves only internal consistency of the current database contents.

## Independent checkpoints

Export signed checkpoint records containing at minimum organization ID, highest committed sequence, head hash, serialization version, checkpoint timestamp, and signing-key identifier. Sign them using a key held outside PostgreSQL and outside application/worker database credentials. Retain checkpoints in an independently administered immutable or append-only destination.

Checkpoint verification must compare the stored checkpoint with the database chain at the exact sequence. A rewritten database whose history no longer matches a retained checkpoint must fail verification. Checkpoint creation must be idempotent and monotonic; an older or conflicting checkpoint must never replace a newer trusted checkpoint.

No cloud storage provider, KMS, key, or immutable-retention capability is assumed in this repository. The external checkpoint adapter must remain unconfigured and report that checkpoint verification is unavailable until an operator supplies and tests a concrete destination and signing-key integration. Never store signing keys in prompts, source control, ordinary application settings, or the same database being verified.

## Migration and operational safety

- Use a forward-only migration; do not drop, update, or rewrite existing audit events.
- Create the private companion tables, backfill chain entries for historical events in deterministic per-organization order (created_at, then event ID), and record the backfill boundary.
- Prevent concurrent audit inserts during the backfill/trigger cutover with an explicit, bounded `SHARE ROW EXCLUSIVE` table lock in the migration transaction. This blocks writes while allowing ordinary reads; validate expected lock duration and table size before production rollout.
- Install the INSERT-chain trigger only after historical backfill completes. If backfill cannot complete safely within the migration window, stop and design a resumable, dual-write cutover rather than weakening append-only protection.
- Preserve the current append-only trigger and strengthen it; do not create an UPDATE/DELETE path for application or worker roles.
- Ensure chain metadata cannot be modified by app/worker roles, including direct SQL attempts.
- Test upgrade from the current schema, restore from backup, interrupted backfill recovery, and serialization-version compatibility.
- Key rotation must support multiple active/retired verification keys and must not invalidate already signed checkpoints. Rotation and recovery procedures must be tested before release.
- Do not apply migrations to production or enable claims of cryptographic tamper evidence until all required tests and independent checkpoint operations pass.

## Required test matrix

1. Concurrent inserts into one organization produce a contiguous sequence and a valid chain.
2. Concurrent inserts into different organizations do not serialize unnecessarily or cross-contaminate chains.
3. A caller cannot choose sequence, previous hash, or event hash.
4. Application and worker direct SELECT/INSERT/UPDATE/DELETE attempts against the private ledger remain denied. The migration role is a trusted owner and can mutate its local ledger or disable the append-only trigger to rewrite `audit_events`. Tests verify ordinary direct DML is blocked while the trigger is enabled and that the local verifier detects an event rewrite when the chain is not recomputed; external signed checkpoints are required to detect coordinated privileged rewrites.
5. Payload, immutable-column, hash, previous-hash, sequence, deletion, and reorder tampering are detected by the verifier.
6. A database-superuser rewrite that recomputes the local chain is still detected against a retained external checkpoint.
7. Checkpoint rollback, replacement, wrong organization, wrong sequence, wrong serialization version, and invalid signature are rejected.
8. RLS/workspace isolation remains intact for event writes and verification reads.
9. Existing audit payload sanitization and size bounds remain enforced.
10. Migration upgrade, backfill resume, backup restore, and key rotation are covered by PostgreSQL integration tests.

## Release gate

The database-enforced local chain and verifier are implemented and exercised by PostgreSQL integration tests. Until an independent signed checkpoint adapter, adversarial concurrency/tampering tests, restore tests, and operational checkpoint verification are implemented and verified, describe audit logging as append-only with database-local tamper detection—not cryptographically tamper-evident against a privileged database attacker. Production readiness remains NO-GO for this control.
