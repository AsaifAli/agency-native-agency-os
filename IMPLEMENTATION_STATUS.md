# Agency OS — authoritative implementation status

> Updated 2026-12-06 against `main` at `7541f6152aa28819bfa7f8487fc8fbd7b33535a0`.
> This top-level status is authoritative. Older dated checkpoint sections below are historical snapshots; later implementation entries supersede earlier "remaining" statements.

## Current implementation disposition

| Area | Current code disposition | Remaining boundary |
|---|---|---|
| Workforce/specialists | **Implemented:** exact stable specialist-key to durable workspace-position binding; founder-only assignment/unassignment; no implicit activation or permission grant. | Tests are committed but consolidated validation remains pending. |
| Learning/skill evolution | **Implemented:** workspace-scoped, idempotent outcomes tied to successful same-workspace executions; minimum five observations and 0.70 average gate; version-pinned proposals; founder-only approval creates and activates a new immutable AgentVersion. | Scores are reviewer-entered observations, not an automatic independent evaluator. Effectiveness quality depends on evidence/reviewer integrity. |
| Retention/deletion | **Implemented in bounded scope:** worker maintenance scrubs terminal session metadata, old tool invocation payloads and expired derived artifact text; browser-session retention, exact-version artifact deletion and provider Vault credential cleanup have separate lifecycle paths. | Not global erasure: source/business records, provider-side copies outside supported APIs, logs/traces/backups and backup expiry require explicit per-system retention policies and deletion receipts. Legal holds must remain effective. |
| Runtime isolation | **Implemented:** hardened API/worker service containers with non-root users, read-only root filesystems, dropped capabilities, no-new-privileges, noexec tmpfs, CPU/PID/memory/swap and file-descriptor ceilings. | Not a per-execution hostile-code sandbox. Do not run arbitrary customer code in the shared API/worker process. A dedicated isolated runner with enforced filesystem, network-egress and resource policy is a separate architecture tranche. |
| Execution/financial governance | **Implemented:** worker-owned provider spend reservations, workspace monthly caps, idempotent settlement/reconciliation and founder-configured cumulative Council budget (USD cents) checked under a Council-row lock across reserved/settled/uncertain reservations. | Provider child-thread lifecycle and usage attribution remain limited to provider evidence; budget concurrency and PostgreSQL behavior need local integration validation. |
| Claude Managed Agents | **Implemented as an adapter boundary:** runtime readiness diagnostics, constrained environment validation, execution adapter, event/webhook intake and MCP credential lifecycle; no secret values are returned by readiness. | Live provisioning, webhook registration, provider account verification and smoke tests require Anthropic credentials/account access and are intentionally not claimed. |

## Verification boundary

- The relevant implementation and regression-test code is committed to `main`.
- The latest implementation commits are `3fc0524`, `1c9b81f` and `644b188`.
- **Not verified in this implementation pass:** full pytest, PostgreSQL RLS/FK behavior, Alembic upgrade against a disposable database, Docker Compose startup/resource enforcement, frontend checks, or live provider operations.
- No production deployment, hostile-code sandbox, provider-side global deletion, or regulatory compliance claim is made.
- The next phase is consolidated local verification and remediation of any failures. Do not perform a destructive migration or data purge until a backup/recovery path is confirmed.

---


### Council result-integrity hardening — 2026-12-06

- A provider execution marked succeeded without a usable persisted result is now treated as a failed Council participant. The existing wave-failure path requests cancellation of other active participants instead of leaving the Council waiting or advancing with an empty contribution.
- Removed literal backslash-newline sequences from peer-review and chairman prompts so the model receives correctly separated decision context and references.
- Added a regression test for an unusable successful execution result. Tests remain unexecuted pending the consolidated validation phase.
- Founder-triggered wave advancement remains deliberate: each subsequent wave creates billable executions and therefore stays behind an explicit founder action. Workspace-wide spend reservations/caps apply to all Council executions; a separate Council-specific cap remains future work.
## Council state-machine hardening — 2026-12-06

