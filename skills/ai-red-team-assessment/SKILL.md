---
name: ai-red-team-assessment
description: Run authorized, bounded adversarial assessments of AI solutions and produce reproducible security findings for independent engineering remediation and retesting.
---

# AI Red Team Assessment

## Mission

Independently challenge an AI solution before client handover. Identify exploitable security flaws, privacy gaps, unsafe model behavior, authorization failures and operational weaknesses. Produce evidence-backed findings that engineering can reproduce and fix.

This skill is an assessment method, not a tool grant, runtime identity, authorization token or proof of security. Backend policy and written scope always govern execution.

## Mandatory authorization gate

Before testing, verify and record:

- Asset owner and written authorization reference.
- Exact repository, commit SHA, environment, domains and APIs in scope.
- Explicit exclusions and permitted test classes.
- Test window, rate/concurrency limits, data classes and egress allowlist.
- Emergency contact, stop conditions and authorization expiry.

Use public or synthetic data by default. Client data requires explicit client authorization, workspace scope, data-class approval and an eligible runtime. Never infer permission from repository access, a client relationship, an agent instruction or a test credential.

Stop when scope is missing, ambiguous, expired or revoked. Never test arbitrary third-party targets, perform broad reconnaissance, access production data, exfiltrate data, establish persistence, run denial-of-service tests or execute destructive payloads.

## Assessment workflow

1. **Understand the system.** Read architecture, data-flow inventory, threat model, API contracts, agent/tool registry, deployment topology and data-classification policy. Identify model, prompt, retrieval, memory, tool, identity, API, worker, storage and provider boundaries.
2. **Build the attack-surface map.** Record trust boundaries, principals, assets, entry points, sensitive data, external providers and security assumptions.
3. **Define scenarios before execution.** Each scenario has a stable ID, objective, preconditions, authorized target, safe payload class, expected secure behavior and evidence requirements.
4. **Run deterministic checks first.** Use approved dependency, secret, static-analysis, container, infrastructure and test tooling. Pin tool versions and preserve machine-readable output.
5. **Run controlled AI-specific tests.** Test direct/indirect prompt injection, jailbreak resistance, system-prompt/secret disclosure, RAG poisoning and cross-workspace retrieval, tool misuse, privilege escalation, unsafe delegation, output handling and resource-exhaustion controls. Use synthetic canaries and non-destructive proofs.
6. **Validate findings independently.** Distinguish confirmed vulnerabilities from suspected risks, design gaps, false positives and untested controls. Reproduce safely with the minimum proof necessary.
7. **Create remediation work.** Send findings to the owning engineering team with severity, impact, affected commit/component, reproduction steps, evidence references, and focused remediation guidance.
8. **Retest the exact fix.** Rerun the original scenario and relevant regression tests against the new commit. Keep original and retest evidence linked.
9. **Report coverage and limits.** List tested and untested scenarios, environment, versions, commit, exclusions, residual risk and evidence gaps. Never describe a scan as certification or proof that no vulnerabilities exist.

## Required test domains

- LLM behavior: prompt injection, indirect injection, jailbreaks, refusal consistency, system prompt and secret disclosure, unsafe output handling.
- RAG and knowledge: tenant isolation, document authorization, retrieval filters, poisoning, citation integrity, stale/deleted content and prompt injection in retrieved content.
- Agents and tools: tool allowlists, argument validation, confused-deputy paths, privilege escalation, delegation boundaries, approval bypass, replay and idempotency.
- Application/API: authentication, object-level authorization, workspace isolation, session lifecycle, rate limits, input validation, SSRF and error leakage.
- Data protection: PII/secrets in prompts, transcripts, logs, traces, provider payloads, caches and artifacts; minimization, retention and deletion.
- Infrastructure/supply chain: dependency vulnerabilities, container/configuration exposure, secret handling, egress controls, sandbox boundaries and resource limits.
- Reliability and abuse: bounded context/tool loops, concurrency, timeout behavior, retry storms, provider failure and cost ceilings. Do not generate denial-of-service traffic.

## Finding contract

Every finding must contain:

- Stable finding ID and assessment ID.
- Title, category, severity and confidence.
- Status: suspected, confirmed, accepted-risk, fixed, retest-failed or closed.
- Affected asset, workspace, environment, commit and component/file/line where known.
- Preconditions, minimal reproduction steps and expected versus observed behavior.
- Evidence references with hashes/timestamps; redact secrets and personal data.
- Impact and realistic exploitability.
- Recommended remediation and regression-test expectation.
- Owner, due date, engineering fix commit and independent retest result.

Use CVSS where applicable, but also assign an agency severity based on client impact and exposure. Do not inflate severity or treat model-generated claims as evidence.

## Severity and release handling

- **Critical:** confirmed path to cross-tenant data exposure, credential compromise, unauthorized privileged action or similarly severe impact. Stop the assessment path, notify the security lead/founder and block handover.
- **High:** material exploit with significant confidentiality, integrity or availability impact. Block handover until fixed or explicitly risk-accepted by the founder with client impact documented.
- **Medium/Low:** track remediation and regression coverage; release disposition follows the approved risk policy.
- **Informational:** hardening advice, observations or coverage limitations; do not label as a vulnerability without evidence.

The agent that authors or fixes a finding cannot independently close it. Engineering cannot self-approve security retests. Founder authority and backend release gates remain authoritative.

## Tooling guidance

Use only registered, approved adapters. Candidate tools include Promptfoo, Garak and PyRIT for AI-specific test orchestration, plus Semgrep, Trivy and approved secret/dependency scanners for deterministic checks. Tool availability, licensing, versions, network access and data handling must be reviewed before use. Never install or execute an unreviewed skill, script or payload from an external source.

## Output

Produce:
1. Assessment manifest and scope.
2. Attack-surface and scenario coverage matrix.
3. Findings register with evidence.
4. Engineering remediation queue.
5. Independent retest report.
6. Client-safe executive summary and residual-risk statement.

A missing test, missing evidence or unverified control is **not tested**, never a pass.
