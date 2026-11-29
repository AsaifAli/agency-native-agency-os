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

## Checkpoint adapter contract and execution model

The first implementation must remain provider-neutral. Do not select a cloud KMS, object store, or retention product until the founder approves the provider, region, account boundary, cost, and operational ownership. Keep the signing and storage implementations behind separate adapters so either can be replaced without changing audit-event persistence or verification semantics.

### Signed record

The signed checkpoint payload is a versioned canonical document containing:

- checkpoint_format_version
- organization_id
- chain_sequence
- chain_head_hash (lowercase hex SHA-256)
- chain_serialization_version
- checkpoint_created_at (UTC, fixed precision)
- signing_key_id
- signature_algorithm

The signature is computed over a domain-separated canonical byte representation, not over a database-generated JSON string whose key ordering or number formatting may vary. The domain separator must identify this application and checkpoint format, for example: agency-os.audit-checkpoint.v1 followed by a newline. The detached signature is stored alongside the exact signed payload. Verification must reject unknown format versions, algorithms, key IDs, malformed hashes, invalid timestamps, and non-canonical encodings. Do not hard-code an algorithm until the selected KMS/HSM and offline verification libraries are confirmed to support the same profile.

### Adapter boundaries

Keep three responsibilities separate:

1. Checkpoint builder: reads a consistent committed chain head and constructs the canonical payload. It has read-only database access and no signing or external-storage credentials.
2. Signing adapter: signs only the approved checkpoint payload using a key held outside PostgreSQL and outside application/worker database credentials. Prefer a managed KMS/HSM or isolated signing service; private key material must never be returned to the application.
3. Checkpoint store: conditionally creates and retrieves exact checkpoint objects in an independently administered destination with immutable/retention-locked storage. It must support read-after-write verification and must not permit silent replacement or deletion during the retention period.

The public interfaces should expose typed operations such as sign(payload, key_id), put_if_absent(checkpoint_id, record), get(checkpoint_id), and list_for_org(organization_id). These are interface requirements, not implemented methods or a claim that a provider is configured.

### Identity, ordering, and retries

Use a deterministic checkpoint identity derived from organization ID, chain sequence, and checkpoint format version. A retry for the same identity must be idempotent: an identical existing record is success after signature and payload verification; a different payload at the same identity is a hard conflict and security alert. Never overwrite a conflicting record.

Checkpoints must be monotonic per organization. A lower sequence must not replace a higher trusted checkpoint. If a sequence is skipped, the verifier must retain the gap as explicit status and must not describe the skipped interval as externally checkpointed. A checkpoint at sequence N attests to the chain head at N; it does not attest to later events.

The checkpoint workflow runs asynchronously after the event transaction commits, using a versioned outbox event and a persisted execution record. External signing/storage calls occur outside database transactions. Use bounded retries, backoff, idempotency, dead-letter handling, and reconciliation that compares database heads with independently stored checkpoints. Never assume exactly-once delivery. A timeout after a successful external write must be recoverable by reading the deterministic checkpoint identity before retrying.

### Verification and failure behavior

Verification must:
- validate the record format and canonical bytes;
- resolve the historical public key by key ID and verify the detached signature;
- enforce organization identity and monotonic sequence rules;
- recompute the database chain through the exact checkpoint sequence;
- compare the recomputed sequence and head hash with the signed payload;
- report separately whether the local chain is internally valid, the signature is valid, the checkpoint matches, and the latest committed head is checkpointed.

A valid signature alone does not prove that the current database matches the checkpoint. A valid local chain alone does not prove that a trusted checkpoint exists. A newer database head than the latest checkpoint is pending checkpoint, not verified. Missing storage, unavailable signing, key-resolution failure, conflicting records, or reconciliation lag must be visible and alertable; none may silently downgrade to local-only success.

