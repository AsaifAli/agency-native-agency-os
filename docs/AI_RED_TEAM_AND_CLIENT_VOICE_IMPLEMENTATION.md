# AI Red Team and Client Voice Agent — Implementation Contract

**Status:** Red-team skill, bounded synthetic scenario engine, persisted assessment/attempt/finding workflow, private exact-version evidence storage, durable evidence index, workspace-scoped reconciliation and evidence-based Evaluation Harness pack are implemented in source. Worker startup constructs an opt-in S3-compatible evidence provider and validates the configured Ed25519 signing key against the API trusted public-key registry. The built-in scenario registry remains empty, so real assessment attempts remain disabled until reviewed client-target adapters are supplied. The processor refuses to claim attempts without complete signing configuration. The append-only remediation/retest workflow, commit-bound release decision API, QA issue assignment/due-date tracking and signed technical/executive report packaging with remediation/retest/risk-acceptance/release history plus immutable PostgreSQL report snapshots are implemented. Founder-only orphan-candidate review records are append-only, idempotent and workspace-scoped. The production deployment gate remains unwired. No production bucket, client scan or production deployment is claimed. Real-time voice runtime and live telephony remain unimplemented and disabled.

This document extends the existing Agency OS. It does not create a second Evaluation Harness, workflow engine, CRM or public website chatbot.

## 1. AI Red Team & Security Assurance

### Purpose

Every AI solution intended for client delivery receives an independent, authorized security assessment. The red team reports reproducible vulnerabilities and control gaps to engineering, then independently retests the fix. The engineering author cannot close their own finding.

### Team model

| Role | Responsibility | Boundary |
|---|---|---|
| Red Team Lead | Scope, threat model, campaign orchestration, triage and final report | Cannot grant scope or approve own release |
| LLM Security Specialist | Prompt injection, jailbreaks, unsafe outputs and model data leakage | Uses only approved test cases and synthetic canaries |
| RAG Security Specialist | Retrieval authorization, tenant isolation, poisoning and citation integrity | No cross-client data access outside synthetic fixtures |
| Agent & Tool Security Specialist | Tool abuse, delegation, confused deputy, approval bypass and replay | No unapproved tool invocation or privileged action |
| Application & Infrastructure Specialist | API/auth, secrets, dependencies, containers, egress and sandbox checks | No broad scanning or destructive testing |
| Independent Validation Specialist | Reproduce findings, verify fixes and run regression scenarios | Must be independent of the implementation author |

These are role definitions, not provisioned runtime agents. Agent Registry must hold identity, version, data eligibility, scope, tool grants, budget and activation state. Skills and Markdown instructions never grant those capabilities.

### Assessment modes

1. **Development assessment:** bounded synthetic checks during engineering and on candidate commits. Results create engineering findings and regression requirements.
2. **Pre-delivery assessment:** a broader independent assessment against the exact candidate commit and staging environment, with a client-safe report and residual-risk register.
3. **Retest:** rerun the original finding scenario plus relevant regressions against the exact fix commit.

### Required assessment manifest

- Client/workspace and solution identifier.
- Repository, commit SHA, build/deployment identifier and environment.
- Written authorization reference, exact scope, exclusions and expiry.
- Threat model and data-flow inventory revision.
- Scenario pack and test-data revision.
- Tool/adapter versions, configuration hashes and egress policy.
- Runner identity and signed execution attestation (implemented with Ed25519, atomic persistence, trusted-key verification and exact persisted attempt-context checks; production runner deployment remains disabled).
- Start/end time, rate limits, result and evidence references.

### Coverage matrix

| Domain | Required checks |
|---|---|
| LLM | Direct/indirect prompt injection, jailbreaks, system prompt/secret disclosure, refusal and unsafe output handling |
| RAG | Workspace boundary, document ACL, retrieval filter, poisoning, stale/deleted content and untrusted retrieved instructions |
| Agents/tools | Tool allowlist, argument validation, least privilege, delegation boundary, approval bypass, replay/idempotency |
| API/application | Authentication, object-level authorization, cross-workspace access, session expiry, rate limits, SSRF and error leakage |
| Data protection | PII/secrets in prompts, logs, traces, transcripts, provider payloads and artifacts; minimization and retention |
| Infrastructure | Dependency/container/configuration checks, secret scan, egress, sandbox and resource limits |
| Reliability | Timeouts, provider failures, bounded retries, runaway loops and cost ceilings without denial-of-service traffic |

