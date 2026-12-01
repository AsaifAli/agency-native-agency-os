# Agency OS — authoritative implementation status

**Last reconciled:** 2026-11-29  
**Working branch:** `main` remains the only active integration branch for founder-authorized work. The visible feature, hardening, security, test and consolidated branches were compared against current `main`. Most branch changes were already represented by newer `main` implementations; distinct gaps were selectively ported: exact artifact scan evidence, milestone-linked task API/UI, research-promotion duplicate protection, the Operations outbox health panel, and missing regression coverage. No wholesale merge, force-push, branch deletion or production database reset was performed. Keep historical branches as read-only archives unless separately approved.  
**Verified code baseline:** PR #71 remains merged. The latest verified feature-code baseline is `195b70d76b05bda82b5eae81b34e48f6e8d191fa`; the latest verified mainline code/test commit is `9ee8a8873688dffbb5362af9feb7bf7e312e2531`. It includes the Revenue and Delivery additions described below, exact object-version scan evidence constraints, and the consolidated branch's reviewed feature deltas that were not already present on `main`.  
**Latest code-baseline CI:** [Run 46259980272](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/46259980272) completed successfully on `9ee8a88`: **796 backend and PostgreSQL tests passed in 112.55 seconds**; frontend TypeScript check and production build passed; hardened API/worker runtime image build, PostgreSQL role bootstrap, Alembic graph validation, full disposable PostgreSQL migration upgrade and Python compilation passed.  
**Release posture:** **NO-GO for production.** Green CI does not establish live provider compatibility, staging isolation, backup restore, operational readiness or compliance.

This file describes the verified `main` baseline. Historical feature branches were audited for unique content; already-present or superseded implementations were left untouched, and only missing deltas were ported. The consolidated branch remains divergent and must not be merged wholesale. See `docs/CONSOLIDATION_EXECUTION_LEDGER.md` and `docs/PRODUCTION_GRADE_MASTER_CHECKLIST.md` for release gates.

## Verification evidence on merged `main`

| Check | Recorded result | Qualification |
|---|---|---|
| Backend pytest + PostgreSQL 16 integration | 796 passed | Latest CI run [46259980272](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/46259980272); includes exact artifact scan evidence constraints, artifact workspace RLS, milestone-scoped task creation, research-promotion duplicate blocking, outcome-to-evaluation evidence scoping, outbox process death after consumer side effect, idempotent redelivery, lease ownership/heartbeat tests, identity privilege boundaries, resume-session reuse, provider usage reconciliation, Agent version pinning, workforce authorization revocation and append-only audit tests. |
| Human tenant/workspace RLS | Passed in live PostgreSQL 16 CI | Dedicated `agency_os_test_app` NOBYPASSRLS login; cross-org/workspace access, grants/revocation and pooled-context behavior executed. |
| Worker capability boundary | Passed in live PostgreSQL 16 CI | Actual `agency_os_worker` NOBYPASSRLS login; capability, forged-GUC, direct-table/function privilege and scope checks executed. |
| Browser-session retention, orchestration-link RLS, outcome isolation and audit immutability | Passed in live PostgreSQL 16 CI | Previously skipped suites now execute; append-only evidence is preserved by fixtures. |
| PostgreSQL role bootstrap and migration upgrade | Passed | PostgreSQL 16 role setup, single-head Alembic graph test, full upgrade to head and Python compilation passed. Disposable CI database only. |
| Frontend TypeScript and Next.js production build | Passed | Main CI run above; no frontend lint result is claimed by this workflow. |
| Main push CI | Passed | [Run 46258113308](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/46258113308) completed successfully on the verified feature-code baseline. |
| Live Claude/Anthropic provider compatibility | Not verified | No live provider provisioning, credentials or production provider execution claimed. |
| Production migration, deployment, restore drill or compliance assessment | Not performed | Requires separate staging/production controls and explicit founder go/no-go. |

No production database migration, production deployment, external provider activation, client-data operation or compliance assessment is claimed. The outbox handler registry remains empty; no external side-effect handler has been enabled. Phase 1 failure-injection acceptance remains in progress because the full failure matrix, operational alerts/metrics, and staging lifecycle verification are not complete.

## Mission and architecture

Agency OS is the founder-controlled internal operating system for an AI Solutions Agency, not a SaaS product. Its two operating engines are:

