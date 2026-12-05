# Artifact Lifecycle Security Contract

Status: core lifecycle code implemented; external activation and full-format extraction remain incomplete. The artifact model/database require exact object-version-bound scan evidence before `available`. Authenticated bounded upload, private workspace-scoped S3/STS storage, outbox-backed scan/delete handlers, ClamAV INSTREAM adapter, integrity-checked download, approval-gated exact-version deletion, and configured-age scrubbing of derived extracted text are implemented in source. Upload classification is assigned server-side and restricted to synthetic data in development/test; staging and production fail closed pending trusted workspace/client classification policy. Live bucket/IAM/ClamAV deployment, PDF/image/OCR extraction through the Data Protection Gateway, physical object-retention reconciliation, and target-environment isolation proof remain unverified.
Scope: workspace-owned files used by Revenue and Delivery workflows. Public website intake remains a separate, signed lead-only integration and does not accept file uploads.

## 1. Security invariants

1. PostgreSQL is the source of truth for artifact identity, tenant/workspace ownership, lifecycle state, classification, retention, scan evidence, and authorization.
2. Object storage contains bytes only. A bucket key, presigned URL, provider metadata, filename, thread ID, or agent-supplied value never grants access.
3. No bytes are downloadable, extractable, indexable, or visible to an agent until the artifact is in the `available` state and the requesting principal is authorized at request time.
4. Every operation is bound to a server-resolved organization and workspace. A caller cannot select or override tenant identity.
5. Thread-scoped artifacts are disabled until an OS-owned thread registry can prove the composite ownership relation (org, workspace, thread). Workspace RLS is not a substitute for thread authorization.
6. Scanner and extractor outputs are untrusted. Scanner results must identify the exact object version, SHA-256 digest and byte count scanned; extraction output must pass Data Protection Gateway checks before persistence or downstream use.
7. Storage and scanner credentials remain server-side, least-privileged, bucket-scoped where supported, and unavailable to browser clients, agents, Cowork, and Claude Code.
8. No local-disk or public-bucket fallback is permitted.
9. All asynchronous operations are durable, idempotent, bounded, auditable, recoverable, and workspace-scoped.
10. Destructive deletion and retention actions obey approval and legal-hold policy. Marking an artifact unavailable is immediate; physical deletion is asynchronous and reconciled.

## 2. Supported initial scope

Initial allowlist remains the current gateway allowlist: PDF, PNG, JPEG, UTF-8 plain text, and CSV. Archives, office macro formats, executables, scripts, HTML, SVG, audio/video, and unknown types remain rejected until separately threat-modeled and tested.

The current in-memory `inspect_upload` helper is a validation primitive only. It must not be used as the HTTP upload transport for untrusted traffic or large files. The future adapter streams to private quarantine while enforcing a byte ceiling and calculating SHA-256 incrementally.

Initial classification policy:
- `synthetic` and `public`: eligible for ingestion after normal validation and scanning.
- `commercial`: blocked until an explicit workspace/client authorization policy exists and is evaluated server-side.
- `confidential` and `regulated`: blocked from this ingestion path.
- Classification is assigned or confirmed by trusted OS policy, not accepted as authoritative from a browser or agent payload.

## 3. Lifecycle state machine

Allowed states already represented by artifact metadata: `initiated`, `quarantined`, `scanning`, `available`, `rejected`, `failed`, `deleting`, `deleted`.

Permitted transitions:

| From | To | Required condition |
|---|---|---|
| initiated | quarantined | Complete private object write; byte size and SHA-256 persisted; upload receipt confirmed |
| initiated | failed | Upload expired, invalid, or irrecoverably failed; no readable object |
| quarantined | scanning | Worker claims a durable scan operation with a valid lease |
| quarantined | rejected | Policy rejects file before scan; object remains inaccessible pending cleanup |
| scanning | available | Scanner returns explicit clean verdict for the exact object key/version, byte count and SHA-256; OS verifies all values match persisted artifact metadata and records scanner identity/version |
| scanning | rejected | Malware, unsupported content, parser bomb indicator, or non-clean scanner verdict |
| scanning | quarantined | Transient scanner/provider failure; retry operation remains durable and bounded |
| scanning | failed | Retry budget exhausted or integrity cannot be established |
| available | deleting | Authorized deletion or retention operation; artifact becomes inaccessible before object deletion |
| rejected/failed | deleting | Cleanup operation is authorized by retention/recovery policy |
| deleting | deleted | Provider confirms object absence/deletion and database receipt commits |
| deleting | deleting | Provider unavailable or uncertain result; retry/reconciliation continues |

