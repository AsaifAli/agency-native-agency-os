# Audit checkpoint capability design

**Status:** Design contract only. No checkpoint worker, signer, storage adapter, producer, or PostgreSQL capability is implemented by this document.

## Decision

Use a dedicated PostgreSQL login role, `agency_os_checkpoint_worker`, with `NOBYPASSRLS`, separate from `agency_os_worker`. The checkpoint process receives a separate connection credential and may invoke only narrowly scoped `SECURITY DEFINER` functions. Do not grant it direct table access or inherit from the ordinary worker role.

This is intentionally narrower than an organization-scoped RLS context: the process is not given an organization context at all. It receives one event-bound capability at a time. The capability is bound to one exact outbox event and one organization, and every follow-up operation requires that capability.

## Threat boundary

The checkpoint process is allowed to:
- claim one due `security.audit_checkpoint.requested` event;
- obtain the organization ID, event ID, schema version, committed chain sequence, and a lease generation for that event;
- read the authoritative chain head and canonical checkpoint material for that exact organization through a restricted read function;
- renew, complete, or fail only that event-bound lease.

It is not allowed to:
- list organizations, workspaces, users, clients, projects, sessions, or arbitrary outbox rows;
- read audit payloads or the private audit-chain ledger directly;
- query arbitrary rows by caller-supplied organization or event ID;
- write or delete audit events, chain entries, chain heads, or arbitrary outbox rows;
- assume an event payload identifies the current chain head.

The ordinary `agency_os_worker` must not be able to execute checkpoint capability functions or read checkpoint capability records.

## Database interface contract

All functions live in `agency_os_private`, use a fixed safe `search_path`, are owned by the migration role, and validate `session_user = 'agency_os_checkpoint_worker'`. PUBLIC, app, and ordinary worker EXECUTE grants are revoked explicitly.

1. `claim_audit_checkpoint_event(worker_id, lease_seconds, token_hash)`
   - Atomically claims one eligible event using row locking and `SKIP LOCKED`.
   - Filters to exact event type and schema version.
   - Requires a 32-byte SHA-256 token digest and a bounded lease (15–300 seconds).
   - Returns only event ID, organization ID, schema version, requested sequence, and monotonically increasing lease generation.
   - Stores only the token digest. No caller-supplied organization selector is accepted.
2. `renew_audit_checkpoint_event(token_hash, generation, lease_seconds)`
   - Extends only the matching, unexpired lease and current generation.
   - Returns false for expired, revoked, unknown, or stale capabilities.
3. `read_audit_checkpoint_material(token_hash, generation)`
   - Resolves organization and event from the capability row, never from caller-supplied IDs.
   - Returns only canonical checkpoint material for the authoritative committed chain head, not raw audit payloads.
4. `complete_audit_checkpoint_event(token_hash, generation)`
   - Atomically marks the exact still-owned event published and revokes the capability.
5. `fail_audit_checkpoint_event(token_hash, generation, safe_error_code)`
   - Atomically schedules bounded retry or dead-letter, stores only a safe error classification, and revokes the capability.

The capability table is private. It has a unique token digest, exact event FK, organization ID, worker identity, expiry, lease generation, and revocation timestamp. The event's existing outbox attempt counter or a dedicated generation counter must provide monotonic fencing; do not rely on worker ID alone.

## Producer and idempotency contract

The audit-chain append and checkpoint request must be committed in the same PostgreSQL transaction. A database trigger or trusted append function is the only safe place to couple the request to the chain head.

Event contract:
- type: `security.audit_checkpoint.requested`
- schema version: `1`
- aggregate type: `audit_chain`
- aggregate ID: organization ID
- payload: organization ID and committed chain sequence only
- idempotency key: `audit-checkpoint:v1:<org_id>:<sequence>:<format_version>`

The event must not contain audit payloads, secrets, private keys, provider credentials, or signed URLs. Checkpoint cadence and coalescing policy must be explicit and bounded; do not create one expensive external signing operation per audit event by default. The handler always re-reads the authoritative chain head and coalesces obsolete requests safely.

## Runtime and reliability

- Use a dedicated checkpoint process and connection pool; never reuse the ordinary workspace-maintenance session factory.
- External signer and immutable-store calls happen outside database transactions.
- Sign canonical, domain-separated bytes; private key material never enters the OS.
- Use deterministic object identity and provider-side conditional create / monotonic enforcement. A client-side read-then-write is not a concurrency control.
- After writing, read back the exact object and verify its signature using independently administered trust metadata.
- On ambiguous timeout, retry the same identity and read it before attempting a new write.
- At-least-once delivery is expected. Duplicate execution must be idempotent.
- Reconciliation reports pending age, failed attempts, latest checkpoint sequence, key ID, and last successful verification. A local chain without an independently verified checkpoint is never reported as independently verified.

## Required PostgreSQL integration tests

Tests must run against the disposable PostgreSQL 16 integration database with distinct admin, migrator, app, ordinary worker, and checkpoint-worker credentials.

1. Checkpoint worker has no direct SELECT/INSERT/UPDATE/DELETE privileges on business tables, audit tables, private chain tables, or the generic outbox.
2. Ordinary worker cannot execute any checkpoint capability function and cannot see null-workspace checkpoint events.
3. Checkpoint claim returns only one eligible checkpoint event and no tenant inventory.
4. A token for event A cannot read, renew, complete, or fail event B, including when B belongs to another organization.
5. Expired/revoked capabilities fail closed.
6. Reclaim increments the fencing generation; stale generations cannot renew or complete.
7. Concurrent claims cannot acquire the same event generation.
8. Crash/lease expiry permits safe reclaim; duplicate handler delivery preserves deterministic checkpoint identity.
9. Audit append and checkpoint request are atomic: rollback leaves neither; commit leaves both.
10. Checkpoint request contains no raw audit payload or secret material.
11. Existing workspace-scoped outbox visibility and dispatch tests remain unchanged and pass.
12. Migration graph remains a single head; downgrade is refused if it would restore broader permissions or remove evidence.

## Rollout gates

Do not enable the checkpoint worker until:
- role bootstrap and secret injection are configured independently for each environment;
- function grants and negative privilege tests pass;
- the event producer, worker, signer adapter, immutable store adapter, and read-back verifier are implemented;
- signer/key registry and immutable-retention IAM boundaries are reviewed;
- provider failure, ambiguous-write, key rotation, restore, and reconciliation drills pass;
- founder approves provider, account/region boundary, retention policy, and production enablement.

This design does not establish compliance, independent tamper evidence, or production readiness by itself.