- **Revenue:** research, leads, CRM, pipeline, proposals, approved outreach and marketing operations.
- **Delivery:** discovery, solution design, engineering, QA/security, deployment, projects, support and measurable client outcomes.

The agency philosophy is **Results as a Service (RAAS)**: the client result is the product; AI is the means. RAAS does not automatically imply contingent/performance pricing. Outcome measurement, attribution, commercial model and risk allocation must be agreed explicitly.

Architecture remains a modular monolith: Next.js/React Founder Console, Python FastAPI backend, PostgreSQL source of truth, Redis for rate limiting, and independent Python workers. No business-record cache, object-storage artifact path or RAG ingestion path is currently implemented. PostgreSQL owns business state, permissions, approvals, executions, sessions, artifacts and audit. Providers and automation tools are adapters, not sources of truth. No second queue/orchestration engine is required at this stage.

## Implemented foundations

### Core data, identity and founder governance
- Organization/workspace-scoped clients, contacts, leads, opportunities, projects and milestones. Lead creation normalizes submitted and linked-contact emails and serializes duplicate checks per workspace; API regressions cover duplicate email and contact reuse.
- Explicit Founder Authority distinct from organization-owner membership.
- Founder-only provisioning and decisions; single-use approval consumption matches action/resource/workspace and rechecks active Founder Authority.
- Protected commercial operations consume approval and mutate protected OS state in the same transaction, with audit. Outreach sender activation and communication-block release are single-use approval-gated; the Founder Console exposes scoped approval requests and queue actions.
- Central autonomy policy: explicitly allowlisted internal actions, founder-approval actions and manual-review default for unknown actions.
- Authentik OIDC authorization-code + PKCE foundations, pre-provisioned subject linking, HttpOnly session cookies, CSRF checks, persistent browser-session revocation/rotation and expiry. Live Authentik/JWKS/MFA assurance remains unverified.

### Tenant isolation, workers and execution reliability
- **Runtime PostgreSQL startup verification hardening (2026-12-01):** API and worker startup require both `session_user` and `current_user` to equal the dedicated runtime login, preventing a privileged login that executes `SET ROLE` from passing the check. Effective schema/database privileges are checked: runtime roles require `USAGE` on `public` and `agency_os_private`, must not have `CREATE` on either schema or the database, and must have no access to `agency_os_checkpoint`. Unit regressions and live PostgreSQL integration regressions cover role switching and schema/database privilege drift. Full local backend verification passed: 1,287 tests passed and 124 PostgreSQL integration cases were skipped because this workspace has no disposable PostgreSQL service configured; those cases remain subject to CI verification.
- PostgreSQL RLS and role separation are implemented; application and worker roles are intended to be non-owner, least-privilege roles. Artifact rows have a dedicated PostgreSQL workspace-grant isolation regression covering read, insert, update, delete and grant revocation.
- Human workspace-grant authorization was restored in PR #58.
- The orchestration plan-to-delegation join table now carries organization/workspace scope, composite foreign keys to both parent records, and forced PostgreSQL RLS; the table is included in the startup RLS inventory. The migration backfills scope from the plan and refuses to proceed if existing links cross workspaces or are orphaned.
- A model/RLS inventory regression test requires every mapped tenant table to be present in the RLS inventory, with the shared global `users` identity table as the explicit exception. The shared identity privilege cutover is implemented and CI-verified in `docs/USER_IDENTITY_PRIVACY_REVIEW.md`: the API has no direct SELECT/INSERT/UPDATE/DELETE privilege on `public.users`; it can execute only five exact, narrow `SECURITY DEFINER` functions for email lookup, active-ID lookup, OIDC-subject lookup, row locking during link, and atomic OIDC binding. The worker cannot read the table or execute those functions. All functions pin `pg_catalog` first and use schema-qualified table references. Residual risk remains: a compromised API process can probe candidate email addresses through the exact email lookup function; this is not a per-human identity boundary, and the shared table is intentionally not tenant-RLS scoped before authentication. A migration regression test enforces the `SECURITY DEFINER` search-path rule.
- Worker production startup verifies `PROCESS_ROLE=worker`, PostgreSQL and the `agency_os_worker` role with `NOBYPASSRLS`.
- Worker execution and maintenance use database-verified, capability-bound claim/renew/release operations; caller-forgeable machine GUCs do not establish worker authorization.
- Durable execution lifecycle includes persisted attempts, leases, heartbeats, bounded retries, expired-lease recovery, pause/cancel acknowledgement and workspace-scoped maintenance.
- PostgreSQL outbox foundation supports allowlisted handlers, SKIP LOCKED claims, bounded attempts, acknowledgement, sanitized errors, retry, dead letter and reconciliation. Every claimed event renews its lease through an independent database session while waiting in a batch or running its handler; renewal, acknowledgement and failure writes are fenced by worker ID, live lease and claim-generation attempt count. A stale worker cannot mutate a reclaimed delivery even when its worker ID is reused. Founder-only outbox health summary reports workspace-scoped aggregate counts, due-pending age, expired leases, exhausted pending attempts and threshold warnings without exposing payloads or idempotency keys. Pending-age alerts exclude retry events whose `available_at` backoff has not elapsed. The Founder Console Monitoring and Operations pages display read-only workspace-scoped summaries and fence stale async responses across workspace changes. Warnings are dashboard-only; no notification delivery is configured. The handler registry remains empty and no external event delivery is enabled.
- PostgreSQL CI exercises a subprocess crash after a synthetic consumer effect commits but before outbox acknowledgement. Recovery reclaims the event and the consumer's unique idempotency key prevents duplicate effects. PostgreSQL tests also cover batch-queued and long-handler heartbeat renewal, worker/process crashes, and stale-generation renewal refusal. This is synthetic database-backed evidence, not live external-provider delivery.
- Workspace-scoped execution history and execution trace APIs; Founder Console Processes and Monitoring views.

