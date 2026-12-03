# Outbox Operations Runbook

## Scope and safety boundary

The transactional outbox is the durable hand-off between committed OS state and asynchronous consumers. Delivery is at-least-once. A worker crash after an external side effect but before acknowledgement can cause redelivery; exactly-once external effects are not guaranteed.

The handler registry includes one internal `operations.alert.lifecycle` sink. It validates an alert event whose workspace-scoped alert and audit records are already committed, then acknowledges the event without an external side effect. No provider-facing alert handler is registered. The optional n8n website-lead adapter is registered only when explicitly enabled. Do not register another provider-facing handler until its idempotency, timeout, authorization, and reconciliation contract has been reviewed and tested. Generic dead-letter replay is not available and must remain disabled until replay safety is demonstrated.

The founder-only operational API exposes aggregate health and redacted dead-letter metadata. It does not expose event payloads, idempotency keys, aggregate identifiers, provider response bodies, or raw handler errors.

## Health endpoint

For an authorized founder session:

`GET /v1/orgs/{org_id}/workspaces/{workspace_id}/outbox/summary`

The endpoint is scoped to the exact organization and workspace and requires membership, workspace access, and founder authority. It returns counts, oldest eligible pending-event age, expired lease count, exhausted pending count, configured thresholds, and warning names.

The founder-only durable alert lifecycle is available at `GET /v1/orgs/{org_id}/workspaces/{workspace_id}/operational-alerts`, `POST /v1/orgs/{org_id}/workspaces/{workspace_id}/operational-alerts/reconcile`, and `POST /v1/orgs/{org_id}/workspaces/{workspace_id}/operational-alerts/{alert_id}/acknowledge`. Reconciliation converts the current outbox warning keys into deduplicated workspace records, increments occurrence counts only when an incident first appears or recurs after resolution, resolves cleared conditions, and reopens a condition if it recurs. Acknowledgement is idempotent and records the acting founder in the alert and audit trail. All routes require membership, exact workspace access and founder authority. This is internal alert state only; no email, chat, paging or other external notification is sent.

The founder-authorized Prometheus snapshot is available at `GET /v1/orgs/{org_id}/workspaces/{workspace_id}/outbox/metrics`. It exports lifecycle counts plus oldest eligible pending age, expired leases and exhausted pending counts. It deliberately has no organization/workspace labels, event payloads, IDs or provider error text. The founder metrics route uses the normal Agency OS authenticated-session flow and explicit founder authority. For unattended scraping, use the separate machine-authenticated route: `GET /v1/monitoring/orgs/{org_id}/workspaces/{workspace_id}/outbox/metrics` with `Authorization: Bearer <machine-identity-token>`. Provision its credential through the existing founder-authorized, approval-gated `POST /v1/orgs/{org_id}/machine-identities` API. The identity must have `subject_type=service`, the sole scope `outbox:metrics:read`, `allowed_data_classes=["synthetic"]`, and `ttl_days` between 1 and 7. No session or tool invocation scope is needed. The endpoint rejects a different organization/workspace, any non-service identity, any extra scope, and any non-synthetic grant. Successful scrapes update `last_used_at` and create a `machine_identity.metrics_scraped` audit event. The raw bearer is returned only once; store it in a secret manager or a tightly permissioned Prometheus secret file, never in source control, labels, prompts or logs. Rotation is a controlled replacement: provision a new identity with founder approval, update the scraper secret, verify a successful scrape, then revoke the old identity with the required approval. There is no automatic credential refresh. The metrics handler always filters to the credential's exact workspace. Important RLS nuance: PostgreSQL's current outbox policy also makes rows with `workspace_id IS NULL` visible to a machine principal within the same organization; these organization-level rows are deliberately excluded by the metrics query. Do not add a generic outbox-list/read endpoint to this monitoring identity or treat its database role as workspace-only. The PostgreSQL integration test now asserts same-organization null-workspace visibility, neighboring-workspace denial, cross-organization denial, and revocation; its CI execution is pending. Deployed Prometheus scrape validation remains outstanding. Do not use founder browser-session tokens for unattended scraping, expose either route publicly, or bypass OS authorization.