Checkpoint creation failure must not roll back an already committed audit event. It must leave a durable pending execution/outbox record and raise operational status until reconciliation succeeds. Founder dashboard status should show latest committed sequence, latest independently checkpointed sequence, checkpoint age, pending count, failures, key ID, and last successful verification. Do not expose signing material or sensitive audit payloads in metrics or logs.

### Key lifecycle and recovery

Maintain public verification keys and key metadata independently of the database being verified. Key rotation must preserve old public keys for the full checkpoint-retention and audit-retention periods. Rotation records must be signed or anchored by an already trusted key and must define activation, overlap, retirement, revocation, and emergency-compromise procedures. Backup and restore must include key metadata and public verification material; private key recovery remains within the KMS/HSM provider's tested recovery process.

### Acceptance gates before enabling

- Founder approves a concrete signing and immutable-storage provider and its account/region boundary.
- Threat model documents who can invoke signing, who can administer retention, and how compromise of each principal is detected.
- Conditional create, retention lock, read-after-write, historical key lookup, and restore behavior are proven against the real provider.
- Integration tests cover duplicate delivery, timeout-after-write, conflicting same-sequence records, rollback attempts, gaps, wrong organization, invalid signatures, key rotation, revocation, and database rewrite after a retained checkpoint.
- Synthetic end-to-end tests prove event commit → outbox → checkpoint sign/store → read-back → independent verification → audit/metrics.
- Alerts and reconciliation detect a stalled checkpoint pipeline and prevent the dashboard from reporting uncheckpointed events as tamper-evident.
- Founder reviews operational runbooks, retention/deletion obligations, costs, RPO/RTO, and recovery evidence.

Until these gates pass, keep the checkpoint adapters unconfigured and the release status NO-GO for privileged-database tamper evidence.


### Monotonicity, verification, and recovery rules

The provider-neutral contract must enforce the following semantics before any provider adapter is enabled:

- The logical checkpoint identity is `(organization_id, chain_sequence)`. Its object key is deterministic and cannot be chosen by an untrusted caller. A retry for the same identity is idempotent only when the complete canonical payload and detached signature are byte-for-byte identical. A different record for an already occupied identity is a hard conflict; never overwrite it.
- A new checkpoint for an organization must have a sequence strictly greater than the latest accepted checkpoint. The store must reject a lower sequence and reject a conflicting record at the same sequence. Sequence gaps are permitted because checkpoints may be periodic; monotonicity, not contiguity, is required.
- Checkpoint creation reads a committed chain head from one consistent database snapshot. It must not sign an uncommitted event or combine a sequence from one snapshot with a hash from another. If the chain advances after the snapshot, the checkpoint remains a valid historical anchor.
- After conditional creation, the writer reads the exact object back and compares the canonical payload and signature before reporting success. A timeout or ambiguous write result is an unknown outcome: retrieve by deterministic identity and reconcile; do not sign or overwrite a replacement blindly.
- Verification first validates the record's canonical encoding, format, algorithm, key ID, signature, and organization binding using a trusted key registry that is not stored solely in the database under verification.
- It then recomputes the database chain through the checkpoint's exact sequence and compares organization, sequence, serialization version, and head hash. A database head below the checkpoint sequence is a rollback/truncation failure. A mismatch at the checkpoint sequence is a tampering failure. A database head above the checkpoint sequence means the checkpoint is a valid historical anchor, not proof that the post-checkpoint suffix has an independent anchor.
- Report checkpoint validity separately from local-chain validity and checkpoint freshness/lag. A valid old checkpoint must not be presented as current protection for events appended after it.
- A checkpoint for one organization must never be accepted as evidence for another organization, even if sequence and hash fields happen to match. Listing and retrieval must enforce exact organization scoping and validate returned object identity rather than trusting storage prefixes alone.
- Key rotation must preserve verification of all retained records. The verifier needs a trusted, versioned key registry containing public verification material and validity/revocation metadata. Retired public keys remain available for historical verification; emergency revocation policy must distinguish compromise from routine retirement.