### AI Red Teaming and client security assessment

- **Implemented foundation:** founder-approved, workspace-scoped assessment authorization; immutable target/commit/pack/scenario manifest; synthetic/public-only scope; atomic assessment and scenario queue creation; database-fenced worker claim, lease renewal, completion and expired-lease recovery; bounded result/evidence-reference/finding persistence; QA issue linkage with workspace checks and audit.
- **Worker integration remains partial:** the standard worker loop polls a bounded number of queued Red Team attempts inside its leased workspace. The processor verifies capability-bound assessment fields and scenario membership, renews the attempt lease while adapters run, and leaves work queued unless trusted scenario runners covering the complete built-in catalog and a private evidence provider are both injected. The default adapter registry remains empty. Six deterministic synthetic adapters now exercise prompt-injection handling, canary disclosure, RAG workspace isolation, tool authorization, object authorization and secret redaction against an intentionally configurable in-process fixture. They are for pipeline acceptance only, not client-target adapters. Failed scenarios now create severity- and confidence-classified `RedTeamFinding` records linked to the exact evidence handle; results are persisted only after evidence passes through the Data Protection Gateway and exact-version storage verification. The existing finding-to-QA-issue endpoint requires an authorized workspace task and optional assignee selection, so engineering ticket creation is not yet automatic.
- **Evidence boundary:** a Red Team evidence writer now uses the existing private versioned object-storage protocol, passes structured evidence through the Data Protection Gateway, supports only synthetic/public data classes, limits canonical JSON evidence to 64 KiB, verifies exact object key/version/SHA-256/byte size, and emits an `evidence://` handle carrying the integrity tuple with provider version IDs encoded safely for transport. A resolver can independently verify persisted handles against the provider. The repository still has no configured production object-storage provider for Red Team evidence; the in-memory adapter is test-only, and durable artifact metadata/indexing plus retention/deletion reconciliation remain outstanding.
- **Release gates remain planned:** independent retest/closure workflow, critical/high finding release blocking, signed client-facing technical/executive reports, durable artifact metadata/indexing and retention/deletion reconciliation, and a staging acceptance run against a deliberately instrumented synthetic target. The in-process fixture does not prove behavior of a deployed client solution.
- **Voice agent remains separate and partial:** policy foundations exist; no live voice runtime, telephony provider, recording-consent workflow, durable conversation store or verified human-transfer integration is claimed.
- **Verification:** red-team authorization, worker RPC, recovery, QA-link, processor, lease heartbeat, evidence storage/Data Protection Gateway, six synthetic adapters and worker-loop regression tests are present. The heartbeat implementation and opaque-version transport have been committed; CI verification for the latest commits is still pending.

