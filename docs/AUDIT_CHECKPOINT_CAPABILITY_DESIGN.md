# Audit checkpoint capability design

**Status:** Role bootstrap and provider-neutral checkpoint payload/sign-persist helpers are implemented. No organization-scoped checkpoint database capability, transactional outbox request producer, worker runtime, concrete signer, or immutable storage adapter is enabled.

## Database identity

Use a dedicated login, `agency_os_checkpoint_worker`, with `NOINHERIT`, `NOBYPASSRLS`, and no elevated role attributes. It must not be a member of the app, ordinary worker, or migrator roles.

The bootstrap intentionally grants no schema usage, table, sequence, or function privileges. A later reviewed migration may grant schema `USAGE` and `EXECUTE` only on the exact private capability functions. It must not grant direct table access.

The credential is passed only to the PostgreSQL initialization container. It is not mounted into API, worker, or migration services.

## Existing database volumes

The official PostgreSQL image runs `docker-entrypoint-initdb.d` scripts only when initializing an empty data directory. Updating `01-roles.sh` does not provision this role in an existing volume.

For an existing environment, provision the role through a separately reviewed, authenticated DBA operation using the environment's secret manager and the same role attributes. Do not delete or recreate the database volume, put the credential in command history, or grant broad privileges as a shortcut.

## Event-bound capability boundary

The future checkpoint process must not query tenant inventory or arbitrary outbox rows. It receives one event-bound capability at a time, tied to an exact event, organization, worker identity, token digest, expiry, monotonic lease generation, and revocation state.

The planned private functions are:
- claim one due `security.audit_checkpoint.requested` schema-v1 event atomically using row locking and `SKIP LOCKED`;
- renew only a live matching token and generation;
- read canonical material for the authoritative current chain head, resolved from the capability rather than caller-supplied organization/event IDs;
- complete or fail only the exact claimed event, with bounded retry and dead-letter behavior.

Every function must use a fixed safe `search_path`, be owned by the migration role, validate `session_user = 'agency_os_checkpoint_worker'`, and revoke default/public execute grants. Ordinary workspace workers must not execute these functions or see organization-level null-workspace checkpoint events. Existing workspace RLS must not be weakened.

## Event contract

- Type: `security.audit_checkpoint.requested`
- Schema version: `1`
- Aggregate type: `audit_chain`
- Aggregate ID: organization ID
- Payload: organization ID and committed chain sequence only
- Idempotency key: `audit-checkpoint:v1:<org_id>:<sequence>:<format_version>`

The checkpoint request must be inserted atomically with the audit-chain append. Cadence and coalescing must be explicit and bounded; do not trigger an external signing operation for every audit event by default. The handler re-reads the authoritative chain head and safely coalesces stale requests.

## Reliability and verification gates

External signer and immutable-store calls happen outside database transactions. Use deterministic object identity, provider-side conditional creation or monotonic enforcement, read-back, and independent signature verification. Ambiguous timeouts retry the same identity and read it before another write. At-least-once delivery is expected; consumers must be idempotent.

Before enabling the process, PostgreSQL 16 integration tests must prove:
- no direct checkpoint-role access to business, audit, private-chain, or generic outbox tables;
- ordinary worker cannot execute checkpoint functions;
- cross-organization and cross-event capability substitution fails;
- expired, revoked, and stale generations fail closed;
- concurrent claims cannot acquire the same event generation;
- lease expiry and reclaim work safely;
- producer rollback leaves neither chain append nor request event;
- existing workspace-scoped outbox tests remain unchanged and pass.

No independent tamper-evidence, compliance, or production-readiness claim is warranted until external signing, immutable retention, read-back verification, trust administration, and recovery drills are operational and independently tested.
