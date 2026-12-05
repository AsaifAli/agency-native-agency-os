# Outbound email dispatch

The worker has an opt-in Resend adapter for approved outreach messages. It is disabled by default. Enable only after a dedicated Resend account, verified sending domain, SPF/DKIM/DMARC, provider webhook keyring, sender approval, consent evidence, and workspace-specific operational review are configured.

Set `OUTREACH_EMAIL_DISPATCH_ENABLED=true`, `OUTREACH_EMAIL_PROVIDER=resend`, and `RESEND_API_KEY` in the worker secret store only. Do not place the key in prompts, logs, source control, or the frontend. The adapter uses the fixed `https://api.resend.com/emails` endpoint, disables redirects, and sends the transactional outbox idempotency key as `Idempotency-Key`.

Every attempt rechecks the queued message, exact workspace, active sender, consumed founder approval and content snapshot, current CRM email, consent/legal basis, lead suppression and active communication blocks. Provider calls happen outside database transactions. Transient errors are retried by the outbox; permanent 4xx rejections are persisted as failed. Provider idempotency protects the crash-after-acceptance-before-persistence window; retries must remain within Resend's documented 24-hour idempotency window. A stop event racing an already in-flight provider request cannot recall a message; provider acceptance is recorded without clearing the stop state.

This integration does not configure a provider account, DNS records, webhook credentials, or enable sending. Those remain external founder-controlled steps.