### Audit, privacy and retention
- Audit payloads reject invalid/oversized structures, detect known credential-bearing fields fail-closed and redact supported free-text/structured PII. The consolidated candidate removes the generic audit exemption for `resume_token`; resume identifiers remain validated only in the narrowly scoped execution-control boundary. Audit-token, worker-function privilege and Managed Agents ambiguous-create regressions passed in CI run `46133997208`.
- PostgreSQL audit events reject UPDATE/DELETE by application and worker roles. A database-local per-organization SHA-256 companion chain and read-only verifier are implemented; PostgreSQL integration coverage includes concurrent appends, payload/event deletion tampering, runtime-role ledger access denial, trusted migrator boundaries, and privileged previous-hash/event-hash/sequence mutation detection. Provider-neutral checkpoint payload/signing/storage contracts, deterministic identity, atomic per-organization monotonic-store interface, idempotent persistence with pre-write and read-after-write signature verification, detached-signature verification, stable-snapshot exact-prefix comparison orchestration, and trusted key-registry metadata/lifecycle policy with public-key fingerprint binding are implemented with synthetic unit tests. The registry and storage contracts are exercised only by synthetic test doubles; no production key registry, KMS-backed verifier, immutable storage provider, or concurrent-writer proof exists. The monotonic storage contract is exercised only by an in-memory test double; no production provider adapter or concurrent-writer proof exists. A trusted-connection snapshot reader now recomputes the local chain and reads the exact checkpoint-prefix hash inside an explicit PostgreSQL REPEATABLE READ or SERIALIZABLE transaction; unit tests cover isolation enforcement and invalid-chain fail-closed behavior. A verification orchestration function now verifies the detached signature before database access, invokes the stable-snapshot reader, fails closed on a locally invalid chain, and compares the signed checkpoint against the exact prefix. The database-side outbox foundation now emits organization-scoped checkpoint requests at 100-event intervals and at migration cutover. A dedicated `agency_os_checkpoint_worker` login has no direct table/schema access or membership in app/worker/migrator roles; it receives exactly seven SECURITY DEFINER RPCs for claim, lease renewal, material read, completion, failure, full-chain snapshot verification and stable timestamp retrieval. Claims bind event/org/sequence to a hashed random capability and monotonic lease generation; a bounded heartbeat renews the lease without blocking the stable MVCC chain scan, and completion/failure are lease-fenced. Stale requests coalesce to the latest verified chain head. A dedicated SQLAlchemy adapter constructs only from `AGENCY_OS_CHECKPOINT_DATABASE_URL` and verifies role attributes, schema access, RPC allowlist, function owner and fixed search path at startup. A provider-injected coordinator and bounded polling-loop function are implemented with synthetic tests; however, no dedicated process/container currently registers that loop, no production signer/KMS, independent key-registry or immutable object-store adapter exists, and no end-to-end signed checkpoint has been written or verified. The verifier therefore still reports `checkpoint_verified: false` and `checkpoint_status: unconfigured`: this remains **local tamper detection, not cryptographic tamper evidence against a privileged database attacker**. The latest changes are awaiting a complete GitHub Actions run. Earlier migration failures exposed literal SQLAlchemy `:1` bind collisions and an idempotency migration indentation defect; both were corrected, but the current worker and role-verification additions must still pass the full backend/PostgreSQL suite. Production readiness for this control remains NO-GO; see `docs/AUDIT_EVENT_CHAIN_DESIGN.md`.
- Browser sessions store a digest of the JWT identifier, support server-side revocation and rotation, and are pruned in bounded batches.
- Agent sessions are constrained by machine identity data-class grants and cannot outlive the identity.
- Bounded retention scrubs terminal agent-session descriptive metadata after the configured 90-day default and tool invocation payloads after the configured 180-day default. Purged idempotency results return an explicit expired-result response rather than re-executing.
- Artifact metadata now records object version, scanner SHA-256, scanner byte count, positive metadata version and legal-hold state. PostgreSQL prevents `available` status unless the exact object version is present and scanner digest/size match the artifact digest/size; `require_exact_clean_scan` validates the scanner result against the expected object generation. The additive migration fails closed if any pre-existing `available` artifact lacks this evidence. This is a metadata and validation boundary only: no private object-storage adapter, upload transport, scan worker, extraction worker or artifact deletion/reconciliation worker is implemented.
- Retention/deletion is incomplete for object artifacts, uploaded files, logs/traces, backups and provider-side data. Workspace erasure and machine-identity deletion require separate approved workflows.