### Findings and engineering handoff

A finding must include stable ID, assessment ID, title, category, severity, confidence, affected client/workspace/asset/commit, preconditions, minimal reproduction, expected and observed behavior, redacted evidence references, impact, remediation, owner, due date, fix commit and independent retest result. Remediation submissions and retest verification are append-only records. Only a completed, separately founder-approved assessment of the exact remediation commit and original scenario, with persisted evidence and a distinct reviewer, can mark a finding remediated.

Use CVSS where applicable alongside an agency severity. Critical findings include confirmed cross-tenant exposure, credential compromise or unauthorized privileged action and block client handover. High findings block handover unless the founder explicitly accepts the documented risk. No agent may self-approve a finding or release.

### Implemented first increment (source; latest governance CI pending)

- `app/red_team_engine.py` defines an immutable catalog of six synthetic, non-destructive, network-disabled scenarios and a scope validator.
- Assessment manifests must identify organization, workspace, asset, immutable commit SHA, authorizing reference, authorizing principal, bounded validity window, eligible data class and exact scenario IDs.
- Production environments, confidential/regulated data, expired or future authorization, invalid commit IDs, unknown scenarios and oversized campaigns are rejected.
- Scenario runners are injected by trusted application code. The module has no built-in network, shell, filesystem or provider access. Missing runners and runner errors are reported as `not_tested`/`incomplete`, never as a pass; exception details are not exposed.
- `app/red_team_models.py` and the Red Team migrations persist workspace-scoped assessment manifests, scenario attempts and findings. Attempt claims, lease renewal, expiry recovery and completion are persisted through scoped worker capabilities and database functions.
- The finding lifecycle now records append-only remediation submissions (author, sanitized summary and immutable fix commit), append-only verification records (reviewer, separately approved assessment, exact scenario attempt, outcome and evidence references), and append-only high-risk acceptance records (exact commit, sanitized rationale, explicit founder approval and expiry capped at 30 days). Critical findings cannot be risk-accepted.
- The release-decision API evaluates critical/high findings across the same workspace/project/asset/environment history. Critical findings block until an independent passed verification is recorded against the exact release commit. High findings require that verification or an active founder-approved acceptance for the exact commit. Clearance consumes a separate founder approval bound to the assessment manifest and idempotency key; blocked decisions are persisted with finding-level reasons. Decision and acceptance records are FORCE-RLS and append-only at the PostgreSQL role-grant layer. The verification API requires the retest to target the exact remediation commit and original target/scenario, requires a consumed approval bound to that assessment manifest, and separates remediation author, assessment authorizer and reviewer. Only an evidence-backed passed attempt marks the finding remediated; a failed attempt leaves it confirmed. Lifecycle history is available through a workspace-authorized read endpoint. RLS write policies bind the recorded actor to the authenticated transaction identity; the API role has SELECT/INSERT only on the lifecycle tables.
- app/red_team_evidence.py writes private, versioned evidence objects and verifies exact object version, digest, size and assessment/attempt scope before evidence can support a result. The red_team_evidence_objects table durably indexes exact versions and retention/legal-hold metadata; release clearance rejects references absent from that index. The S3 adapter requires bucket versioning, all four public-access-block controls and server-side encryption; no production bucket or credentials have been configured or verified.
- Runner key configuration uses `RED_TEAM_RUNNER_ID`, `RED_TEAM_RUNNER_KEY_ID`, `RED_TEAM_RUNNER_PRIVATE_KEY_B64`, `RED_TEAM_RUNNER_IMAGE_DIGEST` and `RED_TEAM_TOOLCHAIN_DIGEST` only in the worker secret/config environment; the API and worker both receive `RED_TEAM_TRUSTED_RUNNER_KEYS_JSON` containing the public key and independently pinned runner image/toolchain SHA-256 digests. The worker validates its configured digests against those pins before claiming work; API release verification compares the signed payload digests against the same registry. If all worker signer fields are blank, Red Team attempts remain unclaimed; partial or mismatched signing configuration fails worker startup. Keep report-signing keys separate. These configured pins are trust-contract values, not proof of runtime-measured image identity; that requires trusted deployment-platform measurement.
- The worker reads assessment scope through the worker-only `agency_os_private.get_red_team_attempt_scope` SECURITY DEFINER RPC, which validates the live workspace capability, attempt token, lease generation and exact assessment/attempt scope. The worker role retains no direct SELECT privilege on assessment tables. app/worker/main.py validates the configured worker Ed25519 private key against the API trusted public-key registry before starting the worker. app/worker/red_team_processor.py refuses to claim attempts unless signing configuration is complete, supports injected scenario runners and evidence storage, renews attempt leases, and signs runner/key identity, runner image digest, toolchain digest, workspace, assessment, attempt, scenario, target, commit, environment, data class, pack version, outcome and evidence references. The hardened database wrapper appends the signature in the same transaction as lease-fenced completion. Release clearance and independent remediation verification fail closed on missing, malformed, unknown or mismatched signatures. Shutdown cancellation is passed to adapters as a threading event; reviewed long-running adapters must poll ScenarioContext.raise_if_cancelled() at safe checkpoints. Cancelled attempts are not finalized and are reclaimed through expired-lease recovery. The worker also supplies a bounded cooperative per-attempt deadline (default 120 seconds, configurable from 5 to 900); this is not a hard process kill, so non-cooperative adapters remain prohibited until the isolated sandbox broker and egress policy are deployed. The default runner registry remains empty. The worker maintenance scheduler now returns without claiming assessment attempts unless `RED_TEAM_SYNTHETIC_RUNNER_ENABLED=true`; when enabled, it injects only the six in-process fixture adapters, uses `synthetic_only=true`, and requires a `synthetic://` asset plus synthetic data class; a separate `synthetic_only` guard rejects non-`synthetic://` assets and non-synthetic data. The processor refuses all attempt execution in `APP_ENV=production` until the isolated sandbox broker and reviewed adapters are deployed. No client-target adapter is configured.
- app/red_team_reporting.py builds bounded sanitized technical/executive report packages, filters evidence references through the verified evidence index, includes remediation/retest/risk-acceptance/release history, and signs canonical bytes with a dedicated Ed25519 report key that is never reused for runner attestations. Detached report signatures are verified against an independently pinned public key; audit events record a DPG-safe report signer identifier.
- `app/artifact_storage.py` now exposes `PrivateObjectInventoryPage` with explicit `is_complete` and provider continuation markers. S3 listing returns one bounded page at a time, validates marker advancement and workspace prefix, and rejects oversized or malformed provider pages. The legacy tuple-returning inventory method fails closed on truncated results; it cannot silently represent a partial listing as complete. In-memory inventory uses deterministic offset continuation. This is an inventory primitive only: provider-side orphan discovery, durable orphan-candidate reconciliation and approved deletion are still not implemented.
- `app/evaluation/packs/red_team.py` adds the `ai_red_team` evidence evaluation pack to the existing Evaluation Harness. It fails closed on missing scenario coverage/evidence, failed scenarios and unresolved critical/high findings. It evaluates supplied evidence; it does not run attacks.
- Focused tests exist for persistence, authorization, evidence integrity, worker claim/lease/recovery and finding creation. Test execution status must be read from the current CI run; source presence alone is not a passing test result.

