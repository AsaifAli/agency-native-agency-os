# Private AI business workflows

**Purpose:** Implement the first private AI operations tranche inside Agency OS. The OS remains the source of truth and authorization boundary; Claude Managed Agents supplies hosted reasoning only.

## Available OS tools

| Tool key | Claude custom tool name | Purpose | Risk |
|---|---|---|---|
| business.workflow.context.read | os_business_workflow_context_read | Read minimized source records and approved same-workspace knowledge | Read-only |
| business.workflow.draft.save | os_business_workflow_draft_save | Persist a source-validated workflow draft for founder review | Draft write |

Both tools are commercial-data-only. They are exposed by the existing Managed Agents custom-tool callback and pass through the same machine identity, session, workforce capability, Data Protection Gateway, idempotency, execution lease and audit checks as every other OS tool.

## Founder-controlled enablement

A runtime agent must have all of the following before it can call either tool:

1. An active Agent Registry version and active non-founder-reserved workforce member in the exact workspace.
2. A founder-provisioned machine identity with tools:invoke, tool:business.workflow.context.read and/or tool:business.workflow.draft.save scopes.
3. An active workforce capability grant for the exact tool key and corresponding action (business.context.read or business.draft.create), commercial data class, and workspace scope.
4. **Not currently satisfiable for commercial data.** Managed Agents execution creation and worker dispatch reject commercial data because a client-scoped authorization record and client-bound Task/Execution relationship have not yet been implemented. The provider remains beta and is not ZDR/HIPAA-BAA eligible; confidential and regulated workloads remain blocked.
5. A task prompt that names the workflow and source record IDs. The tool validates those IDs against the exact organization/workspace and verifies client consistency again at invocation time.

No skill or prompt grants permission. Tool discovery does not authorize invocation. The Tool Gateway and PostgreSQL policies remain authoritative.

## Workflow contracts

### Front desk intelligence

- Required source: one workspace-scoped lead.
- Context: company, stage, source, score, qualification notes, source-backed research and approved same-client knowledge.
- Minimized fields: contact email and phone are never returned by this tool.
- Draft output: enquiry summary, proposed response, missing information, recommended next step and cited source IDs.
- A draft is not sent and does not create or update a CRM lead.

### Meeting to proposal preparation

- Required source: an opportunity or project.
- Optional sources: an existing proposal and approved meeting/knowledge records.
- Context: discovery/opportunity/project facts, active service-catalog offerings, deliverables, required inputs, assumptions and exclusions.
- Draft output: problem statement, proposed scope, deliverables, assumptions, exclusions, dependencies, acceptance measures and open questions.
- The tool deliberately omits indicative catalogue prices. Claude cannot set binding pricing or approve/send a proposal. The founder converts an accepted draft through the existing Proposal API and approval lifecycle.

### Receivables follow-up

- Required source: one issued or partially paid invoice record.
- Context: invoice number, due date, currency, amount, paid/outstanding ledger values, client company name and recorded receipt dates/amounts.
- Draft output: a polite follow-up message, exact ledger facts cited, and questions for remittance evidence where needed.
- No contact address is returned. The tool cannot send reminders, match bank transactions, record payments, issue invoices or change invoice state.

## Idempotency and audit

The save operation runs inside the existing Tool Gateway transaction. The provider event ID is namespaced with the OS execution ID and becomes the stable ToolInvocation idempotency key. Retries replay the persisted result rather than creating a second draft. Draft schemas require workflow-specific fields and exact source citations; receivables ledger facts must match the current invoice row. Client-linked knowledge cannot be attached to a clientless or different-client source. The draft stores source references and sanitized content; the audit event stores only kind, source count, machine identity and agent identity, not the draft body.

## Founder daily brief

GET /v1/orgs/{org_id}/founder-brief?workspace_id=... is a read-only source-backed snapshot. It reports lead, opportunity, proposal, receivable, project and approval signals and returns bounded action items linked to exact OS record IDs. It never sends communications or performs the suggested actions. Receivables totals remain separated by ISO currency.

## Deferred / external gates

- Anthropic account credentials, Managed Agent/Environment provisioning and real provider smoke tests.
- Machine identity creation and founder-granted workforce capabilities for each workspace.
- Live external email, payment, calendar, meeting transcript, telephony or bank integrations.
- Automatic meeting transcript ingestion, binary file indexing/vector RAG, payment matching, receivables reminder dispatch and auto-send.
- Retention/deletion reconciliation for provider-side copies and backups.

No local model or local inference is used. Do not enable external side effects to make this tranche appear complete.


## Context minimization and retention safeguards

- Front-desk, meeting-to-proposal and receivables workflows accept only their own source-record types plus approved knowledge references; unrelated record types are rejected at schema validation.
- Meeting-to-proposal context deliberately excludes opportunity values, project budgets/contract values, proposal amounts/currency and catalogue pricing models. Binding pricing remains a founder-controlled proposal workflow.
- Receivables follow-up is the only one of these three workflows that receives invoice ledger facts, and its draft remains a review-only artifact.
- Approved knowledge with an explicit `legal_hold` retention policy remains eligible after its ordinary `retention_until` date. Effective windows and classification checks still apply.
- Commercial data remains ineligible for Managed Agents unless a documented, client-specific authorization path exists. This implementation does not weaken that gate or grant workspace-wide commercial access.


## Draft contract hardening

- Proposal drafts reject binding financial keys recursively, including nested commercial-terms objects; required problem/scope text, deliverables and acceptance measures must be present and non-empty.
- Receivables drafts must provide an exact ledger-facts object with no additional unverified fields; each value is compared against the current issued invoice.


## Runtime dispatch enforcement

Commercial, confidential and regulated execution rows are rejected again at the worker's live authorization boundary, even if a legacy or manually altered row exists. The legacy `client_authorized` boolean is not treated as evidence of authorization. Tool callbacks repeat the data-class rejection so an execution cannot cross into OS tools after an unsafe persisted-state change. Client-specific authorization remains unimplemented and must be represented by a scoped, auditable authorization record before this gate is relaxed.


## Current implementation gate

The custom tool schemas, handlers, Tool Gateway registration and source/draft validation are implemented. They are not a live commercial-data workflow yet. The existing `Execution.client_authorized` boolean is not an authorization record and is not trusted. Safe enablement requires, at minimum, a client-bound task/execution scope, a founder-authorized client/runtime/purpose/data-class grant with expiry and revocation, and revalidation of that grant at session creation and every tool invocation. Until then, keep these tools disabled for commercial Managed Agents executions; do not widen the machine identity allowlist.