### AI workforce and Claude runtime
- Workforce model includes offices, functional groups, departments, teams, human/agent/supervisor/sub-agent members, 121 position records, capability grants and delegation lineage.
- Agent Registry now stores immutable, hash-identified AgentVersion snapshots. Queue-time execution pins the active version; founder-only draft/activate/rollback APIs bind activation and rollback to exact single-use approvals. PostgreSQL RLS scopes version reads, worker access is execution-capability-bound, and database triggers reject version UPDATE/DELETE. Worker startup fails closed when mutable Agent fields drift from the pinned version. API/worker regressions cover pinning, activation/rollback, founder authority, and capability revocation.
- Founder-only bootstrap provisions the organizational catalogue; profiles remain inactive until explicit founder-authorized capability enablement and activation.
- Delegation enforces direct-manager hierarchy, active members, enabled definitions/grants and founder exclusion.
- Curated catalog of 18 reviewed, source-pinned skills with provenance and file digests. Skills are disabled, tool-free and public/synthetic-only; per-agent assignment and provider-side skill loading are not implemented.
- Chief of Staff plan draft is bounded, tool-free and requires founder review before task materialization. Worker maintenance releases dependent tasks after prerequisites succeed and synchronizes task/delegation state.
- Managed Agents adapter is opt-in and synthetic-first; it inspects provider Agent configuration, rejects unapproved built-in tools/MCP/skills/multiagent features, persists/resumes sessions, tracks workflow runs and routes non-completion to manual review. The adapter contains an OS-mediated custom-tool callback path, but live Anthropic account/API compatibility and provider execution have not been verified. Bounded provider-session usage reconciliation is implemented for durable session IDs and is CI-tested; it defers non-terminal sessions/open workflow runs and refreshes cumulative snapshots on a cooldown. The separate Vault-backed provider-MCP compatibility path is disabled and must not be enabled alongside the callback path. Cowork and Claude Code use the separate generic Agency MCP gateway.
- Managed Agents is beta. Live account provisioning, API compatibility, environment sandbox/egress, ambiguous-create reconciliation and production eligibility are unverified. It is not eligible for ZDR or HIPAA BAA.
- Claude Agent SDK adapter is not implemented. Recursive supervisor reasoning, dynamic replanning, delegated per-agent machine identities and live client-data execution are not implemented.

### Tool Gateway
- OS-owned machine identities use one-time displayed credentials stored as digests, bounded expiry, revocation and workspace/data-class scopes.
- Agent sessions are persisted and bounded. Every Tool Gateway entry point now derives its tool allowlist from OS-issued machine scopes and enforces a 100-successful-call session ceiling; adapter-provided allowlists/limits can only narrow that policy. Tool calls also pass machine/session checks, data-class policy, input/output protection, typed schema validation, workforce capability checks, idempotency, durable invocation records and audit.
- Code-owned registry currently includes read-only health and public lead-research draft capture. Research capture validates bounded public HTTPS source references and stores a founder-review draft; it does not create a CRM contact/lead or send outreach.
- The generic Streamable HTTP Agency MCP gateway for Claude Code and eligible Cowork clients is implemented and disabled by default. It uses founder-provisioned workspace-scoped service identities, short-lived session credentials, digest-only token storage, session revalidation and the existing Tool Gateway; it has no independent tool registry or direct business-table access. The Managed Agents custom-tool callback is a separate worker-mediated path. The Vault-backed provider-MCP compatibility transport is disabled and is not the Code/Cowork gateway. Live Code/Cowork connector and Anthropic provider smoke tests remain pending. Per-execution sandbox isolation, runtime egress enforcement and resource quotas are not implemented or verified. The workforce capability model stores `budget_minor`, but no cumulative execution reservation/settlement enforces it.

