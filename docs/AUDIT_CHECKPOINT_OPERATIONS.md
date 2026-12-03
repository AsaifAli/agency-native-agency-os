# Audit checkpoint operations runbook

**Status (verified on `main` at `2125d578dfcc6d5c155a1a6aa44c6028ebf81158`):** Provider-neutral snapshot building and sign/persist helpers, transactional checkpoint-request production, seven dedicated-login PostgreSQL capability RPCs, a provider-injected coordinator, lease heartbeat, SQLAlchemy RPC adapter, role/grant verifier and bounded polling loop are implemented. The producer enqueues a baseline request for each existing non-empty organization chain and a versioned request at each 100-event boundary. The full GitHub Actions run for this exact commit passed: 1,649 backend/PostgreSQL tests, frontend type-check and production build, PostgreSQL 16 migration validation/application, and Python compilation. This verifies the current code and isolated CI database behavior; it does not prove a running checkpoint process or provider-backed acceptance. The loop is not registered as a dedicated process/container. No production signer/KMS, independent key-registry or immutable-store adapter is configured, and no provider-backed restore/key-rotation drill has been performed. Production checkpoint delivery therefore remains disabled and unvalidated.
**Scope:** Issue #77. This runbook is provider-neutral. It does not configure a signer, key registry, immutable store, scheduler, or production checkpoint worker.

## Security invariants

1. PostgreSQL is not the trust anchor for its own audit history.
2. The signing private key and trusted public-key registry must be administered independently of the database being verified.
3. Checkpoints must be retained outside PostgreSQL in a separately administered destination with tested retention protection.
4. A checkpoint identity is deterministic for organization, sequence, and format. Existing content is never overwritten.
5. A failed or unavailable verification is not a successful verification. Do not fall back to local-chain validity and report it as checkpoint verified.
6. Audit-event commits must not depend on external signer or storage availability. Checkpoint work is asynchronous and must remain durably pending on failure.
7. Never place private keys, credentials, raw audit payloads, or signed URLs in this runbook, CI logs, issue comments, or application logs.

## Roles and separation of duties

- **Founder / security owner:** approves provider, account and region boundary, retention policy, recovery objectives, and production enablement.
- **Database operator:** restores PostgreSQL and runs the trusted local-chain verifier. Must not be able to alter the independently retained checkpoint or signing-key trust records.
- **Checkpoint operator:** administers signer and immutable checkpoint destination. Must not have authority to rewrite PostgreSQL audit history.
- **Verifier:** obtains a checkpoint and public-key trust metadata from independent sources, verifies the signature, and compares the exact checkpoint prefix using a trusted stable PostgreSQL snapshot.

A single administrator controlling PostgreSQL, signing keys, key registry, and immutable retention defeats the intended separation of trust. Document and test the actual provider IAM principals before enabling this control.

## Workspace-maintenance RLS restoration and verification status

The original worker cutover (`a7c2e9f4b1d6`) and workspace-grant follow-up (`b1c3d5e7f9a2`) restricted worker RLS predicates to execution capabilities. That left the separate workspace-maintenance capability path in the runtime without the matching RLS authorization.

A forward-only migration, `ab1c2d3e4f56`, now restores the separate workspace capability only when PostgreSQL verifies the exact organization, workspace, worker identity, backend PID, transaction ID, expiry and revocation state. It updates the affected workspace-scoped RLS policies, the workspace and execution-attempt policies, and the organization metadata visibility predicate. It preserves these boundaries:

