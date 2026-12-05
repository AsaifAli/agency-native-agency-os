# Governed outbound email provider contract

## Current code boundary

The Revenue Engine owns sender identity, workspace scope, consent evidence,
suppression state, approval snapshots, rate limits, message drafts and queue
records. The deterministic content gate runs both when a draft is created and
again when it is submitted/queued for approval.

app/outreach/providers/base.py defines the provider-neutral send contract.
UnconfiguredEmailProvider is the default and raises without claiming
acceptance or delivery. No live provider is selected, no credentials are
required by the domain package, and no send worker is registered by default. A separate feature-gated signed inbound webhook route records provider delivery/stop events for an existing message; it does not send messages or create CRM records. It supports a bounded JSON key ring (`OUTREACH_EMAIL_WEBHOOK_KEYRING_JSON`) with up to 100 distinct key IDs, each pinned to one secret, provider, organization and workspace. The request's key ID selects the preconfigured binding; payloads cannot select or override tenant scope. Unknown key IDs fail closed and do not fall back to legacy single-workspace configuration when a key ring is configured. Authentication header fields are ASCII allow-listed before cryptographic comparison to avoid malformed Unicode input causing unhandled exceptions. Legacy single-workspace variables remain supported when no key ring is supplied.

## Requirements for a future live adapter

A provider adapter must:

1. Accept only an EmailSendRequest constructed from a workspace-authorized,
   founder-approved OS message.
2. Treat message_id as the OS correlation key and honor the stable
   idempotency_key across retries. If the provider cannot deduplicate a
   repeated send, it is not eligible for automatic retry.
3. Return a provider name and bounded provider message identifier. Never return
   raw response bodies, credentials, or recipient content in exceptions/logs.
4. Disable redirects, use fixed server-side destinations, bound connection and
   response time, and restrict worker egress to the approved provider.
5. Never own CRM, approval, consent, suppression, audit or message lifecycle
   state. Agency OS persists the authoritative result.
6. Recheck sender activation, exact approval snapshot, current consent,
   contact/recipient identity, lead suppression and stop state immediately
   before dispatch. A provider response is not proof of delivery.
7. Process signed provider events idempotently and stop queued follow-ups on
   reply, opt-out or bounce. Delivery/bounce outcomes must reconcile against the
   original OS message ID and provider message ID.

## Explicitly deferred

Provider credentials, domain verification, sender mailbox setup, live send
handlers, signed provider webhook secrets/key-ring entries, provider-side idempotency behavior
and network egress rules are external activation tasks. The current code must
not send email until those controls and the dispatch state machine are
implemented and independently tested.