- Unknown or newly introduced execution states are now treated as a failed Council participant **and** set the wave failure flag. This ensures the existing cancellation path is initiated for remaining participants rather than leaving the Council stuck in a non-terminal state.
- Added a regression test for an unknown provider/OS execution state. The test has been committed but not executed; consolidated verification remains pending.
- This does not change the Council's advisory-only authority or introduce automatic wave advancement. Founder-triggered advancement remains the current behavior.

## Durable LLM Council orchestration — 2026-12-05

**Code commits:** `1a40a924` (durable session/participant schema and first API tranche), `f8d13e4e` (advisor, peer-review and chairman wave orchestration), `70f6d22a` / `8ba5a580` / `479a5074` / `1cc988d3` / `5874519f` / `5c5e3186` / `3cde50bc` / `7de7cd1a` (client grant binding, metadata registration, lifecycle and state fixes).

- Added tenant-scoped `CouncilSession` and `CouncilParticipant` records with forced RLS, append-only history (no DELETE grants), pinned agent versions, source task, stage, anonymous labels, execution IDs and result digests.
- Added founder-only APIs to start, inspect and advance a Council. The start operation requires five distinct Claude Managed Agents and all five thinking lenses plus a separate chairman. It creates five independent OS Tasks and durable OS Executions; it does not pretend provider child threads are separate executions.
- Advancement is explicit and durable: after all five advisors succeed, the founder advances to five anonymous peer-review executions; after all reviews succeed, the founder advances to the separate chairman synthesis execution; a final advance marks the Council complete. Failed/cancelled work yields a partial Council; queued, claimed, running, retry-wait and paused executions are not misreported as completed.
- All six agents must share one data class. Client-owned commercial work requires six separate, founder-approved client runtime grants—one per agent machine identity—and each execution is independently revalidated by the existing execution service. Public/synthetic Council sessions reject client-owned source tasks and any client grant map.
- Prompts and source references are bounded and sanitized through the Data Protection Gateway. The decision question is persisted only within the founder-requested durable Council record and its execution task inputs. Advisor/reviewer outputs remain in the normal OS Execution result store; participant rows retain result digests, not duplicate transcripts.
- Existing workspace provider-spend policies and per-execution reservations govern cost. All Council executions share the workspace monthly reservation/settlement account and its founder-configured cap; each Council execution is capped to one attempt. A separate per-Council hard cap/reservation across all waves is not implemented.
- **Verification:** focused model/orchestration tests and migration graph tests have been added. They have not yet been executed successfully. CI run [47552333885](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/47552333885) is pending at the latest check. An earlier CI run found a naive-vs-aware timestamp comparison in the client grant route (2,128 passed, 1 failed); fixed in `593b9f18`, with a regression test. Do not mark this tranche tested until the current run completes.
- **Remaining:** automatic wave advancement is intentionally not connected: the founder explicitly advances each billable wave through the API. The five reviewers are the same five advisor agents, with randomized session-local labels; this is anonymized peer review, not cryptographic or strict double-blind review. A founder-facing Council page with session inspection, advance/reconcile and cancel controls exists. Commercial Council operation depends on the existing per-agent grant setup. No live provider configuration is included.

---

## Client-scoped commercial runtime authorization — 2026-12-05

**Latest code commit:** `4fe2d1fa575d7c02e2b9e8c861d2f47fe031a913`.

