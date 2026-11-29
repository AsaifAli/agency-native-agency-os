# Operational Alerting Design

Status: design contract; implementation not yet started.

## Purpose and boundaries

Operational alerts are durable, founder-visible records for actionable conditions detected by the Agency OS. They are not customer support cases, execution records, audit events, or outbound notifications.

The existing operations exception inbox is a live projection of pending approvals, failed/retrying executions, and blocked tasks. The outbox summary is a live health calculation. Neither is a durable alert lifecycle. Support cases categorized as incidents remain client-support records and must not be repurposed as infrastructure alerts.

The OS remains the source of truth. No email, chat, webhook, pager, or other external delivery is enabled by this design. The n8n adapter may transport an explicitly approved event in a later release, but it cannot create, acknowledge, resolve, or bypass OS alert state.

## Initial signal scope

Start with bounded, deterministic signals already available from persisted OS state:

- Outbox pending age exceeds its configured warning threshold.
- One or more outbox delivery leases have expired.
- Dead-letter count reaches its configured warning threshold.
- Exhausted pending events are detected.

Do not create alerts from transient in-memory observations, raw exception strings, provider response bodies, secrets, or untrusted event payload content. A signal must include a stable source identifier and a deterministic condition evaluation.

## Record identity and isolation

An alert is unique by:

`(org_id, workspace_id, source, alert_key)`

- `org_id` and `workspace_id` are mandatory and immutable.
- `source` is a code-owned identifier such as `outbox`.
- `alert_key` is a stable code-owned identifier such as `dead_letter_threshold_exceeded`.
- Do not use event payloads, customer text, email addresses, or provider error text in the key.
- Enforce uniqueness in PostgreSQL, not only in application code.
- Enforce composite workspace foreign keys, tenant RLS, and least-privilege API/worker grants.
- Every read and mutation must include the exact organization and workspace scope. Founder authority is an explicit grant, not inferred from owner/admin membership.

The record should contain only the minimum operational facts needed to triage: severity, status, first/last observed timestamps, occurrence count, last transition timestamp, and a small allow-listed structured facts object. Never persist raw payloads or unrestricted error text.

## Lifecycle

Initial states:

- `active`: condition is currently present.
- `acknowledged`: founder has explicitly acknowledged the active condition.
- `resolved`: a later successful reconciliation proves the condition is absent.

Transitions:

- First detection creates an `active` record.
- Repeated detections update `last_observed_at` and increment `occurrence_count`; they do not create duplicate alerts or repeated transition events.
- A founder acknowledgement changes `active` to `acknowledged` and records actor/time in the same transaction as the audit event.
- A subsequent observation while still present updates observation metadata but preserves `acknowledged`.
- A successful reconciliation that proves the condition absent changes `active` or `acknowledged` to `resolved`.
- If a resolved condition recurs, reopen the same deterministic alert identity as `active`, preserve its history, and emit a new transition event.
- A failed or incomplete reconciliation must never resolve an alert.

All state changes use row locks or conditional updates and are committed atomically with the corresponding append-only audit event and transactional outbox event. External calls remain outside database transactions.

## Reconciliation and reliability

- Run reconciliation as a bounded worker maintenance stage with persisted execution/attempt evidence.
- Use one deterministic observation timestamp per reconciliation pass.
- Make upserts and transitions idempotent under at-least-once execution.
- Use PostgreSQL uniqueness and conflict-safe updates to handle concurrent workers.
- Reconcile both present and absent conditions; absence can resolve an alert only after the source query completes successfully.
- Bound query scope, batch size, duration, and concurrency.
- Worker shutdown must stop starting new reconciliation stages; in-flight bounded DB work may finish cooperatively.
- A failed reconciliation is visible as a worker/operations failure, not as a successful empty result.

## API and dashboard contract

Founder-only endpoints should be workspace-scoped:

- List alerts with bounded pagination and optional status/severity filters.
- Read one alert by ID within the exact organization/workspace.
- Acknowledge an active alert with an explicit founder action.
- No generic resolve, delete, replay, or bulk-mutation endpoint. Resolution is derived from successful reconciliation.

Responses must omit internal payloads, idempotency keys, credentials, raw provider errors, and unrelated workspace identifiers. Cross-workspace IDs must behave as not found. The dashboard is read-only except for explicit acknowledgement; it must not retry jobs or perform provider actions.

## Audit and event contract

Audit events should record alert creation, acknowledgement, resolution, and reopening with:

- alert ID and stable alert key;
- prior and next status;
- actor identity for human actions, or a bounded worker identity for automated transitions;
- source and transition timestamp;
- a sanitized, allow-listed summary.

Transactional outbox events should be emitted only for meaningful lifecycle transitions, not every repeated observation. Event handlers must remain disabled until a consumer has a stable idempotency ledger, bounded provider timeouts, authorization rechecks, and duplicate/timeout/recovery tests. No external notification is implied by storing an outbox event.

## Retention and recovery

- Alert records and transition audit evidence follow the OS retention policy and applicable workspace/client policy.
- Acknowledgement is not deletion and does not suppress recurrence.
- No manual SQL edits or ad hoc event replay are supported.
- Before destructive retention, deletion and backup cleanup must preserve required audit evidence and follow the approved deletion/recovery process.

## Implementation gates

Do not ship the model/API/worker until all of the following are covered:

1. Migration tests for fresh and upgraded PostgreSQL schemas, composite workspace integrity, unique alert identity, and RLS.
2. API tests for founder authorization, ordinary-member denial, cross-workspace isolation, bounded pagination, and payload minimization.
3. Concurrency tests for duplicate observations and competing transitions.
4. Idempotency tests for retries, worker crashes, and ambiguous commits.
5. Lifecycle tests for detection, repeated observation, acknowledgement, resolution, failed reconciliation, and recurrence/reopening.
6. Audit and outbox atomicity tests, including rollback behavior.
7. Worker lease/shutdown/recovery tests.
8. Dashboard tests proving no provider side effect or generic replay control exists.

Until these gates pass, the existing health summary remains an ephemeral warning calculation and must not be described as durable alerting.