- Execution-capability reads of `executions` remain bound to the exact leased execution ID; a workspace maintenance capability may inspect executions only within its exact workspace.
- `outbox_events` worker access requires a non-null `workspace_id` and the exact workspace-maintenance capability. An execution-only lease cannot dispatch or inspect workspace outbox events, and this does not authorize organization-level checkpoint events.
- `machine_identities` is visible to an execution worker only for the agent identity bound to its active execution (and, when present, that execution's linked session). A workspace-maintenance capability does not grant machine-identity access.
- Organization metadata is not granted to the worker role; the organization RLS policy does not create a table grant.
- Caller-controlled machine GUCs remain excluded from worker authorization.
- `knowledge_items` is readable by a worker or machine principal only through the `workspace.knowledge.search` tool scope and only for approved, public, non-client records; the worker receives SELECT only.
- `lead_research_drafts` writes require the exact machine identity, the `revenue.lead.research.capture` tool scope, public data-class permission and a pending founder-review state; workers cannot update or delete drafts.
- Unbound business tables fail closed for worker execution capabilities. Task, agent, delegation, workforce, plan-draft and tool-invocation rows have explicit execution bindings.

The restoration migration `ab1c2d3e4f56` now descends from the complete application schema head `c1d2e3f4a5b6`, so its referenced tables exist before its policies are created. The no-op successor `ab2c3d4e5f67` preserves an explicit release boundary without creating another migration head. PostgreSQL tests now assert workspace maintenance visibility, sibling-workspace denial, exact execution visibility, exact agent-session and machine-identity access, tool-scoped public knowledge reads, identity-bound lead research drafts, and the alert lifecycle writer's scoped outbox behavior. These PostgreSQL tests passed in the full CI run on `2125d578dfcc6d5c155a1a6aa44c6028ebf81158` (part of the 1,649-test backend/PostgreSQL suite). The workspace-maintenance restoration is therefore CI-tested on that exact commit; staging and production-like operational validation remain separate gates.

Organization-level checkpoint authorization now uses a non-login `agency_os_checkpoint_worker` capability role plus a distinct login per process (`agency_os_checkpoint_worker_<instance>`). Each login inherits only the capability role's seven reviewed SECURITY DEFINER RPC grants; it has no direct table/sequence privileges and no membership in app, ordinary worker, or migrator roles. Every RPC checks that the supplied worker ID equals the authenticated PostgreSQL `session_user` and that this login is a member of the capability role, preventing one process from claiming or completing work under another process's identity. The local Compose identity is `agency_os_checkpoint_worker_local`. For existing installations, a database administrator must provision each per-process login, grant only membership in the capability role, then run `ALTER ROLE agency_os_checkpoint_worker NOLOGIN` using an administrator connection. The Alembic migrator intentionally has no CREATEROLE or role ADMIN OPTION and does not perform role administration. The RPC guard rejects the legacy shared login even before it is disabled. Do not share login credentials across instances. The startup adapter checks the exact RPC grant allowlist and SECURITY DEFINER owner/search-path properties. Completion atomically publishes the exact active event and invalidates its capability; failure invalidates the capability and applies bounded retry or dead-letter state. Do not attach an organization-wide checkpoint to an arbitrary workspace, duplicate it per workspace, or broaden the workspace-maintenance policy.

### Worker integration boundary

The verify_audit_checkpoint_snapshot RPC now verifies the complete local chain inside PostgreSQL under REPEATABLE READ or SERIALIZABLE. It checks the capability, recomputes event hashes, validates sequence continuity and previous hashes, compares the stored chain head, and returns only minimal verified fields. It never returns audit payloads or event metadata. Older requests are coalesced to the latest verified head. The checkpoint login still has no direct access to the generic outbox, audit events, or private chain tables.

app/audit_checkpoint_worker.py provides the provider-injected coordinator, lease heartbeat, and bounded `run_checkpoint_worker` polling loop. `app/audit_checkpoint_database.py` provides short-transaction claim/renew/verify/complete/fail calls, an environment factory restricted to `agency_os_checkpoint_worker_<instance>`, and startup checks for role attributes, schema privileges, the exact RPC allowlist, SECURITY DEFINER ownership and fixed search paths. `app/audit_checkpoint_process.py` provides a lifecycle wrapper that validates the injected stop event and required database/signer/verifier/key-registry/store interfaces (including signer-algorithm agreement) before startup, registers SIGINT/SIGTERM handlers, requests cooperative shutdown, restores prior handlers, and closes the dedicated database pool even when dependency validation fails. The dedicated `checkpoint-worker` Compose service is registered under the opt-in `checkpoint` profile and runs separately from the ordinary workspace worker with its dedicated database URL. It deliberately fails closed until `AGENCY_OS_CHECKPOINT_ADAPTER_FACTORY` points to an explicitly reviewed deployment module that supplies a real signer, verifier, independent trusted-key registry, and immutable store adapter; none is configured by default. Do not start the general workspace worker with the checkpoint credential.

The snapshot RPC deliberately avoids row-locking the event during a full-chain scan so the independent heartbeat can renew. It uses a stable MVCC snapshot; completion/failure rechecks the live lease fence after external persistence. Add a provider-backed worker integration test before enabling a process, including lease loss during signing/storage and recovery from ambiguous provider writes.

## Existing OS outbox boundary and checkpoint-specific gap

The OS already has a generic durable outbox implementation: `public.outbox_events`, the lease/retry/dead-letter dispatcher in `app/outbox_service.py`, the worker maintenance loop in `app/worker/runner.py`, and the explicit handler registry in `app/outbox_handlers.py`. Reuse this platform capability; do not introduce a second queue or scheduler for audit checkpoints.

The producer side is wired: migration `a2c4e6f8b0d2` backfills one request per existing non-empty organization chain and installs an `AFTER INSERT` trigger that enqueues a versioned request at each 100-event boundary in the same transaction as the chain append. The payload contains only organization ID and sequence; the idempotency key includes organization, sequence and checkpoint format version. PostgreSQL integration tests specify cadence, payload shape, rollback atomicity and ordinary-worker isolation. The capability RPC set now includes claim/renew/material-read, latest-head verification, stable timestamp retrieval, fenced completion, and bounded failure/retry/dead-letter. The provider-injected worker coordinator and bounded polling loop are implemented with tests, but are not registered as a dedicated process/container. This is still not production checkpoint delivery: no trusted signer, independent key registry, immutable store adapter or provider-backed reconciliation process is enabled.

There is a material authorization boundary between the organization-level checkpoint producer and the ordinary workspace worker. The event is already produced transactionally, but must only be consumed by the isolated checkpoint identity:

- The existing worker maintenance loop receives one short-lived organization/workspace capability at a time and dispatches outbox events through that scoped session.
- The current worker RLS policy for `outbox_events` explicitly requires `workspace_id IS NOT NULL` and a matching worker execution/maintenance context.
- Audit checkpoints are organization-scoped, while audit events may have a null workspace. An organization-wide checkpoint request therefore cannot simply be inserted with `workspace_id = NULL` and expected to be delivered by the current worker.
- Do not attach an organization-wide checkpoint to an arbitrary workspace, duplicate the checkpoint job per workspace, or weaken the existing worker RLS policy to make it visible.

The dedicated capability includes exact-event completion/failure RPCs. The remaining code/runtime integration step is a dedicated checkpoint worker process using only the checkpoint login; do not give the general worker credential this capability. The worker must call completion only after signer/store persistence, exact-version read-back, and independent signature verification; failures must use the failure RPC with a fixed error code, never raw provider text. Add/retain PostgreSQL integration tests for concurrent claims, expiry/reclaim, stale generations, exact-event completion/failure, cross-event and cross-organization substitution, and preservation of existing workspace-scoped outbox behavior. The event producer must continue committing the checkpoint request atomically with the corresponding audit-chain append.

Implemented event contract: `security.audit_checkpoint.requested`, schema version `1`, aggregate type `audit_chain`, organization ID and committed chain sequence only. Migration `a2c4e6f8b0d2` emits the event in the same transaction as the audit-chain append, with deterministic idempotency identity including organization, sequence and checkpoint format version. It excludes audit payloads, private key material, credentials and provider tokens. The consumer must re-read the authoritative chain head and coalesce obsolete requests safely; it must never assume the event payload is the current head.

## Normal checkpoint operation

1. Commit the audit event and its database-local chain entry/head in one PostgreSQL transaction.
2. Persist a versioned checkpoint request in the OS-owned transactional outbox in that same transaction. The request contains only the organization and committed chain sequence needed to build the checkpoint; do not copy event payloads.
3. A bounded worker claims the request using a persisted lease and execution record.
4. Open a trusted read-only database connection in a REPEATABLE READ or SERIALIZABLE transaction. Call `build_checkpoint_payload_from_database` to verify the local chain and capture the exact committed head material.
5. Close the database transaction before making any external call. Call `sign_and_persist_checkpoint` with the captured payload, injected signer, independent key registry, verifier, and immutable store. The signer signs domain-separated canonical bytes; private key material never leaves the signer.
6. The store performs provider-side atomic conditional creation and per-organization monotonic enforcement. Client-side read-then-write is not sufficient.
7. Read the exact object back, resolve the trusted key again, and verify the stored signature and payload.
8. Persist the execution outcome and audit metadata. On timeout or ambiguous write, retry the same deterministic identity and read it before attempting any new write.
9. Reconciliation compares database heads with independently retained checkpoints. Expose pending age, failed attempts, latest checkpoint sequence, key ID, and last successful verification without exposing payloads or credentials.

A gap between the database head and latest checkpoint is an explicit uncheckpointed interval, not a verified interval.

## Database restore procedure

Do not restore production data as an audit verification experiment. Use an isolated recovery environment and an approved backup copy.

1. Freeze and record the source backup identity, restore point, environment, and operator approvals.
2. Restore PostgreSQL into an isolated environment with outbound integrations disabled. Do not enable checkpoint creation from the restored database.
3. Obtain the expected checkpoint records and public-key trust metadata from their independent systems, not from the restored database.
4. Verify checkpoint format, canonical encoding, signature, key ID, key fingerprint, key lifecycle policy, organization identity, and monotonic sequence before trusting any database comparison.
5. Run the local audit-chain verifier for each in-scope organization using the trusted security connection.
6. Compare each independently retained checkpoint against the exact sequence/hash prefix in a stable REPEATABLE READ or SERIALIZABLE snapshot.
7. Classify each organization separately:
   - **Verified current:** local chain valid and latest database head equals a trusted checkpoint.
   - **Verified historical:** checkpoint matches its exact prefix, but newer database events remain uncheckpointed.
   - **Database rollback:** restored database head is behind the trusted checkpoint.
   - **Chain mismatch / local invalid:** sequence, prefix, event, or head comparison fails.
   - **Unavailable / untrusted:** key registry, signer verification, or independent store cannot be trusted or reached.
8. Never repair a mismatch by rewriting checkpoints or silently regenerating the chain. Preserve evidence, stop automated checkpoint writes, alert the founder/security owner, and investigate from independent backups and logs.
9. Record the restore test evidence: backup identifier, checkpoint identities, key IDs, organization IDs, sequence numbers, verification statuses, timestamps, operator approvals, and sanitized failure details.
10. Keep the restored environment isolated until the owner approves any recovery or cutover.

A restored database that predates the latest trusted checkpoint must fail closed as a rollback. A valid local chain alone is insufficient.

## Planned signing-key rotation

1. Approve the new key, algorithm profile, provider identity, activation time, and overlap window. Confirm the signer and offline verifier support the exact same algorithm and encoding.
2. Register the new public key and fingerprint in the independently protected trust registry before signing with it.
3. Preserve the old public key and metadata for at least the full checkpoint and audit retention periods.
4. Test a synthetic checkpoint with the new key and verify it independently before activation.
5. Activate the new key for new checkpoints. Do not rewrite historical checkpoint records.
6. Verify old checkpoints with the retained old public key and new checkpoints with the new key.
7. Retire the old key only after successful overlap verification and recovery testing. Retirement must not invalidate historical signatures created while the key was trusted.
8. Record approval, key IDs, fingerprints, validity windows, activation and retirement timestamps, and test evidence. Never record private key material.

## Suspected key compromise

1. Stop new checkpoint signing and checkpoint-worker retries that would use the suspect key. Do not stop audit-event recording.
2. Preserve independent signer, registry, storage, and database logs.
3. Revoke the key in the independently administered registry and record the compromise boundary. Apply the documented policy to checkpoints created at or after that boundary.
4. Do not delete or overwrite existing checkpoint objects. Preserve them for investigation.
5. Generate and register a replacement key through the approved provider recovery process.
6. Re-establish a trusted checkpoint anchor only after independent review of the last known-good checkpoint and the affected interval. Never silently re-anchor potentially rewritten history.
7. Reconcile all organizations, document any unverifiable interval, and obtain founder/security approval before resuming checkpoint signing.

## Provider acceptance and adversarial test gate

Before production enablement, test against the selected real signer, key registry, and immutable store:

- Atomic conditional create with concurrent writers for the same organization and sequence.
- Concurrent writes for different organizations without cross-organization ordering interference.
- Same-identity identical retry and same-identity conflicting content.
- Lower/equal sequence rejection, explicit sequence gaps, and rollback attempts.
- Timeout after durable write followed by read-before-retry reconciliation.
- Read-after-write consistency and attempted deletion/replacement under retention lock.
- Wrong organization, wrong sequence, wrong format, malformed canonical bytes, invalid signature, unknown key, expired key, retired key, revoked key, and fingerprint mismatch.
- Historical verification before and after key rotation.
- Database restore before and after a retained checkpoint.
- Privileged database rewrite of both event rows and local chain metadata, followed by detection against the independently retained checkpoint.
- Signer, registry, and storage outage with durable pending work, bounded retries, dead-letter visibility, and successful reconciliation after recovery.
- IAM tests proving database operators cannot alter signing keys or immutable retention, and checkpoint operators cannot rewrite database history.

Use synthetic organizations and payloads. Retain sanitized test reports and provider configuration evidence. A fake signer, in-memory store, or unit test is not a substitute for these provider-backed tests.

## Production enablement gate

Production remains **NO-GO** until all of the following are evidenced:

- Founder approval of provider, region, account boundary, IAM separation, cost, retention, and operational ownership.
- Real signer, independent key registry, and immutable store adapters.
- Durable outbox integration, worker lifecycle, bounded retries, dead letters, cancellation, and reconciliation.
- Provider-backed concurrency, immutability, read-after-write, restore, rotation, and compromise drills.
- Monitoring and founder-visible failure status.
- Reviewed backup/restore and key-recovery procedures with recorded RPO/RTO.
- Security review of migration and runtime privileges.

No compliance or cryptographic tamper-evidence claim is permitted before the release gate passes.