- Added a durable `ClientRuntimeAuthorization` record bound to one organization, workspace, client, Claude Managed Agents machine identity, commercial data class, founder approval, purpose, evidence reference, expiry and revocation state.
- Added founder-authorized grant/revoke API operations. Approval resource IDs are opaque, deterministic UUIDs and fit the existing 36-character approval resource contract. Grants expire within 30 days. Revocation cancels bound active sessions and revokes their session credentials.
- Bound `AgentSession` and `Execution` records to the exact client and authorization through composite foreign keys and check constraints. Commercial execution creation resolves task → milestone → project → client and rejects missing, cross-client, expired, revoked or wrong-agent grants.
- Revalidates the grant at execution dispatch, tool-session creation and every tool invocation. Business context reads and draft writes additionally require all source records to resolve to the exact client bound to the session. Workspace-wide machine identity data-class grants remain public/synthetic; commercial access is granted only through the client-specific record.
- Added additive migrations `w1c3e5a7b9d2`, `w2d4f6a8b0c1`, and `w3e5f7a9b1c2`, preserving the single canonical Alembic head. Added migration graph/schema tests, session revocation tests, and commercial execution tests for missing grants, client mismatch and revocation.
- **Verification:** GitHub Actions run [47547490093](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/47547490093) was still running backend/PostgreSQL tests at the last check; migration graph, PostgreSQL migration upgrade, Python compilation, runtime image verification and frontend checks had passed. The subsequent opaque approval resource-ID correction at `4fe2d1f` has its own CI run pending. Do not treat the implementation as fully verified until that run completes.
- **Still not implemented / not proven:** provider child threads are not represented as independent OS Execution/Attempt records and have no reliable child-level usage attribution; specialist profiles remain curated source definitions without a durable specialist-key-to-position binding (the underlying workspace-scoped workforce positions now support founder-governed member assignment); skill admission is reviewed and version-pinned through AgentVersion, but automated effectiveness measurement and controlled evolution are incomplete; full retention/deletion across provider copies, logs, traces, backups and artifacts; hard per-execution sandbox/egress/resource isolation; live Anthropic Managed Agents provisioning, webhook registration and Code/Cowork smoke tests. Durable Council orchestration, anonymous peer-review workflow and founder UI are implemented, with founder-gated advancement.
- Claude Agent SDK remains deferred until isolated sandbox, egress, identity, resource limits, cancellation and cleanup are demonstrated. No production deployment or compliance claim is made.


---

## Claude private business workflow tool integration — 2026-12-05

**Code commit:** e1420d34680954fc391428ce94c1f614092d0ef2.

- Added the OS-owned Managed Agents custom tools business.workflow.context.read and business.workflow.draft.save through the existing Tool Gateway callback. Both are commercial-data-only and require exact machine scopes plus an active workspace workforce capability grant.
- Context reads are exact org/workspace scoped, return minimized source fields, omit contact email/phone, include only approved active public/internal knowledge in the same workspace/client scope, and include active service-catalog facts without prices.
- Draft saves create only source-linked BusinessDraft records, use ToolInvocation idempotency, sanitize content and persist minimal audit metadata. No send, approval, invoice issue, payment matching, pricing or CRM mutation is exposed.
- Founder brief now returns bounded source-linked action items and accurate full-result counts/totals, with receivables grouped by currency.
- The same commit reconciles the QA attestation gate order and restores the canonical single Alembic head by placing the worker row-lock privilege in the existing canonical head migration.
- Added focused tests, documentation and Founder Console read-model support. **No tests or CI were run for this implementation batch; consolidated validation remains deliberately deferred.**
- External Anthropic account provisioning, provider smoke tests, machine identity/capability grants and production activation remain separate founder-controlled gates.

## Trusted Evaluation Harness runner evidence — 2026-12-05

**Code commits:** `a60f28f32d707fd9ddd1f1ac68a25bb0e33b581c` (API verifier, trust registry and persistence), `b045e89a790c830de5bdfea36346b0cce434c5d3` (runner-side manifest builder), `1b39bfd7020a9ba91bffb9cd7a89de7321043ff8` (unique migration revision), and `bb93ff6e0122c25d0598bfc1cc40abfe24e012c0` (API replay-race handling and endpoint test).