No transition may be authorized solely by an agent, a scanner callback, or an object-storage event. Provider events are hints; the worker must independently resolve and verify the OS operation.

State transitions should be implemented in a dedicated service with row locking or compare-and-swap version checks. An optimistic `version` integer and `legal_hold` flag now exist in artifact metadata; transition services must increment/check the version and enforce legal holds before deletion. Enforce critical invariants in PostgreSQL as well as application code.

## 4. Durable operations and idempotency

Implementation update (2026-11-29): the initial artifact lifecycle uses the existing
OS transactional outbox rather than introducing a second `artifact_operations`
queue/table. This keeps one canonical claim/lease/retry/dead-letter/reconciliation
implementation. The outbox event is the durable operation record; PostgreSQL
artifact metadata remains the source of truth for lifecycle state.

The initial operation events are:
- `artifact.store.requested`
- `artifact.scan.requested`
- `artifact.delete.requested`

Each event carries `org_id`, `workspace_id`, `aggregate_type=artifact`,
`aggregate_id`, `schema_version`, a tenant-scoped deterministic idempotency
key, and a minimized payload containing only artifact ID, metadata version and
operation. File bytes, object credentials, filenames and provider error text do
not belong in the event payload.

The enqueue service requires workspace scope and resolves the artifact through
the exact organization/workspace/artifact tuple. Thread-scoped artifacts remain
disabled pending canonical thread ownership. It validates the lifecycle state
and exact object evidence. A scan request transitions `quarantined` to
`scanning`; a deletion request transitions an eligible artifact to `deleting`
after checking legal hold, requiring an active owner/admin/operator with an
exact non-revoked workspace grant, and consuming a founder-approved
`resource.delete` action bound to the artifact ID, metadata version, exact
object version and SHA-256. Approval consumption, artifact unavailability,
audit event and outbox insert share the same caller transaction. The caller
must commit once or roll back both. Artifact row locking serializes concurrent lifecycle requests; retries
with the original idempotency key return the original event. A second store
request with a different key is rejected.

The shared outbox provides at-least-once delivery, claim leases, heartbeats,
bounded retries, dead-lettering and lease reconciliation. Artifact handlers
must still be idempotent and verify the current artifact version/state before
performing external side effects. External storage/scanner calls must run
outside database transactions. Do not treat an event's existence as proof that
an external operation completed.

Remaining work includes registering and testing artifact-specific outbox
handlers, audit integration, durable reconciliation for uncertain provider
outcomes, and provider/scanner adapters. No artifact upload, download,
extraction, scan execution or physical deletion path is enabled by this
enqueue service alone.

## 5. Upload and quarantine protocol

1. Authenticate user/service principal and enforce active identity, membership, workspace grant, role, rate limit, and request-size limit.
2. Resolve workspace from trusted server-side context. Reject caller-supplied org/workspace mismatch.
3. Resolve artifact scope. For the initial release, accept workspace scope only. Reject thread scope until the thread registry and composite ownership enforcement exist.
4. Validate file name, declared media type, extension, byte limit and actual signature. Do not trust the browser MIME type.
5. Stream directly to a private quarantine bucket/key; do not buffer the complete untrusted file in API memory.
6. Calculate SHA-256 and byte count while streaming. Abort and clean up on limit breach or interrupted stream.
7. Finalize the object write and persist the exact object key, provider version/ETag where meaningful, digest, byte count, and upload receipt. Do not treat ETag as SHA-256 unless provider semantics explicitly guarantee it.
8. Set state to quarantined and create scan operation/outbox record in one database transaction.
9. Return an artifact ID and status only. Do not return object keys or storage credentials.

Incomplete multipart uploads must have bounded expiry and a scheduled abort/reconciliation process. Orphan objects must be found using a dedicated inventory/prefix reconciliation process and removed only after proving no live artifact or operation references them.

## 6. Malware scan contract

