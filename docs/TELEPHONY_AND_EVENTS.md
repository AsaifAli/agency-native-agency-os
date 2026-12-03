# Telephony and event foundation

## Current behavior

- `CallSession` stores inbound/outbound call records, CRM associations, provider references, consent status, outcome and summary.
- `CallTranscript` stores transcript text with language, source and redaction-review status.
- Authenticated APIs are scoped by organization and workspace.
- Call and transcript mutations create audit records and `OutboxEvent` rows in the same database transaction.
- `UnconfiguredTelephonyProvider` fails closed. It does not place calls or report fake success.
- The Founder Console has a read-only call-history page.

## API

- `GET /v1/orgs/{org_id}/telephony/calls?workspace_id=...`
- `POST /v1/orgs/{org_id}/telephony/calls`
- `PATCH /v1/orgs/{org_id}/telephony/calls/{call_id}`
- `POST /v1/orgs/{org_id}/telephony/calls/{call_id}/transcripts`
- `GET /v1/orgs/{org_id}/telephony/calls/{call_id}/transcripts`

Call creation records intent only. An outbound record starts as `planned`; an inbound record starts as `queued`. This API does not dial, answer, record audio, run speech recognition, or invoke an agent.

## Required before live telephony

1. Select a provider with Indian number availability, inbound routing, outbound caller ID, SIP/WebRTC support, signed webhooks, call status events, recording controls and exportable billing records.
2. Implement provider adapter and webhook signature verification. Verify timestamp, signature, provider account and event replay/idempotency before processing callbacks.
3. Add outbound authorization: consent/provenance, suppression and do-not-call checks, local time windows, rate limits, approved caller IDs and backend approval for sensitive calls.
4. Add inbound routing, caller identification and safe handoff to the founder.
5. Add speech-to-text and conversation extraction behind provider-neutral interfaces. Do not send confidential client data to a runtime until data-classification and provider eligibility policy permits it.
6. Implement recording disclosure/consent and store recordings only in private object storage. The database stores an object key, never a public URL.
7. Add retention, transcript redaction, access audit, deletion and export workflows before storing real client conversations.
8. Use the durable outbox dispatcher for explicitly registered event types. Row claiming/leases, heartbeats, bounded retries, dead-letter handling and reconciliation are implemented. The handler registry is intentionally empty, so no provider-facing or external side effect is enabled by default.

Before registering a handler, require all of the following:
- A stable consumer idempotency ledger keyed by the event idempotency key, committed atomically with the consumer's local state change. For external providers, use their idempotency facility where available; otherwise define a reconciliation/compensation strategy and keep the handler disabled until duplicate effects can be bounded.
- Finite provider connect, read and overall request timeouts; bounded response sizes and concurrency; no unbounded internal retry loops. Retry policy belongs to the outbox, not an opaque nested retry loop.
- Re-check authorization, consent, suppression, approval and workspace policy through authenticated OS actions at execution time. An outbox event or webhook secret is not authority.
- Treat lease loss as possible concurrent delivery. Never assume a heartbeat proves exclusive ownership; acknowledge/failure writes are fenced by the persisted claim generation and live lease.
- Tests for duplicate delivery, timeout after provider acceptance, worker crash before acknowledgement, provider 429/5xx, stale approval, revoked access and reconciliation.

Do not attempt to enforce a generic hard timeout by killing a Python handler thread: the provider request or external side effect may continue after the thread is abandoned. Handlers must use provider-native bounded timeouts and safe cancellation semantics.
9. Add PostgreSQL concurrency, replay, webhook-signature and cross-workspace security tests.

## Outbox contract

Each event has an event ID, event type, schema version, organization/workspace scope, aggregate type/ID, idempotency key and JSON payload. Business record and event are committed in one transaction. Delivery is intended to be at-least-once; consumers must be idempotent. Exactly-once external side effects are not promised.

## Suggested provider-neutral voice architecture

Telephony provider (PSTN/SIP) -> signed webhook/media bridge -> voice session adapter -> speech/LLM/TTS providers -> authenticated OS actions -> call record/transcript/outbox -> CRM timeline.

A LiveKit Agents integration is a candidate for the media/agent layer, not yet installed or configured. A telephony carrier/provider remains a separate choice. Do not add multiple voice frameworks.
