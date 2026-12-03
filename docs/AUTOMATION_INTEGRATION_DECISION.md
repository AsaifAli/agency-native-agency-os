# Automation Integration Decision Record

**Status:** Architecture approved for synthetic-data implementation; n8n deployment and external handlers are not enabled.
**Scope:** Internal AI-Native Agency OS automation only. This is not a customer-facing workflow-builder or hosted automation product.

## Decision

Keep PostgreSQL and the Agency OS API as the sole owners of business state, authorization, approvals, execution records and audit. Keep the existing Python worker and transactional outbox as the durable delivery boundary. Evaluate self-hosted n8n as the integration/control-flow adapter for schedules, webhooks, SaaS connectors and notifications. Do not introduce a second durable queue or let n8n write core database tables.

The outbox registry now contains one explicitly opt-in handler for `revenue.website_lead_received`. It remains disabled by default; no n8n instance, webhook destination or secret is configured, and no provider-facing side effect is active.

## n8n licensing review

The n8n Help Center's 6 October 2026 guidance says the self-hosted Community edition runs under the Sustainable Use License (SUL). It permits internal organizational workflow creation and operation, including agency workflows operated for clients, provided clients cannot access or change workflow logic. The official license documentation also restricts use to internal business purposes and excludes selling/hosting n8n functionality as a service.

For this project:
- Internal agency staff may build and operate workflows for internal operations.
- Do not expose the n8n editor, API, MCP surface, workflow configuration or credential management to clients.
- Do not turn n8n into a hosted customer automation product or white-label it.
- Do not collect client-owned third-party credentials or connect client accounts until the exact use case has been checked against current n8n guidance and, where ambiguous, confirmed in writing with n8n.
- Re-check the current SUL, Enterprise-only features and third-party node licenses before deployment or upgrades. This is an engineering assessment, not legal advice.

References:
- https://support.n8n.io/article/can-i-use-your-license-for-my-use-case
- https://github.com/n8n-io/n8n-docs/blob/main/docs/n8n-community-license/README.md
- https://github.com/n8n-io/n8n/blob/master/LICENSE.md

## Trust boundary and data flow

1. A business mutation and its versioned outbox event commit in one PostgreSQL transaction.
2. A least-privilege Python worker claims the event under its workspace maintenance capability and commits the lease before any network call.
3. The opt-in Python adapter delivers only `revenue.website_lead_received` with a minimized allowlist (event/org/workspace/lead references, source, submission ID and idempotency key). It signs the canonical JSON body with HMAC-SHA256 and sends timestamp/key-ID headers to a fixed HTTPS URL. The n8n receiver must verify the signature in constant time, enforce a bounded timestamp replay window, and persist the event ID/idempotency key before processing. Receiver-side replay protection is not yet implemented.
4. n8n orchestrates integrations and calls authenticated Agency OS API actions. It never connects directly to PostgreSQL, Redis internals, worker capability functions or private schemas.
5. The OS API independently rechecks principal, organization/workspace scope, role, consent/suppression, policy, approval and idempotency. n8n's possession of a webhook secret is not user or founder authority.
6. The OS persists outcomes and audit records. Delivery is at-least-once; duplicate webhook delivery and retries must be harmless. External effects must use provider idempotency where supported and a reconciliation path where not.

## Mandatory security controls before enabling n8n

- Private network exposure only; no public editor. Require SSO/MFA or an equivalent strong access boundary for operators.
- Separate dev, staging and production instances/credentials. No production credential reuse in tests.
- Disable unused nodes and community nodes by default; admit each node through dependency, source, permission and egress review. Restrict Code/Execute Command capabilities and filesystem access.
- Deny direct database credentials and arbitrary outbound network access. Apply explicit egress allowlists, DNS controls, request timeouts, payload/response size limits and concurrency limits.
- Store secrets in the approved secret manager; never put credentials in prompts, workflow JSON, event payloads, execution logs or source control. Rotate and revoke credentials.
- Classify and minimize event data before crossing the boundary. Default to synthetic/public data; confidential or client data requires documented policy/runtime eligibility and authorization.
- Restrict workflow editing to named internal operators. Require review, versioned exports, test evidence and controlled promotion between environments.
- Redact execution inputs/outputs and set bounded execution-history retention. Ensure deletion/retention covers n8n execution data and backups.
- Alert on delivery lag, retry exhaustion, dead letters, signature failures, workflow failures and unexpected egress. Keep a global disable switch and a documented recovery/reconciliation procedure.

## First synthetic acceptance workflows

Implement and prove these before any external side effect:
1. Lead-created event -> n8n receives a signed, minimized event -> calls a read-only OS endpoint -> records correlated outcome. Verify workspace isolation and duplicate delivery.
2. Approved-outreach event -> n8n can only request the authenticated OS send action. The OS rechecks sender approval, consent, suppression, rate limits and stop conditions at execution time. Verify reply/opt-out/bounce stops; no unapproved send occurs.
3. Project onboarding event -> n8n requests OS project/task creation through authenticated APIs. Verify idempotent replay, approval boundaries, workspace isolation and audit correlation.

For each workflow, test duplicate delivery, worker death before/after network call, timeout, 429/5xx, invalid signature, expired timestamp, stale approval, revoked access, dead-letter recovery, cancellation and reconciliation. Use synthetic records and a provider stub. Do not send real email, place calls, provision customer systems or use client credentials during acceptance.

## Implementation status

| Capability | Status |
|---|---|
| Transactional outbox and event schema version | Implemented |
| Leased claiming, heartbeat, bounded retry and dead-letter recovery | Implemented; CI-verified |
| Founder-only, workspace-scoped dead-letter inspection | Implemented; CI-verified |
| Minimized HMAC-signed n8n outbox adapter | Implemented; response-streaming hardening passed in main CI run [47060355610](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/47060355610) on `90ec7e9` |
| External outbox handler registration | One website-lead handler; disabled unless explicitly configured |
| Receiver signature verification and replay/idempotency ledger | Planned; not implemented |
| Authenticated OS action endpoints for workflow use | Partial; existing APIs must be individually reviewed |
| n8n deployment, hardening and license sign-off | Not performed |
| Synthetic lead, outreach-stop and onboarding end-to-end proofs | Not performed |

**Verification note:** the current main commit `90ec7e9` passed the founder-run full PostgreSQL Compose suite (1,549 tests) and GitHub Actions run [47060355610](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/47060355610), including the adapter's response-streaming hardening tests. This verifies the code path only; it does not verify an n8n receiver, deployed webhook, external destination, replay ledger or live side effect.

**Release gate:** no external workflow handler is enabled until the adapter, authorization checks, synthetic end-to-end acceptance tests, observability and recovery behavior are reviewed and pass CI. Production remains a separate no-go decision.
