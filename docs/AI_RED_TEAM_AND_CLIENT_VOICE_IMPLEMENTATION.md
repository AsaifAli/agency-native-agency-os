# AI Red Team and Client Voice Agent — Implementation Contract

**Status:** Red-team skill, bounded synthetic scenario engine, persisted assessment/attempt/finding workflow, private evidence storage and evidence-based Evaluation Harness pack are implemented in source. A worker processor supports injected reviewed runners, evidence persistence and lease heartbeats, but the production runner registry remains empty, so real assessment attempts are not executed. The append-only remediation/retest workflow is implemented, and QA issue closure now blocks linked critical/high findings until a passed independent verification is persisted. A deterministic voice-session policy guard and its test contract are also implemented. The commit-bound Red Team release decision and expiring high-risk acceptance API are now implemented for local/development/staging assessments. The production deployment gate remains unwired. Ed25519 runner attestation signing, atomic persistence, and verification are implemented, but no production runner registry or runner deployment is configured. Real-time voice runtime and live telephony remain unimplemented and disabled. Runtime/test status must be confirmed from CI; no live client scan or call is claimed.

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
- `app/red_team_evidence.py` writes private, versioned evidence objects and verifies exact object version, digest, size and assessment/attempt scope before evidence can support a result. `red_team_evidence_objects` durably indexes those exact versions and retention/legal-hold metadata; release clearance rejects references absent from that index.
- `app/worker/red_team_processor.py` supports injected scenario runners, evidence storage, lease heartbeats, evidence-backed finding creation and optional Ed25519 signing. Signed attestations bind runner/key identity, workspace, assessment, attempt, scenario, target, commit, environment, data class, pack version, outcome and evidence references. A hardened database wrapper delegates to the existing lease-fenced completion function and appends the signature in the same transaction. Release clearance and independent remediation verification require a valid signature from the API process's explicit trusted-runner public-key registry. Missing, malformed, unknown or mismatched signatures fail closed. The default runner registry is immutable and empty; the production worker currently injects neither a runner registry nor an evidence provider, so queued attempts remain untouched.
- `app/evaluation/packs/red_team.py` adds the `ai_red_team` evidence evaluation pack to the existing Evaluation Harness. It fails closed on missing scenario coverage/evidence, failed scenarios and unresolved critical/high findings. It evaluates supplied evidence; it does not run attacks.
- Focused tests exist for persistence, authorization, evidence integrity, worker claim/lease/recovery and finding creation. Test execution status must be read from the current CI run; source presence alone is not a passing test result.

### Remaining backend work before production use

- Wire only reviewed, version-pinned scenario adapters and a private evidence provider into a controlled worker deployment; keep the registry disabled until sandboxing, egress denial, resource limits, data policy and authorization checks are independently reviewed.
- Provision and independently review a production runner adapter, private evidence provider, isolated sandbox, egress policy and resource limits. Configure the worker signing identity/private key and the API trusted public-key registry through the secret-management path; no private key belongs in source control or prompts. Attestations currently bind the persisted result and evidence references, while artifact-level integrity remains enforced by the private evidence receipt verifier. Production release integration and live scanning remain disabled until the deployment adapter, trusted runner, operational controls and end-to-end acceptance tests exist.ce.
- Wire the Red Team release-decision API into the actual deployment/release action, including the existing `production.release` approval transaction. The current API records a clearance decision for supported local/development/staging assessments; it does not yet stop a deployment pipeline or authorize production environments.
- Extend the QA issue handoff with assignment/ownership and due-date tracking. Critical findings must never be waived.
- Complete provider-backed retention/deletion and orphan-evidence reconciliation across database records, exact object versions, logs and backups. The metadata index is present, but no production object-storage provider or reconciliation worker is configured.
- Confirm the founder-authorized scope API and approval consumption remain atomic under concurrency; never accept caller-supplied authorization booleans.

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