- Added an optional, strict runner manifest to evaluation submissions. Ed25519 verification reuses the existing hardened Red Team runner-attestation verifier and a separate public-key trust registry; there is no second signature implementation.
- The signature binds organization/workspace, unique run ID, pack, commit, environment, data class, suite and dataset revisions, deterministic digest of exact expected/actual evidence plus evaluator result, outcome, runner identity, approved image/toolchain digests and execution time window.
- Persisted the signed manifest and trust classification. Unattested submissions remain `self_reported`; valid manifests are marked `trusted_runner`. Replays of a previously persisted run ID are rejected. Completion-verification runs cannot use caller-signed evidence because their authoritative facts are enriched from OS database state.
- Added runner-side manifest construction and tests for valid signatures, cross-workspace replay, altered evidence, changed dataset revision, untrusted runner image, API persistence and run-ID replay. **These tests have been added but have not been executed.**
- A trusted signature does not authorize deployment. Every evaluation remains `release_eligible=false` with `release_gate_not_integrated` until the production release approval transaction consumes the required trusted evaluation set. No automatic release or production action was added.
- Configure `EVALUATION_TRUSTED_RUNNER_KEYS_JSON` with public keys only. Private signing keys remain in the isolated runner. No provider account, hosted runner or external service activation is included.
- Migration `e6a2c4f8b0d2` adds nullable manifest storage. A duplicate Alembic revision ID was found during review and corrected in `1b39bfd`; the API now maps concurrent duplicate run-ID inserts to HTTP 409 and has a committed signed-runner endpoint test. Migration graph/upgrade and consolidated tests remain unverified. No CI run was triggered.

# Agency OS — authoritative implementation status



## Public research source-fetch integration — 2026-12-05

**Code commits:** `31148349df680711632fdcd84eab1ce5c76e23bc` (initial adapter) and `c2f44878cec34dd5eae26963b0ae3c72d9664c50` (URL parsing and provider request hardening).

- Added the workspace-scoped, public-data-only `revenue.lead.research.source.fetch` tool and fixed-endpoint Firecrawl v2 adapter.
- The adapter accepts one explicit public HTTPS URL, does not follow redirects at the application HTTP client, rejects Firecrawl-reported cross-host final URLs, bounds content to 20,000 characters and passes title/body through the Data Protection Gateway. The provider key is process-environment-only (`FIRECRAWL_API_KEY`) and missing configuration fails closed.
- Added focused tests for tool registration, URL rejection, provider request shape, cross-host redirects, missing credentials, rate limiting and tool dispatch. **These tests have not been executed by the implementation agent.**
- This is source retrieval, not company discovery, contact enrichment, claim verification, lead creation or outreach. Firecrawl account configuration, provider retention/data-processing review and worker egress controls remain external gates. Keep this integration disabled until those controls are reviewed.
- No CI run was triggered for this batch at the founder's request to reserve consolidated validation for the local environment.

## Current implementation checkpoint — 2026-12-05

**Current implementation commit on main:** `93788fa5c2b30dec8686451df428ac7f02cf8df4` (conservative cross-source company identity matching for founder-reviewed research promotion; tests added but not executed).

**Latest recorded CI verification:** GitHub Actions run [47528322318](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/47528322318) passed on `95dc6552ec946b9501f160921b87dbf2d663e01a`: **2,045 backend/PostgreSQL tests passed in 161.51 seconds**; frontend TypeScript check and production build passed; hardened runtime image verification, PostgreSQL role bootstrap, Alembic graph checks, disposable PostgreSQL migration upgrade and Python compilation passed. The subsequent Firecrawl source-fetch commits (`31148349`, `c2f4487`) and company-identity commit (`93788f`) are not covered by that CI run. Their added focused tests have not been executed by the implementation agent. This is historical CI evidence, not consolidated security/release validation.


### Cross-source company identity hardening — 2026-12-05

- **Code commit:** `93788fa5c2b30dec8686451df428ac7f02cf8df4`.
- Added deterministic Unicode/case/punctuation normalization and conservative terminal legal-form suffix handling for company identity matching.
- Founder promotion of an approved research draft now checks CRM leads only inside the exact organization/workspace. A possible match returns HTTP 409 for founder review; it never auto-merges records. The normal CRM lead-create path still allows multiple legitimate contacts/prospects at the same company.
- Added unit and SQLite-backed tests for legal suffix variants, normalization, workspace/org isolation, fuzzy-match avoidance and short-name collision avoidance. **Tests have not been executed by the implementation agent.**
- No schema migration or external service is required. No CI run was triggered; consolidated local validation remains pending.

### Implemented and CI-verified in the latest Revenue tranche