The operational state machine should distinguish at least `pending`, `signed`, `stored`, `verified`, `retryable_unknown`, and `failed_terminal`. Persist attempts, timestamps, sanitized error codes, key ID, checkpoint identity, and reconciliation outcome in OS-owned state. Never persist private key material or provider credentials. External signing and storage calls happen outside database transactions; durable intent and completion are recorded through the OS execution/outbox boundary. At-least-once delivery is expected, so every operation must be idempotent and recoverable.

A checkpoint operation is successful only after the exact stored record has been read back and verified. Merely obtaining a signature, receiving an HTTP success from a storage provider, or writing an object without read-back verification is not success.

### Additional acceptance cases

Add automated tests for: same-identity identical retry; same-identity conflicting payload/signature; lower-sequence rejection; monotonic higher-sequence acceptance with gaps; ambiguous write reconciliation; read-after-write mismatch; checkpoint signature verification before database comparison; database rollback below checkpoint; exact-sequence hash mismatch; valid historical checkpoint with a newer local suffix; stale-checkpoint freshness reporting; wrong-organization substitution; unknown/revoked key handling; and routine key retirement preserving historical verification.


## Atomic monotonic checkpoint-store contract

Any future independent checkpoint store adapter must implement the provider-neutral ImmutableCheckpointStore.put_if_absent_monotonic contract. The operation must be atomic at the provider boundary; an application-side list_for_org followed by put_if_absent is not sufficient because concurrent writers can both pass a preflight check.

For each organization, the adapter must enforce:

- A new checkpoint identity is accepted only when its sequence is strictly greater than the latest accepted sequence for that organization. Sequence gaps are permitted.
- A retry of the exact same deterministic identity and exact same signed record is idempotent; the subsequent read-after-write check still compares the complete record.
- Reuse of an identity with different content is rejected by the subsequent exact read-back comparison.
- A lower or equal sequence under a new identity is rejected with CheckpointMonotonicityError.
- The ordering decision and conditional object creation must be one atomic provider operation or transaction, protected against concurrent writers.

The current repository defines this contract and exercises it with a synthetic in-memory test double. It does not yet include a production adapter, so atomic ordering against concurrent independent writers is not implemented or proven. Do not enable checkpoint production until a selected provider can demonstrate these semantics with concurrency and failure-injection tests.


### Trusted checkpoint key registry contract

Checkpoint verification can now accept an independently protected key registry. The registry resolves a key ID to immutable metadata: signature algorithm, SHA-256 public-key fingerprint, validity window, and lifecycle state (`active`, `retired`, or `revoked`). The verifier receives the registry fingerprint and must verify using that exact key material; resolving a key by ID independently without checking the fingerprint is not conforming.

Lifecycle policy is explicit: active keys are accepted only inside their validity window; routine retirement preserves historical verification for records created no later than retirement; administrative revocation rejects all records; compromise revocation rejects records created at or after the recorded compromise boundary while retaining pre-boundary historical verification. Unknown keys, algorithm mismatch, and out-of-window timestamps fail closed. Registry outages are reported separately as verification unavailable. Retired public keys and their metadata must remain available for the full checkpoint-retention period.

The repository currently provides the metadata contract, lifecycle policy, and synthetic tests. It does not include a production registry, immutable public-key archive, or KMS-backed verifier. Callers must pass the independent registry to checkpoint persistence and verification, or use a verifier adapter that enforces the identical policy and fingerprint binding. The low-level `verify_checkpoint_signature` helper retains an optional no-registry mode for isolated cryptographic contract tests only. The persistence and database-verification entry points require an explicit registry, and the chain-comparison entry point also requires one. No production call path may use the no-registry mode.

## Operations runbook

Provider-neutral restore, key-rotation, suspected-compromise, and provider acceptance procedures are specified in [`AUDIT_CHECKPOINT_OPERATIONS.md`](./AUDIT_CHECKPOINT_OPERATIONS.md). This is a procedure specification only; it does not imply that provider-backed recovery drills have passed.