The default warning thresholds are initial operational values, not an agreed service-level objective:

| Signal | Default threshold | Meaning |
|---|---:|---|
| Eligible pending age | 900 seconds | Oldest pending event whose retry delay has elapsed |
| Expired leases | 1 | Processing event whose lease expiry is in the past |
| Dead letters | 1 | At least one event exhausted its delivery attempts |
| Exhausted pending | 1 | Pending event has reached its configured maximum attempts |

Thresholds are configurable through the corresponding `OUTBOX_*_WARNING_*` settings. Tune them only after defining delivery SLOs and expected event volume.

**Important:** the endpoint reports warning state; it does not itself page, email, or notify anyone. External alert delivery is a separate integration and must use an authenticated, authorized OS action.

## Triage procedure

1. Confirm the organization and workspace in the founder console before investigating. Do not broaden a query to another workspace.
2. Read the summary and record the timestamp, counts, and warning names in the incident record.
3. For expired leases, inspect worker health, restart history, database connectivity, and worker logs. Lease recovery is performed by the worker's reconciliation path; do not manually clear leases as a first response.
4. For aged pending events, verify that a compatible handler is registered for the event type and schema version, and that the worker is running. An unregistered event type is deliberately not claimed.
5. For dead letters, inspect the redacted dead-letter list:
   `GET /v1/orgs/{org_id}/workspaces/{workspace_id}/outbox/dead-letters?limit=50`
   Use event ID and event type to correlate with authorized server-side logs. Do not copy payloads, secrets, or raw provider errors into tickets or chat.
6. Identify the root cause before changing configuration or code. Check whether the event was already accepted by an external provider before considering any retry or compensation.
7. Record the diagnosis, approval (if required), remediation, and verification in the audit trail / incident record.

## Recovery rules

- Prefer worker reconciliation and normal bounded retry behavior.
- Do not update outbox rows directly in production to force delivery, reset attempts, change ownership, or extend leases.
- Do not replay a dead-letter event through an ad hoc script, SQL statement, UI control, or provider console.
- Before any future replay capability is approved, require a reviewed idempotency ledger or provider idempotency key, explicit authorization re-checks, workspace scoping, a bounded retry budget, duplicate-side-effect tests, and an audit record linking the original event to the replay.
- If an external side effect may have succeeded but acknowledgement failed, reconcile against the provider using its stable reference/idempotency key before taking further action.
- If provider acceptance cannot be determined safely, stop and escalate to the founder; do not guess.

## Release gate for new handlers

A handler may be registered only after tests cover:

- Duplicate delivery and concurrent workers.
- Worker termination after provider acceptance but before acknowledgement.
- Provider connect/read/overall timeouts and bounded response size.
- Provider 429/5xx behavior without nested unbounded retries.
- Stale approval, revoked membership/consent, suppression, and workspace authorization.
- Lease loss and claim-generation fencing.
- Reconciliation, compensation (where applicable), and sanitized failure logging.

Never enforce a handler timeout by abandoning or killing a Python thread. The underlying provider request may continue and cause an external side effect after the worker believes it has timed out. Use provider-native bounded timeouts and safe cancellation semantics.

## Current limitations

- Durable internal operational alerts can be listed, reconciled and acknowledged through founder-only endpoints; no external alert-notification channel is configured by this runbook.
- No generic DLQ replay or recovery endpoint is enabled.
- No provider-facing alert-notification handler is registered. The internal alert lifecycle sink is the only always-registered handler; the n8n website-lead adapter remains opt-in.
- Operational thresholds are defaults and have not been validated against a production SLO.
- A warning response is observability, not proof that the underlying event can be safely replayed.