- Deterministic outbound email content/integrity gate: plain-text-only, recipient/contact identity match, unresolved-template rejection, 220-word limit, one-link limit and low-quality phrase checks. Applied at draft creation and rechecked at approval/queue time.
- Provider-neutral email send contract and fail-closed unconfigured provider.
- Feature-gated Resend adapter with fixed HTTPS endpoint, redirects disabled, bounded timeout, API-key isolation, stable outbox idempotency key, response identifier validation, and permanent/transient failure classification.
- Optional outbox handler for approved outreach messages. Before every attempt it reloads the exact workspace message, active sender, consumed founder approval, immutable content snapshot, current consent/legal-basis evidence, contact identity, suppression and active stop state. Provider HTTP runs outside the database transaction. Accepted provider IDs and audit events are persisted; permanent provider rejections become a durable failed state.
- Signed inbound provider webhook endpoint with HMAC-SHA256 timestamp validation, idempotency, bounded key ring and fixed org/workspace/provider bindings. Reply, opt-out and bounce stop behavior is monotonic and idempotent.
- Public lead research capture with source-linked buying-signal evidence, DPG sanitization and deterministic fit scoring. Agent-supplied scores are not trusted. Founder review and promotion remain separate and duplicate-safe.
- Sellbird is retained as a pinned AGPL-3.0-only reference; no upstream source, prompts, assets, scripts or skills were copied.

### Current limitations — do not mark these complete

- No automated public-company discovery/crawler, contact enrichment or deliverability-verification adapter. Research capture accepts agent-supplied public source references; it does not independently fetch or verify URLs.
- Resend dispatch is disabled by default. Live credentials, verified sending domain and DNS (SPF/DKIM/DMARC), webhook keyring, provider account settings, worker egress policy and external smoke tests remain founder-controlled activation tasks. Provider-side idempotency is bounded by the provider's documented window; ambiguous outcomes beyond that window require manual reconciliation.
- The outbox provides at-least-once delivery, leases, heartbeat, retries and dead letters. Dedicated failure-injection and concurrent dispatch acceptance for provider-accepted-before-persisted recovery remains part of the outstanding integration validation.
- Durable LLM Council orchestration is implemented with independent advisor, anonymous peer-review and chairman-synthesis waves. It remains advisory-only; founder advancement is required between waves, and provider usage is governed by the shared workspace spend cap rather than a Council-specific cap.
- General Evaluation Harness results can still be self-reported. Signed runner identity, immutable commit/environment/test manifests and non-bypassable release blocking remain incomplete.
- Learning candidate capture and founder promotion exist, but automated effectiveness measurement and controlled skill-evolution workflows remain incomplete.
- Retention scrubbing covers selected session/tool payloads; full business-record, artifact, log, backup and provider-side retention/deletion reconciliation remains incomplete.
- Telephony: governed outbound dispatch is implemented behind explicit provider injection, with exact consumed founder approval, live consent/suppression rechecks and an opt-in development/test mock adapter. Focused tests are added but not run; live provider execution and production configuration remain unverified.
- Invoice and payment-receipt foundations exist; payment-provider reconciliation, refunds/credit notes and accounting/tax integrations are not implemented.
- CodeRabbit configuration and local Claude Code review command exist. CodeRabbit GitHub App installation/authorization and hosted review execution remain unverified.

## Claude business workflow hardening — 2026-12-05

- Commit `6efbe3e` narrows each workflow to its permitted source-record types, removes opportunity/project/proposal pricing and budget values from meeting-to-proposal model context, removes service-catalogue pricing models from that context, and honors explicit legal holds in both context retrieval and draft citation validation.
- Regression coverage was added for mixed workflow source types, financial-context minimization, legal-hold context retrieval and legal-hold citations.
- Commercial business tools remain intentionally blocked from Managed Agents until client-specific authorization is implemented end-to-end. Do not change their data class to public/synthetic or widen workspace-level machine identity grants as a workaround.
- **Verification:** tests were added but have not been run in this implementation pass; consolidated validation remains pending.


## Dummy integration adapters — 2026-12-05

