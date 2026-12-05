# Sellbird integration boundary

## Decision

Sellbird is an independent prospecting/outreach application distributed under
AGPL-3.0. Agency OS does not vendor, fork, import or link its implementation.
Any separately operated Sellbird deployment and any future connector remain
license-isolated; obtain legal review before distributing a combined deployment
or making network-service modifications to Sellbird.

## Implemented connector slice

`app/integrations/sellbird_csv.py` parses Sellbird's documented prospect CSV
format as an import boundary. It enforces UTF-8, a 5 MiB byte cap, 5,000-row
limit, required/unique headers, duplicate identity rejection, public HTTPS
source URLs and bounded field lengths. The adapter records the source email
quality label and score as untrusted metadata only.

Every parsed candidate is quarantined for founder review. Consent is always
`unknown`; outreach eligibility is always false. An opted-out/suppressed source
status is retained as a suppression signal. A verified email label from Sellbird
is not accepted as Agency OS verification, and an absent opt-out row is not
evidence of permission to contact.

## Not implemented / activation gates

- No automatic CRM/contact creation, consent grant, sender activation, campaign
  creation, approval, or email dispatch is performed by this parser.
- No direct Sellbird database access, API credentials, webhooks, or remote
  process control is enabled.
- A later authenticated import endpoint must persist candidates into an
  OS-owned quarantine/review workflow, bind each import to one org/workspace,
  deduplicate within that scope, apply DPG and audit, and require founder review.
- Any email campaign must use the Agency OS outbound-message queue, its
  consent/legal-basis checks, sender allowlist, suppression and stop controls,
  approval snapshot, idempotent outbox and configured OS email provider.
- Live sending and Sellbird autopilot remain disabled unless separately approved
  and proven against synthetic recipients.
