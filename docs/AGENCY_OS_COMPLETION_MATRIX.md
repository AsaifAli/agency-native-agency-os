# Agency OS implementation completion matrix

**Scope:** `AsaifAli/agency-native-agency-os` only. No website, shared frontend, FlowPilot, EvidenceFlow, QuoteSense or separate Evaluation Harness repository is in scope.

## Implemented in this repository

| Capability | Current implementation | Boundary |
|---|---|---|
| Founder authority and approvals | Explicit founder authority, scoped approval records, single-use protected-action consumption and audit | Organization ownership does not imply founder-wide authority |
| Tenant/workspace isolation | PostgreSQL RLS inventory, composite scope constraints, scoped APIs, service identities and worker capability boundaries | Consolidated negative isolation tests and staging verification remain |
| Durable execution | Persisted executions/attempts, leases, heartbeats, retries, cancellation, recovery and reconciliation | Full failure-injection acceptance remains a validation task |
| Claude Managed Agents | Feature-gated adapter, version-pinned agents, custom-tool callbacks, signed webhooks and provider-session reconciliation | Live Anthropic activation/compatibility unverified; beta is not ZDR/HIPAA-BAA eligible |
| Red Team evidence/release | Ed25519 runner attestation, exact assessment/workspace/commit binding, indexed evidence references, finding remediation and assessment-specific founder clearance | Not a universal Evaluation Harness or deployment release gate |
| General Evaluation Harness | Deterministic packs, persisted workspace-scoped runs and reports | General API runs are `self_reported`; universal signed runner manifests and release blocking remain incomplete |
| Artifact gateway | Bounded upload validation, private storage adapter, exact-version scan evidence, download integrity, approval-gated deletion and derived-text erasure | Live bucket/IAM/scanner activation and complete retention/backup erasure unverified; PDF/OCR ingestion not enabled |
| Learning and memory | Workspace-scoped candidates, source verification, DPG sanitization, idempotency, founder-only promotion and bounded approved public workspace-wide retrieval in Claude Managed Agents worker | Automatic extraction, broad runtime injection, cross-workspace promotion, skill proposals and effectiveness measurement incomplete |
| Private business workflows | Versioned workspace/client knowledge, front-desk/meeting-proposal/receivables draft records, read-only ageing and founder brief are implemented. Claude Managed Agents custom tools now read minimized source context and save draft-only outputs through the Tool Gateway; grants and commercial runtime eligibility remain explicit. No send, payment match, invoice issue or auto-approval is enabled. |
| Revenue research and qualification | Workspace-scoped public research drafts, source-linked timestamped buying-signal evidence, conservative deterministic score (signal weight × confidence × freshness, explicit risk penalties), founder review/promotion and exact company duplicate guard | No automated public-company crawler, contact enrichment or email deliverability verification; sources are agent-supplied and not fetched by the capture tool |
| Outreach governance | Approved sender records, consent/source evidence, suppression, rate limits, approval-bound queueing, deterministic plain-text/recipient/template/link/word-count gate, manual and signed feature-gated provider reply/opt-out/bounce events, multi-workspace key-ring routing with fixed tenant/provider binding, company-wide queued follow-up cancellation on reply | No live outbound dispatch adapter; provider webhook secret/workspace mapping and external activation remain deferred |
| Telephony | Workspace-scoped call/transcript records, channel consent, outbound call approval and fail-closed provider-neutral protocol | No vendor adapter, live dial/answer/recording, signed provider webhook or human transfer enabled |
| Finance | Founder-governed proposal/contract/onboarding/invoice records, issue evidence, append-only payment receipt ledger, project costs and provider-spend reservation/settlement | No payment processor, statutory accounting, invoice delivery, refunds or external bank reconciliation |
| Retention | Bounded browser-session expiry, terminal agent-session metadata scrubbing, tool invocation payload scrubbing and artifact deletion/derived-content cleanup | Full coverage for business records, logs, backups, caches, provider-side copies and every derivative incomplete |
| Skills | 31 reviewed skill assets; static catalog disabled/tool-free/public-synthetic only | Catalog registration is not permission grant or runtime activation |
| Outbox | Durable state, idempotency, leases, retries/dead letters, internal operational-alert sink and optional signed n8n website-lead handler | n8n opt-in; no generic external dispatch enabled by default |

## External activation still required

- PostgreSQL/Redis, Authentik/OIDC, TLS ingress, production secrets, role grants and environment configuration.
- Anthropic credentials, Managed Agent/Environment IDs, budgets, webhook configuration and synthetic provider smoke tests.
- Private artifact bucket versioning/public-access blocks, purpose-scoped IAM/STS, external ID and private ClamAV service.
- Email provider selection, credentials, sender-domain verification, signed webhook scheme and idempotency/reconciliation support.
- Telephony provider selection, number provisioning, signed callbacks, caller-ID controls and recording/transfer configuration.
- Payment provider selection, merchant credentials, signed event verification and reconciliation.
- n8n endpoint/signing secret and approved workflow release, only if selected.
- Trusted general evaluation runner identity, immutable test/commit/environment manifests and deployment release transaction.
- Backup destination/keys, restore drills, retention schedule and provider-side deletion evidence.

Do not invent credentials or enable live side effects to make this list appear complete.

## Explicitly not adopted

- No Ruflo runtime or second orchestration engine; Agency OS Agent Registry and workers remain authoritative.
- No Claude-Mem plugin; OS-owned scoped knowledge remains canonical.
- No unreviewed external skills, tool grants, scripts, scanners or arbitrary MCP servers.
- No CodeRabbit App authorization claim; repository config/local review command are not hosted integration.
- No production external side-effect handler, outbound email dispatch or live telephony provider.

## Consolidated acceptance gate

After code changes are committed, run one consolidated pass covering migration graph/PostgreSQL/RLS; API/file/worker/session/cache isolation; execution lease/retry/cancel/recovery; outreach suppression/stop-event races; provider adapter negative paths; artifact scan/download/delete/retention; generic evaluation release-gate negative cases; and independent security review. CI green is not a substitute for external activation, staging drills, restore evidence or founder production approval.