- Scanner receives only a private quarantine object reference through a server-side adapter.
- Scanner access is read-only and limited to quarantine objects; it cannot read other workspaces or write to the clean area.
- The scan operation binds artifact ID, object key, exact object version, SHA-256 and byte count. The current database constraint requires a non-null object version for any artifact marked `available`.
- Persist scanner vendor/name, engine version, signature/database version if exposed, verdict, timestamps, and sanitized failure code.
- Accept only an explicit clean verdict for the same digest and size. Unknown, malformed, timed-out, unavailable, partial, or mismatched results are not clean.
- Scanner callback endpoints, if used, require authenticated signatures, replay protection, idempotency, and server-side result lookup. Do not trust callback-supplied tenant IDs.
- Re-scan policy must account for signature updates and artifact age; a future policy may invalidate availability when a required rescan fails.

## 7. Extraction and DPG boundary

Extraction is a separate operation after clean scanning. It is not performed in the API process or ordinary execution worker.

- Run a dedicated restricted processor with non-root identity, read-only root filesystem, no Docker socket/host mounts, dropped capabilities, no-new-privileges, bounded CPU/memory/PIDs/time, bounded temporary storage, and default-deny egress.
- Do not execute embedded scripts, macros, links, attachments, formulas, or active content.
- Enforce per-file and aggregate page/row/pixel/object limits; detect decompression bombs and malformed documents.
- Use maintained parsers and isolate parser crashes. Reject encrypted/password-protected files unless a separately approved workflow exists.
- Keep extracted text and metadata in a separate private artifact representation with its own digest and retention. Never overwrite the source bytes.
- Run DPG over extracted text and metadata before storing, indexing, embedding, sending to a provider, or exposing to an agent.
- Apply workspace/client policy and runtime eligibility before any provider handoff. Regex redaction is not a complete content classifier.
- Indexing is a downstream, separately authorized operation. Thread-specific indexing must preserve the same thread ownership boundary.

## 8. Object storage controls

Cloudflare R2 remains the preferred candidate, not a configured dependency. Before adapter implementation, verify R2 is enabled and provision a private bucket. Use separate credentials/prefix or bucket boundaries for quarantine and clean objects where practical.

- Use bucket-scoped server-side credentials with only required object read/write/delete permissions.
- Disable public access and public listing. Do not configure custom public domains for artifact buckets.
- Keep bucket credentials in the server secret manager; never in frontend environment variables or prompts.
- Enforce TLS and encryption at rest according to provider capability; document key-management and rotation.
- Object keys are generated from validated server identifiers, never filenames.
- API authorization precedes every read/write/delete. Short-lived signed URLs are not the default; if later justified, use single-object, short TTL, content-disposition hardening, and immediate revocation strategy.
- Separate quarantine and available prefixes or buckets so scanner/processor roles cannot publish content.
- Verify provider versioning, lifecycle rules, multipart cleanup, audit logs and deletion semantics before claiming they are enabled.
- Storage provider outages fail closed. No local disk, public bucket, or alternate unreviewed provider fallback.

## 9. Retention, deletion and legal holds

Define retention by workspace policy and artifact classification; do not infer a universal period. The initial default for newly enabled artifact uploads must be explicitly selected by the founder before enabling uploads.

Deletion flow:
1. Verify requester authorization and required approval.
2. In one DB transaction, consume approval (if required), mark artifact deleting/inaccessible, create deletion operation/outbox record, and append audit event.
3. Delete source object, extracted representations, derived indexes/embeddings and previews through their owning adapters.
4. Record provider deletion receipt and verify absence; mark deleted only after all required stores reconcile.
5. Keep minimal tombstone/audit metadata for deduplication and evidence, without retaining file contents or secrets.

Legal hold blocks physical deletion but does not automatically grant access. Backup expiry follows documented backup retention and restore procedures; deletion from live stores must not be represented as immediate deletion from immutable backups. Restore procedures must reapply deletion tombstones before restored data is exposed.

Retention inventory must cover PostgreSQL metadata and extracted content, object storage and versions, Redis queues/cache, search/vector indexes, logs/traces, provider sessions, backups, and dead-letter payloads. Logs and audit events must never contain document contents, credentials, signed URLs, or raw storage keys.

## 10. Recovery and reconciliation

