# Governed outbound email provider contract

## Current implementation

The Revenue Engine owns sender identity, workspace scope, consent evidence,
suppression state, approval snapshots, rate limits, message drafts and queue
records. The deterministic content gate runs at draft creation and again when
the message is submitted/queued for approval.

`app/outreach/providers/base.py` defines the provider-neutral send contract.
`UnconfiguredEmailProvider` remains the default and fails closed.

An optional Resend adapter is implemented in
`app/outreach/providers/resend.py`. It uses the fixed
`https://api.resend.com/emails` endpoint, disables redirects, bounds request
timeouts, validates the request and provider response, and passes the stable
transactional-outbox idempotency key through to Resend. Permanent 4xx
rejections are classified separately from transient transport, throttling and
server errors.

The outbox handler is registered only when
`OUTREACH_EMAIL_DISPATCH_ENABLED=true`,
`OUTREACH_EMAIL_PROVIDER=resend`, and a valid worker-only
`RESEND_API_KEY` are configured. It reloads the exact workspace message and
revalidates the active sender, consumed founder approval, exact approved
content snapshot, current contact address, consent/legal basis, lead
suppression and active communication stop state before each attempt. Provider
calls occur outside database transactions. Provider acceptance is persisted
with the provider message identifier and audit event; provider rejection is
persisted as a failed message. Provider timeouts remain retryable using the
same idempotency key.

A separate feature-gated signed inbound webhook route records minimized,
idempotent provider delivery/stop events for existing OS messages. Its bounded
JSON key ring (`OUTREACH_EMAIL_WEBHOOK_KEYRING_JSON`) pins each key ID to one
secret, provider, organization and workspace. Payloads cannot choose tenant
scope. Unknown key IDs fail closed and do not fall back to legacy configuration
when a key ring is configured. Reply, opt-out and bounce stop behavior is
monotonic; provider events cannot create leads, grant approvals or send
messages.

## Operational and security requirements

1. Keep outbound dispatch disabled until a dedicated provider account, verified
   sending domain, SPF/DKIM/DMARC, sender authorization and webhook keyring are
   configured and reviewed.
2. Store `RESEND_API_KEY` only in the worker secret store. Never expose it to
   the frontend, prompts, logs or source control.
3. Restrict worker egress to the fixed provider endpoint and required DNS.
   Keep redirects disabled and request timeouts bounded.
4. Treat provider acceptance as acceptance, not delivery. Reconcile delivery,
   bounce and reply state only from authenticated provider events.
5. Preserve the same idempotency key across retries. Resend's idempotency
   retention window is finite; ambiguous outcomes after that window require
   manual reconciliation rather than a blind resend.
6. A stop event racing an already in-flight provider request cannot recall a
   message. Record provider acceptance without clearing the stop state.
7. Founder approval, consent and suppression are OS-owned. The provider never
   owns CRM, approval, consent, audit or message lifecycle state.

## External activation gates

The code adapter is present and CI-tested, but no live provider activation is
claimed. Founder-controlled tasks remain: create/configure the provider
account, verify domain DNS, provision worker-only credentials, configure
workspace-pinned webhook keyring entries, enforce egress, and run synthetic
end-to-end send/reply/opt-out/bounce and ambiguous-timeout recovery checks.