- Added idempotent in-memory email and telephony provider adapters. They return clearly marked mock provider IDs and perform no network calls.
- Added deterministic mock runtime scenarios for success, transient failure, permanent failure, manual review, pause and cancellation. The mock runtime rejects non-synthetic data.
- Added regression tests for idempotency conflicts and scenario behavior. These tests are written but have not yet been run; consolidated validation remains pending.
- Existing in-memory private artifact storage remains the storage dummy. Live providers and external account setup remain out of scope for this implementation phase.


## Governed telephony dispatch — 2026-12-05

- Added `app/telephony/dispatch.py` and wired its handler into the outbox registry through explicit provider injection.
- The handler revalidates exact approval payload, founder-consumed state, 15-minute approval age, current channel-specific call consent, exact contact phone match and lead suppression immediately before dispatch.
- Provider I/O occurs outside DB transactions; provider acceptance is persisted and audited. A provider-accepted call is not used to resurrect a call that was concurrently stopped.
- Added a development/test-only worker flag, `MOCK_TELEPHONY_DISPATCH_ENABLED`, default false.
- Added focused dispatch and worker-guard tests. They have not been executed; no live dialing or provider setup is claimed.


## Worker mock adapter wiring — 2026-12-05

- Added default-off worker settings for mock telephony, automation and email dispatch. The worker injects the corresponding adapters into the normal outbox handler registry.
- All three switches fail closed outside development/test. Mock email continues through the existing sender/approval/consent checks; mock telephony continues through call approval/consent/suppression checks; mock automation uses the minimized lead event contract.
- Added worker-level tests for default-off configuration, production rejection and adapter injection. These tests have not been run. GitHub Actions was pending at the last status check.


### Persisted workforce position assignment — 2026-12-06

- Added a founder-only workspace-scoped assignment API for the existing durable `workforce_positions` catalogue: `PUT /v1/orgs/{org_id}/workforce/positions/{position_id}/assignment?workspace_id=...`.
- Assignment validates that the member belongs to the same workspace and department, is not retired or founder-reserved, and does not exceed the position autonomy ceiling. A null member ID explicitly unassigns the position.
- Assignment is organizational metadata only. It does not activate a member, enable a capability, issue credentials, create a session or grant tools. Changes are audited and repeated identical assignments are idempotent.
- Added API regression coverage for assignment/unassignment, non-activation and operator denial. Tests are committed but not run; consolidated CI validation remains pending.


## Consolidated engineering batch — 2026-12-06

### Workforce specialist identity binding
- The authenticated workspace specialist catalog now resolves each stable `specialist_key` to a durable `WorkforcePosition` only when `position_key` exactly matches. It returns the position ID, status, department, autonomy ceiling and assigned member ID.
- No fuzzy title matching is performed. Unmatched specialist identities explicitly return `position: null`. The existing founder-governed position assignment endpoint remains the only assignment mutation path; linking a member does not activate the member or grant capabilities.
- Added unit tests for exact-key matching and the non-activation boundary. Tests have not yet been run.

### Remaining work in the six-area batch
- Learning effectiveness and controlled skill evolution: the existing learning-candidate and reviewed AgentVersion paths are present, but outcome-linked skill effectiveness records, minimum-sample evaluation and founder-approved promotion/rollback remain incomplete.
- Retention/deletion: bounded metadata and derived-text scrubbing plus founder-approved exact-version artifact deletion are present. Provider-side copy deletion, provider reconciliation receipts, and complete log/trace/backup/artifact retention orchestration remain conditional or incomplete.
- Runtime isolation: the Managed Agents adapter rejects unrestricted provider networking and requires a restricted cloud environment. A separately enforced local container sandbox with CPU, memory, PID, filesystem and egress controls is not yet implemented or proven.
- Execution and financial governance: durable provider child-thread lifecycle rows and workspace spend reservations/caps are present. Thread-level usage attribution remains unavailable without provider evidence, and a separate cumulative Council-session budget cap is not implemented.
- Claude adapter: execution, event handling, MCP credential lifecycle and webhook intake are implemented behind configuration. Live environment/agent provisioning, webhook registration and provider smoke tests require Anthropic credentials and account access.
- No claim is made that CI, migrations, local tests, provider setup, production isolation or compliance have been verified by this batch.


## Consolidated engineering implementation batch — 2026-12-06