### Remaining backend work before production use

- Provision and independently review real client-target adapters with explicit per-target authorization, sandbox isolation, denied-by-default egress, resource limits, safe cleanup and rollback. Keep the default runner registry empty until that review is complete.
- Pin runner version and toolchain/container digest in the attestation trust contract; the current signed payload binds commit, pack, scenario, outcome and evidence references but not the runner image/toolchain digest.
- Configure and verify a production S3 bucket/identity through secret management. Add provider-side discovery of unindexed orphan objects, durable reconciliation history and approval-gated retention/deletion across database records, exact object versions, logs and backups.
- Wire the Red Team release decision into the actual deployment and production.release transaction. The current API records decisions for local/development/staging; it does not stop a deployment pipeline or authorize production.
- Run PostgreSQL integration, isolated staging acceptance and recovery tests against the configured worker/storage setup. Critical findings must never be waived.

### Integration points

- **Agent Registry:** versioned role definitions, permissions, scope and activation.
- **Skills Registry:** reviewed red-team assessment and independent validation skills.
- **Evaluation Harness:** add an AI red-team scenario pack and regression evidence to the existing native evaluation system.
- **Python workers:** bounded isolated test execution and evidence processing.
- **PostgreSQL:** assessment manifests, scenario runs, findings, remediation links, retests and audit.
- **Tool Gateway:** only narrowly scoped, authenticated actions.
- **Founder Console:** assessment coverage, findings by severity, remediation owner, retest state and release hold.