Scheduled bounded jobs must reconcile:
- initiated uploads beyond their deadline;
- incomplete multipart uploads;
- quarantined artifacts with no active scan operation;
- expired scan leases;
- scanner operations with uncertain provider outcomes;
- object metadata whose hash/size differs from the artifact record;
- orphan quarantine/clean objects not referenced by a live artifact;
- deleting artifacts with uncertain object deletion;
- expired retention and legal-hold changes;
- extracted representations and indexes whose source artifact is no longer available.

Every reconciliation action is idempotent and audited. Uncertain outcomes remain inaccessible and retry/reconcile; they are never promoted optimistically.

## 11. Required tests and acceptance gates

Unit tests:
- illegal lifecycle transitions and stale-version updates are rejected;
- scanner result must match artifact ID, digest, size, and scanner identity;
- missing, malformed, timeout, infected, and mismatched scan results never produce available state;
- filename/path traversal, MIME/signature mismatch, size overrun, empty file and malformed streams are rejected;
- classification cannot be escalated by caller input;
- operation idempotency, retry bounds and dead-letter transitions behave deterministically.

PostgreSQL integration tests:
- user A cannot read, update, delete or download user B's workspace artifact;
- workspace grant revocation blocks subsequent access;
- worker can claim only a narrowly scoped artifact operation and cannot enumerate other tenant artifacts;
- forged tenant GUCs do not grant worker access;
- thread-scoped artifacts are rejected until the canonical thread ownership relation exists;
- approval consumption, artifact unavailability and deletion-operation creation are atomic;
- concurrent workers cannot both finalize conflicting states.

Provider/worker integration tests using synthetic files:
- interrupted upload and multipart cleanup;
- object write succeeds but DB commit fails (orphan reconciliation);
- scanner outage, timeout, duplicate callback, stale callback and mismatched digest;
- worker crash/lease expiry and safe retry;
- storage outage during deletion and eventual reconciliation;
- source bytes remain inaccessible until clean scan is durably committed;
- extracted text passes DPG before any index/provider handoff;
- deletion tombstone is reapplied after backup restore.

Release gates:
- no upload route is mounted until authorization, private quarantine, scanner, operation recovery and object access tests pass;
- no thread-scoped upload until canonical thread ownership is enforced in schema and route tests;
- no commercial data until explicit client/workspace authorization is implemented and tested;
- no production data until provider controls, retention, backup and restore behavior are verified in the target environment;
- no compliance claim without independent evidence and documented scope.

## 12. Current repository facts

At the time this contract was added:
- `app/artifact_gateway.py` provides bounded in-memory validation, hashing, opaque key construction and a strict fail-closed scan-result gate.
- `app/models.py` contains workspace-owned artifact metadata and an availability constraint requiring clean scan metadata.
- The artifact migration enables and forces tenant RLS.
- No artifact upload/download API, production storage adapter, scanner integration, artifact operation executor, extraction worker, physical deletion worker, or artifact retention/reconciliation job exists. A provider-neutral storage protocol and in-memory test adapter exist; artifact operation intent is stored in the canonical outbox, and a lease-bound metadata-read capability exists for workers.
- `app/retention.py` currently scrubs session/tool payloads; it does not delete artifact bytes or derived content.
- The latest documented Cloudflare account check found R2 disabled. This must be reverified before provisioning.
- These are repository inspection findings, not live provider verification or test results.


## 13. Audit correction: artifact RLS and worker boundary

A follow-up source review corrected the initial workspace-scope finding: the historical artifact metadata migration already combines `user_has_org_access(org_id, user_id)` with `user_has_workspace_access(org_id, workspace_id, user_id)` for its human/API RLS predicate. The later workspace authorization function verifies an active user, organization membership, and a non-revoked grant for the exact workspace. The claim that the artifact human predicate omitted the workspace grant was incorrect.

The review did identify a defense-in-depth gap in the separate machine-GUC branch: it matched exact org/workspace GUC values but did not explicitly exclude the dedicated worker login. The historical migration also granted table privileges only to `agency_os_app`, not `agency_os_worker`; the worker cutover inventory excludes `artifacts`. Thus no worker artifact table access was evidenced, but the policy should not rely solely on absence of grants.

