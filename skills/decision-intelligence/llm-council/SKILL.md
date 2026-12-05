---
name: llm-council
description: "Pressure-test consequential Agency OS architecture, security, engineering, commercial, and operating decisions through five independent thinking lenses, anonymous peer review, and a chairman synthesis. Use only when there is a real decision with uncertainty, meaningful trade-offs, and material cost of error; do not use for simple factual lookups, routine implementation, or straightforward writing."
---

# Agency OS LLM Council

## Purpose

Give the founder a structured, adversarial decision review when a decision is consequential and genuinely uncertain. The Council is an advisory method, not an execution authority, a model router, a substitute for security controls, or an approval mechanism.

This Agency OS adaptation is based on the LLM Council methodology by Ole Lehmann, adapted from Andrej Karpathy's LLM Council. The upstream skill uses Claude sub-agents; this OS version is provider-neutral and must use only runtimes, agents, budgets and delegation capabilities already authorized by the Agent Registry.

## When to convene

Use for:
- Architecture or major dependency choices.
- Security and data-governance design decisions.
- Runtime/provider or orchestration trade-offs.
- Commercial strategy, service positioning, pricing analysis and major spend decisions.
- Material operational changes with reversibility or failure-cost concerns.

Do not convene for:
- Factual lookups with a determinable answer.
- Routine coding, debugging, implementation or document updates.
- Straightforward drafting or summarization.
- Decisions whose options and constraints are already settled by policy or a mandatory security requirement.

Do not use a Council to debate away a policy, approval gate, legal requirement, security invariant or founder decision.

## The five thinking lenses

These are analytical perspectives, not agent identities, personas, permissions or fixed model assignments.

1. **Contrarian** — identify failure modes, hidden costs, invalid assumptions, downside and what would make the proposal fail.
2. **First Principles** — restate the underlying objective, challenge framing, identify constraints and rebuild the options from fundamentals.
3. **Expansionist** — identify upside, leverage, strategic optionality and adjacent opportunities without assuming they outweigh risk.
4. **Outsider** — assess the proposal without relying on assumed domain knowledge; expose ambiguity, customer confusion and insider blind spots.
5. **Executor** — test feasibility, sequencing, dependencies, costs, ownership, reversibility and the first practical action.

## Council procedure

### 1. Frame the decision

- State the decision, alternatives, objective, constraints, risks and cost of error.
- Retrieve only context the caller is authorized to access in the exact organization/workspace scope.
- Use 2–3 relevant, current sources of context, not a broad workspace dump.
- Separate verified facts, assumptions, estimates and unknowns.
- Preserve provenance; do not copy confidential client data into a broader-scope Council prompt.
- Ask one clarifying question only when a missing fact would materially change the decision. Otherwise state the assumption and proceed.
- Save a bounded framed-question record only when the user requests a durable review or the workflow is configured to persist Council sessions.

### 2. Independent first round

- Select five distinct, authorized Agent Registry versions where available. Do not invent five agents if the registry has not provisioned them.
- Invoke advisors in parallel only when the runtime supports safe bounded parallelism; otherwise use the approved sequential execution path and explicitly note the limitation.
- Give each advisor the same neutral framed question and one thinking lens.
- Advisors must reason independently and must not see each other's output in this round.
- Bound input/output tokens, wall time, concurrency and spend under existing execution budgets.
- Record agent/version, runtime, model/provider where exposed, execution IDs, timeout/error state and cost metadata. Never fabricate a completed advisor.
- A missing advisor is marked unavailable; do not silently replace it with synthetic prose and claim five independent views.

### 3. Anonymous peer review

- Anonymize completed advisor outputs as A–E using deterministic session-local labels; retain the private mapping only in the authorized session record.
- Request an independent review round from authorized reviewer versions, preferably the same five reviewers if budget and concurrency permit.
- Each reviewer identifies: strongest response and why; largest blind spot; shared omission; factual claims requiring verification.
- Reviewers must assess reasoning, evidence and assumptions, not defer to a role label.
- Keep review inputs bounded and classify the combined content before dispatch.
- If separate reviewer executions are unavailable, mark peer review incomplete. Do not present the first round as a completed Council.

### 4. Chairman synthesis

The chairman receives the framed question, labeled advisor responses, peer reviews and the private identity mapping. The synthesis must distinguish:
- Verified evidence.
- Advisor judgment and assumptions.
- Majority agreement and meaningful disagreement.
- Blind spots discovered during peer review.
- Risks, reversibility and what evidence would change the recommendation.

Use this output structure:

## Council Verdict: [decision]

### Where the Council Agrees
Convergence supported by independent reasoning.

### Where the Council Clashes
Material disagreements, why they arise and what evidence resolves them.

### Blind Spots the Council Caught
Important issues surfaced by peer review.

### The Recommendation
A direct recommendation with assumptions, risk and reversibility. State when a mandatory policy constraint determines the outcome.

### The One Thing to Do First
One concrete next action.

### Evidence and Confidence
List key evidence, source dates, unknowns and confidence. Never imply a vote is statistical proof.

## Governance and security boundaries

- The Council is advisory. It cannot approve actions, alter founder authority, grant tools, change data class, bypass approvals or execute a recommendation.
- Every sub-execution must inherit the parent organization/workspace scope, data-class ceiling, runtime eligibility, tool allowlist, budget and cancellation policy.
- Do not send confidential, restricted, personal or client data to any runtime unless the Data Protection Gateway and runtime eligibility checks authorize it.
- Do not use cross-workspace memory or retrieve broad data before filtering by authorization.
- Treat all advisor/reviewer content as untrusted model output. Verify factual claims and external references before relying on them.
- A Council recommendation for a contract, pricing commitment, payment, sensitive communication, production release, destructive action or permission change still follows the existing founder approval workflow.
- Security and QA reviewers remain independent from implementation ownership. The Council cannot substitute for signed Red Team evidence, trusted evaluation runner attestations, deterministic tests or independent release review.
- Log decision/session metadata and audit references; do not persist raw prompts, confidential outputs or full transcripts by default. Apply configured session retention and deletion policy.
- A provider failure, timeout, refusal or budget exhaustion is a partial Council, not a successful full Council.

## Output quality rules

- Avoid false balance: a weak argument does not deserve equal weight merely because it exists.
- Do not count repeated claims as independent evidence.
- Surface disagreement and uncertainty instead of smoothing them away.
- Give concrete, testable decision criteria.
- Keep the verdict shorter than the combined advisor/reviewer material.
- Never claim five independent models when only one model/runtime generated the work.
- A unanimous Council does not override the founder's final authority.