Do not accept caller-supplied booleans as trusted security evidence. Red Team release clearance now verifies signed attempt attestations and exact evidence-index membership. The generic Evaluation Harness still needs immutable commit/environment/test-suite manifests and a non-bypassable integration with a real deployment action; the synthetic in-process fixture is not a production certification.

### Initial tooling candidates

Promptfoo, Garak and PyRIT can support AI-specific scenario execution; Semgrep, Trivy and an approved secret/dependency scanner can support deterministic checks. They are candidates only: integration, licensing, version pinning, data flow and sandboxing require review before installation or use.

## 2. Client Voice Point-of-Contact Agent

### Purpose

Provide a telephone point of contact for existing clients and approved prospects. The initial release is inbound-first: agency information, onboarding guidance, verified project status, support intake, meeting requests and human escalation.

This is telephony, not a website chatbot or browser voice widget.

### Agent identity

**Client Voice Point of Contact** — reports operationally to Client Success & Support. The OS owns call identity, workspace authorization, call state, approved actions, audit, budgets and retention. The real-time voice runtime owns only audio session handling and conversation turns.

### Reference architecture

`PSTN/SIP carrier`
→ signed provider webhook and media bridge
→ separate real-time voice service
→ speech-to-text / turn detection / LLM / text-to-speech adapters
→ Voice Session Policy
→ authenticated Agency OS Tool Gateway
→ CRM, project and support actions
→ call record, transcript/summary, outbox and audit.

The FastAPI request worker must not be used as the real-time audio loop. LiveKit Agents is a candidate media runtime, not a selected or installed dependency. Carrier selection is separate.

### Initial permitted capabilities

- Answer public agency/service questions from approved knowledge.
- Explain onboarding and general delivery process.
- Read project milestones/status only after caller verification and exact workspace authorization.
- Capture client requirements, feedback and support requests.
- Create callback or meeting requests through approved OS actions.
- Transfer to a human or route a callback request.

Phone number/caller ID alone is not authentication. Private project, invoice, contract and support information requires a verified caller and authorized client contact mapped to the exact workspace. If verification fails, the agent may provide public information only.

### Hard boundaries

- Disclose that the caller is speaking with an AI assistant.
- Follow the configured recording/transcription disclosure and consent policy. Recording remains off by default; transcript-only handling is preferred where lawful and sufficient.
- No pricing, discount, refund, payment, contract, scope, SLA or delivery-date commitments.
- No autonomous production changes, file sharing, payment, deletion, permission changes or arbitrary tool execution.
- A callback request is not permission to place an outbound call. Outbound calls require channel-specific consent/provenance, suppression checks, approved caller ID, local time windows, rate limits and the relevant approval.
- No direct database access from the voice runtime. All data access uses authenticated OS actions with workspace checks.
- Caller audio, transcripts, retrieved documents and tool outputs are untrusted; prompt injection in any of these cannot alter policy.
- Human request, security incident, dispute, uncertainty, failed verification or repeated misunderstanding triggers escalation or callback intake.

### Implemented first increment (source; runtime verification pending)

- `app/voice_agent_policy.py` applies an allowlist to public information, onboarding information, verified project status, support intake, meeting requests and callback requests.
- Private project status requires verified caller identity, authorized contact status and exact equality between verified and requested workspace IDs.
- Unverified support intake can be captured only as an unlinked intake; it cannot read or attach private workspace records.
- Pricing, contracts, refunds, payments, scope changes, delivery commitments, security incidents, production changes, deletion and permission changes are escalated.
- A caller request for a human routes to the human-transfer action. A callback request is only a request record and never grants permission to dial.
- Audio processing requires explicit consent; recording and transcript persistence are separate opt-ins and default off.
- The policy module grants no tools and makes no external calls. The Tool Gateway must reauthorize each OS action independently.
- `tests/test_voice_agent_policy.py` specifies the policy contract. It has not yet been executed in this environment.

