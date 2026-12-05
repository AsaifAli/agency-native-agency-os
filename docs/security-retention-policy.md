# Security retention policy

This policy applies to the internal Agency OS database. It is implemented as
bounded, workspace-scoped maintenance; it does not authorize production data
deletion or override client contracts, legal holds, or founder approval gates.

## Current defaults

| Record | Retention | Action | Preserved |
|---|---:|---|---|
| Browser sessions | 30 days after expiry/revocation | Delete through the existing audited worker-only PostgreSQL function | Audit events |
| Agent sessions | 90 days after terminal state | Replace the free-text purpose with a fixed marker | Session ID, workspace, machine identity, status, data class, timestamps, execution references, legal hold, audit |
| Tool invocation payloads | 180 days after completion | Replace request payload with an empty object and clear result | Invocation ID, workspace, machine identity, session reference, tool/version, idempotency key, request hash, status, error code, legal hold, timestamps, audit |
| Artifact extracted text | 90 days after inspection or earlier artifact `retention_until` deadline | Set inspection status to `erased`; clear extracted text, digest, parser identifiers and redaction counts | Original object bytes, artifact identity, lifecycle state, scan evidence, content-inspected timestamp, retention metadata and audit |
| Machine identities | No automatic deletion | Retain revoked/expired identity metadata | Credential digest, prefix, scopes, revocation/expiry and usage metadata |

The 90-day and 180-day values are initial internal defaults and can be
overridden with `AGENT_SESSION_METADATA_RETENTION_DAYS`,
`TOOL_INVOCATION_PAYLOAD_RETENTION_DAYS`, and
`ARTIFACT_EXTRACTED_TEXT_RETENTION_DAYS`. Bounds are 1–3650 days.

## Approved deletion workflow

The OS exposes `POST /v1/orgs/{org_id}/workspaces/{workspace_id}/data-deletions/approval-binding`
to return the exact `client_data.delete` resource ID and request payload for a
founder approval. After approval, the caller submits
`POST /v1/orgs/{org_id}/workspaces/{workspace_id}/data-deletions`. The durable
ledger currently supports only agent-session metadata and tool-invocation
payloads. The worker rechecks the workspace scope and legal hold, scrubs only the
approved payload fields, records a receipt and audit event, and moves persistent
failures to manual review after five attempts with bounded exponential backoff.
The local receipt includes a SHA-256 digest bound to the request, workspace,
target, policy version and effect. The status endpoint labels completion as
application-database-target-only and explicitly reports that external stores
are not verified. Replays with the same idempotency key return the
original request; a second request for the same target is rejected.

Legal-hold flags exist on agent sessions and tool invocations. Retention skips
held records and the deletion worker rechecks holds immediately before mutation.
PostgreSQL triggers prevent the normal application and worker roles from setting
or clearing holds. Hold administration is currently a trusted database/migration
operation, not an application API. Artifact holds continue to be enforced by the
artifact lifecycle and exact-version deletion flow.

## Replay and execution safety

Tool invocation rows are idempotency tombstones. The retention worker never
deletes them or their idempotency keys/request hashes. If a matching retry
arrives after its result payload has been purged, the gateway returns HTTP 410
with IDEMPOTENCY_RESULT_EXPIRED; it does not execute the tool again.
A request with a different hash remains an idempotency conflict.

## Execution boundary

Session, tool-payload and artifact-derived-text scrubbing runs only after the worker has claimed the
exact workspace maintenance capability. Each table is processed in a separate
bounded batch with row locks and SKIP LOCKED. Changes and their minimal audit
events commit in the same transaction. The worker does not enumerate tenant
workspaces or receive a table-wide RLS bypass.

## Isolated execution

The optional sandbox runtime accepts bounded Python source only for explicitly
sandbox-pinned agents using synthetic or public data. The worker validates its
live execution lease and deadline, checks the Data Protection Gateway result,
and signs the request to a host-run broker. The broker requires the host Docker
daemon to have gVisor `runsc` registered and an exact local image ID pinned.
Each fresh container has no network, a non-root user, read-only root, no
capabilities, no-new-privileges, CPU/memory/PID/file limits, bounded time and
streamed output caps. API and worker Compose services do not mount the Docker
socket; the host-run broker is the only component with Docker Engine access.
The broker's nonce cache is process-local, so it must remain single-instance.
The local host runsc setup and hostile-code isolation still require verification.

## Not yet covered

- Physical object-storage deletion is not automatic. It remains founder-approved and exact-version; provider inventory/orphan reconciliation and workspace/client-wide erasure are not yet implemented. Derived-text scrubbing does not delete source bytes.
- Operational logs, traces, backups and provider-side records need explicit
  retention and deletion contracts. Backup expiry and restore-time tombstone
  replay are not implemented. The current deletion ledger is stored in the same
  database and cannot by itself prevent an older backup from resurrecting data.
- Provider-side credential/data deletion receipts and broad business-record,
  workspace-wide and client-wide erasure are not implemented. Existing Vault
  credential cleanup and artifact exact-version deletion remain separate flows.
- No compliance certification or legal retention compliance is implied.

## Rollout

Apply the schema migration and run the isolated PostgreSQL suite before any
deployment. This change does not run a cleanup job against production data and
does not deploy itself.
