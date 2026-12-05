# Revenue Agent Research Capture and Founder Review

## Purpose

The Revenue Engine can capture public-source company research as a durable draft without creating a CRM lead, contact, or outbound message. The founder decides whether the draft is suitable for CRM promotion.

## Agent tool

- Tool key: `revenue.lead.research.capture`
- Version: `1.1.0`
- Risk: `write_draft`
- Eligible data class: `public` only
- Required grants: `tools:invoke` and `tool:revenue.lead.research.capture`
- Requires a machine identity and active public-data session.

Required input:
- Company name and concise research summary.
- 1–10 source references, each a public HTTPS URL.
- Fit and confidence scores (0–100).
- Optional buying signals and risks.

The schema rejects contact fields and arbitrary extra properties. It rejects non-HTTPS, localhost, private/local hostnames and private/reserved IP source references. The OS stores source URLs supplied by the research agent; it does not fetch or independently verify those sources in this tool. Each structured buying signal must reference one of the supplied source URLs and include an observation timestamp, confidence score and evidence excerpt. Unstructured buying-signal text is stored as an explicitly unverified agent hypothesis.

All input is passed through the Data Protection Gateway before schema validation and persistence. Secret-like values are blocked and PII patterns are redacted. The draft stores the machine identity, workspace, source references, scores, evidence, idempotency key and review status. The OS ignores the agent-provided fit score for prioritization and computes the stored fit score deterministically from structured signal type, confidence and evidence age, with explicit risk penalties. Evidence freshness decays linearly to zero over 365 days; risk penalties are 10 points per item, capped at 40. With no structured evidence the score is zero. This is a transparent triage heuristic, not a purchase-intent prediction. It does not store email addresses, phone numbers or contact records.

## Founder-controlled workflow

1. An authorized machine identity captures a public research draft.
2. The draft is stored with status `pending_review`; no CRM lead or contact is created.
3. Founder Authority lists and reviews pending drafts.
4. The founder explicitly approves or rejects the draft. Review notes pass through DPG.
5. Only an approved draft can be promoted.
6. Promotion creates a CRM lead and its `LeadResearchRecord` in one database transaction, attributes the CRM creation to the approving founder, marks the draft `promoted`, and writes an audit event.
7. Repeated promotion requests return the existing lead rather than creating a duplicate.
8. Before promotion, a conservative company identity check compares the candidate against CRM leads in the same organization/workspace, normalizing common terminal legal forms (for example, Inc., Ltd. and Pvt. Ltd.). A possible match returns HTTP 409 for founder review; no automatic merge occurs. This is deterministic normalization, not fuzzy matching or global entity resolution.

No step sends email, calls prospects, adds contact details, changes consent, or dispatches external communications.

## Founder API

- `GET /v1/orgs/{org_id}/workspaces/{workspace_id}/lead-research-drafts`
- `POST /v1/orgs/{org_id}/workspaces/{workspace_id}/lead-research-drafts/{draft_id}/review`
- `POST /v1/orgs/{org_id}/workspaces/{workspace_id}/lead-research-drafts/{draft_id}/promote`

All three routes require Founder Authority in the target organization. Promotion is separate from approval so review and CRM creation remain explicit actions.

## Remaining work

- [x] Founder review and promotion UI added at `/research-drafts` in PR #39; frontend build verification remains pending.
- [x] Add a single-URL public source fetch adapter/tool for explicit agent-supplied URLs (Firecrawl v2, DPG-sanitized, bounded, fail-closed). This is not a discovery crawler or claim verifier; account/key and external security controls remain unconfigured.
- [x] Add conservative cross-source company identity deduplication at founder promotion: Unicode/case/punctuation normalization and terminal legal-form suffix handling are compared only within the exact organization/workspace. Ambiguous/fuzzy entity resolution remains intentionally out of scope; possible matches block promotion for founder review rather than auto-merging.
- Add client-specific data policy and runtime eligibility before any commercial/client data is admitted.
- Add controlled Revenue tools for CRM updates, opportunity creation and proposal preparation.
- Keep outbound communication, pricing, contracts and payments behind their existing approval and suppression controls.


## Controlled public-source fetching

- Tool key: `revenue.lead.research.source.fetch` (version `1.0.0`).
- Uses the fixed Firecrawl v2 `/scrape` endpoint, one explicit HTTPS URL per call, Markdown-only/main-content extraction, a bounded provider timeout, a 20,000-character output cap and no application-side redirect following.
- Rejects credentials, non-HTTPS URLs, non-standard ports, fragments, localhost/private/reserved IPs and private/local host suffixes. If Firecrawl reports a final source URL on a different hostname, the fetch is rejected for manual review.
- Provider credentials are read only from the worker/API process environment as `FIRECRAWL_API_KEY`; the key is never accepted in tool input or returned to the agent. Missing credentials fail closed.
- Returned title and page text pass through the Data Protection Gateway before being returned. The content is untrusted source material, not verified fact; agents must preserve the supplied URL and observation time when citing claims. The fetch tool does not create leads, contact people, crawl domains, enrich contacts, send outreach or independently prove claims.
- External activation requires a Firecrawl account/key, account-side retention review, rate/cost limits and worker egress policy. Do not send client/confidential data to this public research provider.