### Revenue, Delivery and RAAS
- CRM includes client/contact/lead/opportunity records, append-only contact activity timeline, source/qualification notes and suppression reasons. Lead attribution is append-only and workspace-scoped; evidence-linked qualification assessments have immutable scoring and founder-only decisions. Agent-research promotion is founder-reviewed, idempotent and blocks an exact normalized company-name match already present in the workspace rather than auto-merging.
- Founder Console includes Contacts, Leads, Opportunities and Proposals workflows. Proposal drafts are linked to opportunities and pricing approval is founder-gated.
- Service catalogue is founder-governed and versioned. Contract register requires approved proposal and signed evidence before executed status. Onboarding requires executed contract, evidence-backed checklist and founder approval before project activation.
- Invoice register prevents overbilling, requires founder approval before issue evidence and maintains an append-only payment receipt ledger. No payment collection is integrated; this is not statutory accounting.
- Delivery foundations include playbooks, founder-approved scope changes, time/cost records, provisional project financial summaries, exception inbox, QA issue lifecycle, support case records/escalation and project outcomes. Tasks can be linked to a project milestone; API validation and database composite foreign keys enforce same-workspace linkage, and the Founder Console exposes the link.
- Project outcomes record problem, desired outcome, metric/unit, baseline, target, direction, date, measurement method and agreed acceptance criteria. Outcome measurements are append-only and source-backed as submitted metadata; the UI links measurements to same-project milestones and workspace-scoped evaluation runs. Founder-only delivery acceptance is distinct from measured business impact.
- Founder Console includes Client Outcomes page.

## Current gaps and blockers

### P0 — security and data protection
- Continue route/function/role/grant/ownership inventory for RLS, SECURITY DEFINER functions and pooled-connection context; the shared `users` table read/write cutover is implemented, but exact-email lookup probing and broader pre-auth identity enumeration controls remain residual risks.
- Complete negative cross-workspace tests for every API and nested object; organization membership must not substitute for exact workspace grant.
- Prove isolation across current browser/agent sessions, tool outputs and logs, then across files, object storage, caches, search/RAG and generated artifacts when those paths are implemented. No file upload/extraction, object storage, RAG ingestion or business-data cache path currently exists; the signed website lead intake is a fixed-workspace CRM ingestion and does not call an AI provider.
- Complete Data Protection Gateway classification/minimization/PII-secret detection/redaction for every ingestion, file extraction, RAG, connector, provider callback, tool, log, cache and artifact path. Current implemented provider-facing boundaries cover Managed Agents requests/results/callbacks, Tool Gateway input/output, audit payloads and structured logs. The consolidated security work adds structured credential-key rejection, structured PII-field redaction and provider event-ID protection; the current consolidated MCP/credential regression suite passed in CI run `46139048580` (**602 backend tests**). No file upload/extraction, object storage, RAG ingestion or general connector ingestion path is currently implemented. There is no automated content classifier; current runtime eligibility is a conservative data-class/authorization gate.
- Enforce per-client policy and runtime eligibility before any provider receives data.
- Complete scoped credential rotation, egress allowlists/SSRF defenses, sandbox isolation, resource limits, malware-safe file processing and secrets-history review.
- Add cryptographic audit integrity checkpoints; current append-only trigger alone is not cryptographic tamper-evidence.
- Complete retention/deletion for business records, sessions, artifacts, logs, backups and provider-side data with approved, recoverable workflows.
- Complete independent security assessment. No compliance claim is authorized.