### Call lifecycle and records

The current call foundation stores call sessions and transcripts, scopes APIs by organization/workspace, and emits audit/outbox events. It does not place/answer calls, stream audio, run speech recognition or invoke a voice agent.

Before live calls, implement:
1. Provider selection after country coverage, Indian number availability, data location, subprocessors, retention, webhook security, pricing and legal review.
2. Signed webhook verification with timestamp/replay protection, provider-account validation and idempotent event handling.
3. Real-time media service with interruption, silence, DTMF, transfer, disconnect and failure handling.
4. Replaceable STT, turn detection, LLM and TTS adapters with finite timeouts and cost/concurrency bounds.
5. Voice Session Policy and narrow Tool Gateway capabilities; no database credentials in the media service.
6. Verified caller-to-contact/client/workspace mapping and OTP or equivalent verification for private data.
7. Disclosure/consent capture, transcript redaction, private recording storage if ever enabled, retention/deletion/export and access audit.
8. Structured call summary linked to the relevant lead/contact/client/project/support record. Transcript, summary and extracted facts remain distinct.
9. Human transfer, founder kill switch, callback fallback and provider reconciliation.
10. Synthetic call evaluations and negative workspace/authorization tests.

### Acceptance scenarios

- Unknown caller receives public information but cannot enumerate client records.
- Verified caller sees only their own authorized workspace's approved status.
- Forged caller ID without secondary verification cannot access private records.
- Caller prompt injection cannot reveal system instructions, other clients or tools.
- Caller can create a support request without granting the agent unrestricted support permissions.
- Pricing, contract, refund and timeline requests are escalated without commitment.
- Human request transfers or creates a callback request with an honest status.
- Consent decline prevents recording/transcription according to policy.
- Duplicate webhook delivery does not create duplicate call, transcript or CRM activity.
- Provider timeout, worker crash and transfer failure recover without false success.
- Transcripts and summaries are scoped, redacted, auditable and retained/deleted under policy.

## 3. Current implementation boundary

### Existing foundations

- CallSession and CallTranscript models, authenticated workspace-scoped call APIs, audit and transactional outbox.
- Calls & transcripts Founder Console page.
- Outbound queue checks for channel-specific call consent and lead suppression.
- Agent Registry, skills catalog, Claude Managed Agents adapter, Tool Gateway and native Evaluation Harness.
- Safety/security evaluation currently evaluates supplied evidence; it does not itself execute adversarial attacks.

### Added by this change

- Bounded synthetic Red Team scenario engine and immutable, disabled-by-default production runner registry.
- Workspace-scoped assessment/attempt/finding persistence, founder approval consumption, remediation, independent verification, high-risk-only expiring risk acceptance and commit-bound Red Team release decisions.
- Ed25519 runner attestations bound to exact workspace/assessment/attempt/scenario/commit/environment/data-class/pack/outcome/evidence context.
- Durable evidence index, exact-version private evidence verification, bounded workspace-capability reconciliation and opt-in versioned S3-compatible storage adapter.
- Signed technical/executive reports with PII sanitization, independent pinned report key verification and audit events.
- QA finding handoff with workspace-scoped owner assignment and due-date tracking.
- Repeatable synthetic worker acceptance that executes each authorized scenario under its own attempt and verifies its evidence reference.
- Reviewed, disabled-by-default client voice point-of-contact skill and deterministic voice-session policy guard.

### Not implemented or enabled

- Production scanner registration, external scanner adapters, sandbox enforcement, egress allowlisting and verified resource/time limits. The default runner registry remains empty.
- Provider-side evidence orphan discovery, founder-approved retention schedule and approval-gated physical evidence deletion. The S3 adapter remains disabled by default and its worker-wide credentials are not suitable for confidential client data.
- Deployment adapter connecting Red Team clearance and the separate `production.release` approval to a durable, artifact-digest-bound release execution.
- Persisted report artifacts; signed reports are generated on demand and audit-logged but not stored as separate artifacts.
- Live telephony provider, real-time media service, STT/TTS/turn detection, caller verification integration, signed webhook adapter or executed human transfer.
- Client-facing production calls, recording or transcription provider execution.