### Area 1 — Workforce and specialist governance
- Implemented in the preceding commit: specialist identities resolve to durable workspace workforce positions by exact stable key; founder-governed position assignment remains the only mutation path.

### Area 2 — Learning effectiveness and controlled skill evolution
- Added idempotent outcome measurements tied to successful executions in the same workspace, with synthetic/public/internal data-class admission only.
- Added effectiveness reporting with a five-observation minimum and 0.70 average-score gate.
- Added version-pinned skill-evolution proposals. Only founder authority can approve; approval rechecks the active base version, creates an immutable AgentVersion and activates it. Rejection does not mutate the agent.

### Area 3 — Retention and deletion
- Existing bounded worker retention continues to scrub terminal session metadata, old tool invocation payloads and derived artifact text; exact-version artifact deletion and provider Vault cleanup remain separate lifecycle paths.
- Provider-side copies outside supported provider deletion APIs and full log/trace/backup retention remain conditional/unverified. No broad destructive purge was introduced.

### Area 4 — Runtime isolation
- Tightened API and worker Compose resource ceilings with no-swap memory caps and file-descriptor limits. Existing non-root execution, read-only root filesystems, dropped capabilities, no-new-privileges, PID/CPU/memory limits and noexec tmpfs remain.
- This is container/service isolation. A separate per-task hostile-code sandbox is not claimed as implemented.

### Area 5 — Execution and financial governance
- Added a founder-configurable Council cumulative budget in integer USD cents, defaulting to 1,500 cents and bounded to 1–1,000,000 cents.
- Each new Claude session reservation for a Council participant locks the Council row and checks all reserved, settled and uncertain participant reservations before authorizing provider dispatch. The existing workspace monthly cap remains an independent upper bound.

### Area 6 — Claude Managed Agents integration
- Added a founder-only, workspace-authorized runtime-readiness endpoint that reports missing configuration requirements without exposing secrets or calling Anthropic.
- Existing constrained environment validation, runtime adapter, event/webhook intake, MCP credential lifecycle and mockable HTTP seams remain the integration boundary. Live provisioning and provider smoke tests require Anthropic account credentials and access.

### Verification status
- New governance and readiness regression tests are committed but have not been executed here.
- Alembic upgrade, PostgreSQL RLS/FK behavior, full pytest/CI, Docker Compose startup, local resource enforcement and live Anthropic operations remain unverified. No production or compliance claim is made.


## Final boundary implementation update (2026-12-06)

- Added an opt-in dedicated sandbox controller and minimal Python runtime image. It fixes the gVisor `runsc` runtime, denies network, runs non-root with read-only root, dropped capabilities, no-new-privileges and bounded CPU/memory/PIDs/files/output/time. It is isolated from API/worker Docker sockets. The controller alone receives the host Docker socket; this remains a high-privilege boundary requiring host review. Host-run broker (not a Compose service); the Docker socket is not mounted into API/worker containers. The broker fails closed unless `runsc`, the local image and a 32+ character HMAC secret are available. It is integrated as an explicit worker runtime; execution creation accepts bounded code only for sandbox-pinned agents and synthetic/public data, and the worker binds dispatch to its live execution lease. Source is scrubbed at terminal completion/cancellation.
- Added a durable, founder-approved workspace deletion ledger for agent-session metadata and tool-invocation payloads. Approval consumption, request persistence and audit share one transaction; worker processing runs under workspace capability and records a completion receipt. Artifact deletion continues through its existing exact-object-version workflow.
- Not implemented/verified: provider-side deletion receipts, backup expiry and restore replay, generic deletion of arbitrary business records, actual gVisor host installation/runtime tests, provider-side deletion receipts, backup expiry/restore replay, and broad business-record erasure adapters. These remain explicit external/host or further integration work; no global-erasure or hostile-code-isolation claim is made.

- Added legal-hold flags for agent-session metadata and tool-invocation payloads. Retention skips held records; deletion requests check the hold both at request time and again in the worker. PostgreSQL triggers prevent the normal app and worker roles from changing the hold flags. Hold administration remains a trusted database/migration operation, not a public API.