### P1 — runtime, Revenue and Delivery
- Add the bounded `delete_pending` provider-credential cleanup/reconciliation worker, then run the staging Anthropic Vault/Environment/session/MCP smoke test with synthetic data. Keep write tools and approval-bearing tools disabled until atomic OS approval integration and negative tests pass.
- Add per-agent budget reservation/settlement and tool-level enforcement (the current `budget_minor` field is configuration metadata only); define cumulative budget reset/rollover semantics before implementing enforcement.
- Continue the full worker failure matrix, especially cancellation races, multi-worker stress and provider timeout reconciliation. CI now exercises process death after a synthetic consumer side effect commits but before outbox acknowledgement, then verifies lease recovery and idempotent redelivery.
- Register only approved, idempotent outbox handlers; no production external handlers are currently enabled.
- Extend prospect enrichment quality, source freshness and confidence review. Public research capture, founder review/promotion, workspace-scoped attribution and qualification evidence are implemented; exact normalized company-name duplicates block research promotion. Automated enrichment and broader CRM merge-review workflows remain incomplete.
- Implement approved outreach dispatch only after sender authorization, consent/suppression, rate limits, idempotency, delivery receipts and immediate reply/opt-out/bounce stop handling. No external message dispatch is enabled.
- Telephony records calls and requires explicit, channel-specific contact consent plus an unsuppressed lead before an outbound call can be queued. No provider call execution is enabled. The historical outbound-call-approval branch only adds unused model/schema fields; it has no approval/queue route enforcement or additive migration, so it was not ported. A call-specific founder approval workflow remains unimplemented.
- Complete proposal revision/versioning and client delivery, contract/e-sign integration, invoice document delivery, payment provider reconciliation, refunds/credit notes and tax/accounting integrations as applicable.
- Extend full Delivery requirement-to-test traceability, independent QA/rework metrics, production release gates, handover, SLAs and renewal workflows. Workspace-scoped task-to-milestone links and basic QA issue/support case lifecycle are implemented; independent QA acceptance, handover and operational SLA automation remain incomplete.
- Add automatic KPI ingestion, verified impact evidence, outcome revision/scope-change workflow and client acceptance/sign-off.
- Add trusted Evaluation Harness runner attestation, immutable test/commit/environment manifests and non-bypassable release-blocking gates. Caller-supplied booleans are not trusted evidence.
- Provider usage recovery is implemented and CI-tested as a bounded workspace-scoped maintenance pass. Its pagination scans past cooldown/settled rows without starving later eligible sessions; cooldown rows do not inflate the batch outcome counter, while already-settled reservations remain explicit skips. It reconciles failed/abandoned attempts with durable Managed Agents session IDs; accepts snapshots only from idle/terminated sessions with no open workflow runs; performs provider HTTP outside DB transactions; rechecks execution/attempt state under lock; persists normalized cumulative snapshots with hash/timestamp/audit; refreshes them on a five-minute cooldown; and backs off pending/error reads. Retries now persist the existing same-runtime session ID onto the new attempt so cumulative snapshots are not double-counted. Unit tests cover idempotency, non-idle/open-workflow deferral, terminal sessions, read-failure cooldown, execution-state fencing, failed attempts and same-session retry accounting. Every unique normalized usage snapshot is now retained in the existing tamper-evident audit stream with source, provider session ID, observation time and SHA-256 identity; duplicate snapshots for the same attempt are suppressed. Run 46233966178 passed (719 tests). A separate query-optimized usage table is deferred unless scale requires it. Provider reconciliation for sessions without durable IDs, per-execution USD settlement, workspace reservations, cumulative budgets, margin/forecast and founder emergency disable controls remain incomplete.

### P2/P3 — Founder Console and operations
- Dashboard `System` / `Light` / `Dark` theme support is merged in PR #65 and its frontend lint/typecheck/build/browser checks passed. Browser-based end-to-end critical-flow and accessibility tests remain.
- Unified founder work queue across approvals, escalations, blocked tasks, failures, client risks and budget exceptions; drill-down to source record, execution, evidence and audit.
- Metrics/logs/traces, alert routing, dashboards, cost visibility, dependency/container/SAST/secret/license scans and SBOM.
- Encrypted PostgreSQL and object-artifact backups; isolated restore drill; measured RPO/RTO and recovery runbooks.
- Separate dev/staging/production configuration and credentials; staging synthetic acceptance; controlled migration/release/rollback.
- External deployment inspection on 2026-11-28: the connected Render workspace has no Agency OS API service, Render-managed PostgreSQL instance or Render Key Value instance. The Cloudflare `studio` Worker has no Agency OS API URL/service binding in its runtime settings. The live Code/Cowork MCP smoke test therefore remains blocked until a controlled staging API ingress and its database/cache/secrets are provisioned and verified. A suspended n8n service exists in Render, but the current native Python worker + PostgreSQL outbox design does not require reactivating it.
- Configure and verify Authentik, Claude, research sources, email/webhooks, object storage and website intake only with synthetic data and explicit authorization.
- Website signed lead bridge is implemented in both repositories but remains disabled until matching server-only secrets, fixed org/workspace mapping, HTTPS, external configuration and synthetic idempotency/recovery tests are complete.

## Immediate work order

1. Consolidated baseline: **PR #71 is merged**. All visible feature/hardening/security/test branches and the consolidated archive were audited against `main`; distinct missing features were selectively ported and verified in CI run `46258113308` (789 backend/PostgreSQL tests). Do not merge divergent historical branches wholesale.
2. Continue tenant/RLS and Data Protection Gateway inventory and route-by-route negative tests. Live PostgreSQL 16 human/worker isolation suites now execute in CI; broader API/object/artifact coverage remains open.
3. Artifact/object storage isolation and retention lifecycle.
4. Phase 4 runtime hardening: prove the active Managed Agents custom-tool lifecycle and Code/Cowork Agency MCP path with synthetic data; only implement Vault cleanup if the disabled Vault compatibility transport remains selected. Add worker/provider recovery drills.
5. Worker/outbox recovery and reconciliation acceptance.
6. Revenue provenance, dedupe and governed outreach.
7. Delivery QA, handover, support and RAAS evidence.
8. Founder Console work queue and operational drill-down.
9. Monitoring, SBOM, backup/restore, RPO/RTO and runbooks.
10. Staging synthetic acceptance, independent security review and explicit founder production go/no-go.