An additive migration, `f4c0e2a6b8d1_artifact_worker_access_guard.py`, now:
1. Preserves the existing exact-workspace human predicate.
2. Requires `session_user <> 'agency_os_worker'` for the machine-GUC branch.
3. Re-enables and forces RLS and recreates the same predicate for `USING` and `WITH CHECK`.
4. Explicitly revokes all artifact table privileges from `PUBLIC` and `agency_os_worker`.
5. Refuses downgrade rather than restoring the weaker policy.

Verification added:
- Static migration assertions for the exact-workspace predicate, worker exclusion, and explicit table revoke.
- PostgreSQL integration coverage for a user with access to only one of two workspaces in the same organization: visible rows, blocked cross-workspace insert, invisible update/delete, and immediate denial after grant revocation.
- Worker-role privilege checks confirming no artifact SELECT privilege and a denied direct query.

This hardening is not a claim that artifact upload/download/scan/indexing is ready. Artifact bytes, storage, retention cleanup and worker processing remain separate implementation gates. The migration and tests must pass CI and a real PostgreSQL test environment before this boundary is considered verified.


## Current implementation reconciliation — 2026-12-05

The older inspection findings above predate the current upload and worker integration and should not be read as the current repository state.

- The API has a bounded raw-byte workspace upload route. It stores private, workspace-scoped object versions through an STS role adapter, persists quarantined artifact metadata and a scan outbox event idempotently, and only promotes an artifact after the worker verifies an exact-version malware verdict.
- The worker uses the scoped artifact metadata capability and lease-fenced PostgreSQL completion functions. Clean text/CSV artifacts pass through the Data Protection Gateway; only sanitized extracted text, its digest and bounded redaction counts are persisted. Secret-bearing content is blocked. PDF and image content remains unsupported for model ingestion pending isolated parsers/OCR.
- The API database role cannot insert or modify inspection evidence. The worker completion function is the only normal path that writes it. Approved artifact deletion clears the derived text, digest and redaction metadata in the same transaction as the exact leased deletion receipt and marks the content state `erased`.
- These code paths passed CI on a previously tested commit, not the current main revision. Live AWS bucket/IAM policy, private ClamAV endpoint, PDF/OCR, retention scheduling/erasure drills, cross-workspace end-to-end verification and production deployment remain external or unverified gates.


## 10. Derived-content retention implementation

The existing workspace-scoped retention maintenance now also scrubs extracted text
when the configured number of days since `content_inspected_at` has elapsed or an earlier
`retention_until` deadline has passed. The query is bounded per workspace, ordered by
inspection time, and uses row locks with
`SKIP LOCKED` so concurrent maintenance workers do not process the same row.
Artifacts under legal hold are excluded. The scrub changes inspection status to
`erased`, clears extracted text, its digest, parser identifiers and redaction
counts, and appends a minimized audit event with a fixed reason code.

This is derived-content minimization, not physical artifact deletion. It does not
remove source bytes, scan evidence, artifact identity, or the retention deadline.
Physical deletion remains founder-approved, exact-version, asynchronous, and
separately reconciled. The regression suite covers expiry and legal-hold behavior;
execution on the current main revision is pending.

## 11. Managed Agent artifact handoff

The registered `workspace.artifact.read` custom tool provides a bounded,
workspace-scoped handoff of already-inspected extracted text to Managed Agents.
It accepts an artifact UUID plus bounded pagination values and returns only
sanitized extracted text and minimal file metadata. It does not expose raw
object bytes, provider credentials, bucket paths, or cross-workspace listings.

The tool is available only for `synthetic` and `public` sessions and only when
the artifact is available, workspace-scoped, scanned, content-inspected, and
within the configured extracted-text retention age and any earlier object
`retention_until` deadline. Existing Tool Gateway
authorization still requires the exact tool scope, workforce capability,
session, data class and active execution lease.

Extracted text is returned to the active provider call but is not persisted in
the durable `ToolInvocation.result`. The OS stores only artifact identifiers,
digests and pagination metadata for idempotency. An idempotent replay re-reads
the artifact under current authorization and compares the persisted digest
metadata; if content has expired, been scrubbed, or changed, the replay fails
closed instead of returning a stale copy. Provider-side session retention and
deletion remain external/unverified; this feature must remain restricted to
eligible public/synthetic data until provider retention controls are verified.