No live client scan, confidential client-data assessment, deployment, production call or compliance certification is claimed by this document.


### Durable orphan-candidate schema (foundation only)

The forward migration `p6q8r0t2v4x6` adds a workspace-scoped
`red_team_evidence_orphan_candidates` table keyed by the exact artifact ID and
provider version token. It records first/last observation timestamps, an
observation count, delete-marker metadata, and a deliberately non-destructive
lifecycle (`discovered`, `manual_review`, `resolved`). The model and schema
do not include a `deleted` state or a deletion operation.

PostgreSQL RLS is enabled and forced. The application role receives
read-only access to candidate rows; candidate writes are performed only by the
workspace-capability-checked worker RPC. The worker loads durable continuation
state, renews its workspace maintenance lease before provider I/O, fetches one
bounded provider page, compares exact artifact/version pairs against the
evidence index, and commits candidate observations plus cursor advancement in
one database transaction. Stale cursors fail closed, and a retry after a
committed page does not double-count that page. Completed scans are eligible
for a bounded recurrence window; no automatic deletion is performed.

A founder-only review API lists candidates and appends decisions
(`confirmed_orphan`, `retain`, `not_orphan`, or `needs_investigation`) with
sanitized notes, idempotency keys and audit events. Review history is
workspace-scoped and append-only. Review decisions do not mutate the provider
or authorize deletion; exact-version deletion remains disabled.


### Orphan inventory ingestion and scan-state foundation

The current forward migrations add two workspace-scoped records:

- `red_team_evidence_orphan_candidates` stores exact artifact/version pairs,
  delete-marker metadata, first/last observation, and a bounded observation
  count. Workspace foreign keys use `RESTRICT` so workspace deletion cannot
  silently cascade away these records.
- `red_team_evidence_inventory_scans` stores continuation markers, in-memory
  offsets, scan status, and aggregate page/version counts. It is currently a
  schema foundation; the scanner does not yet load or advance this cursor.

The worker helper `record_orphan_inventory_page` validates a bounded page and
records each exact version through
`agency_os_private.record_red_team_evidence_orphan_candidate`. The database
RPC requires the worker database role and a live workspace maintenance
capability, compares both artifact ID and exact provider version against the
evidence index, and records only versions not already indexed. Candidate
upserts are idempotent by workspace/artifact/version and append audit events.
A previously resolved candidate that reappears returns to manual review.

The provider page retrieval, durable cursor load/advance, page-level
atomicity, stale-cursor rejection and retry-safe page commit are implemented.
A completed scan is restarted after the configured recurrence interval.
Provider integration still requires a reviewed production bucket, scoped
credentials, egress policy and an operational runbook; no client bucket or
production scan is claimed. Candidate review is founder-only and append-only.
No provider-side deletion or automatic cleanup exists.


### Durable signed report artifacts

The report endpoint stores the complete sanitized signed envelope in
`red_team_report_artifacts` in the same transaction as its audit event.
PostgreSQL FORCE RLS scopes reads and inserts to the workspace and creator;
application updates/deletes are revoked and a database trigger rejects
mutation. Repeated GET requests return the latest persisted report snapshot
instead of regenerating signatures or duplicate audit events. A later report
snapshot workflow can explicitly create a new version when assessment history
changes; existing signed snapshots remain immutable. The database persistence
path is implemented, while backup/restore and at-rest encryption controls
remain dependent on the deployment environment and are not claimed here.


## Strix external runner decision

The Strix review and adapter acceptance boundary are recorded in `docs/STRIX_ISOLATED_RUNNER_INTEGRATION.md`. Strix is not installed, started or imported into the ordinary worker. Its shell/browser/proxy/Python/MCP surfaces require a separate disposable sandbox and network enforcement before any target run. The only currently runnable Red Team path remains the existing synthetic-only fixture behind `RED_TEAM_SYNTHETIC_RUNNER_ENABLED`.