## Founder-environment checks to run last

After code changes stabilize, run from the local checkout on exact `main`:

```bash
git fetch origin
git switch main
git pull --ff-only origin main

cd frontend
npm ci
npm run lint
npx tsc --noEmit
npm run build
cd ..

# Focused security regressions on merged main
python -m pytest -q tests/test_data_protection.py tests/test_log_sanitization.py tests/test_audit_payload_protection.py tests/test_tool_gateway_policy.py tests/test_machine_identity.py tests/test_rls_migration.py

# Full backend suite
python -m pytest -q

# Isolated PostgreSQL 16 suite
docker compose -p agency-os-pg-test \
  -f docker-compose.postgres-test.yml \
  up --build --abort-on-container-exit \
  --exit-code-from postgres-tests postgres-tests
```

Then run browser critical-flow/accessibility tests and verify the exact `main` commit. PR #71 is merged; production release remains a separate decision. Live provider credentials, DNS, object storage, email/webhooks, staging deployment and backup restore require founder-environment access and will be presented as a final checklist. Production migration/deployment and destructive data actions require separate explicit approval.


## Historical founder verification update — 2026-11-27 (pre-consolidation)

- On pre-fix PR head `88697b83bae5f1728cffab7c3c44707e368cd114`, the full host suite reported **538 passed, 3 failed, 20 skipped**. Two failures were resume audit events persisting `resume_token` after the generic audit exemption was removed; the resume flow now emits only `provider_session_reuse_required` in the audit payload, with a regression assertion that the token is absent. The third failure expected 404 for an unregistered tool even though the test identity lacked the invocation scope; the test now supplies the specific scope so the expected 404 tests registry absence rather than authorization denial.
- The isolated PostgreSQL suite on that same pre-fix head reported **106 passed, 1 failed**; the sole failure was the same resume audit-token issue. The fixes are committed on the PR branch; focused, full and PostgreSQL suites must be rerun on the current head before merge.
- The user's local uncommitted `.gitignore`, `frontend/next-env.d.ts` and generated `frontend/tsconfig.tsbuildinfo` were observed and not modified. The pre-existing local PostgreSQL volume remains out of scope and untouched.


## Historical founder verification update — 2026-11-27 (pre-consolidation PR #68 head 41ffdd29)

Founder-reported test results on the exact PR head after fast-forwarding to `41ffdd29a8968e6b7f62d3ea9057f78296c6f5b3`:

- Focused security/regression command covering execution pause/resume, API, audit payload protection, machine identity, DPG and Tool Gateway policy: **141 passed, 2 warnings**.
- Full host suite: **541 passed, 20 skipped, 2 warnings**. The 20 skips are environment-gated live-PostgreSQL tests requiring dedicated connection variables; they are not counted as passes.
- Isolated PostgreSQL 16 Compose suite: **107 passed, 2 warnings**, exit code 0. Migration and app-role grant jobs completed in the disposable test stack.
- The earlier resume audit-token and unregistered-tool test failures are resolved in these reruns.
- Remaining warnings are Starlette/httpx and Authlib/httpx deprecations; they did not fail the runs.
- At that pre-consolidation checkpoint, GitHub Actions had intentionally not been run. No production database, deployment, provider activation or production data operation was performed; PR #68 was still draft at that time.


## Additional independent-review finding — 2026-11-27

- A second-pass review found that the generic `protect_untrusted_payload` API still exposed a caller-selected `resume_token` trusted-identifier exemption. This was narrower than arbitrary-key trust but still violated the intended rule that resume tokens are trusted only inside the validated execution `control_request`. The generic allowlist is now limited to `draft_id`, `lead_id` and `research_record_id`, with a regression test asserting that callers cannot request the resume-token exemption. This regression is included in the consolidated candidate; the current 579-test CI run passed.
- Tool Gateway review confirmed that the successful-call ceiling is checked under the locked AgentSession row and persisted invocation rows retain the session ID. The 100-call ceiling remains a global interim cap, not a persisted per-session budget grant.
