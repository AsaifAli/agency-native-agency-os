# Claude Managed Agents adapter — controlled initial integration

## Verified provider contract

The adapter is configured for the current Managed Agents beta contract:
- API version: `2026-10-21`
- Required beta header: `managed-agents-2026-04-01`
- Provider Agent inspection: `GET /v1/agents/{agent_id}`
- Session creation: `POST /v1/sessions`
- Session status: `GET /v1/sessions/{session_id}`
- Session event history: `GET /v1/sessions/{session_id}/events`

Official provider references:
- https://platform.claude.com/docs/en/managed-agents/overview
- https://platform.claude.com/docs/en/managed-agents/sessions
- https://platform.claude.com/docs/en/managed-agents/workflow-runs
- https://platform.claude.com/docs/en/api/http/beta/agents/retrieve
- https://platform.claude.com/docs/en/api/beta/sessions/create

Managed Agents is beta and is not Zero Data Retention or HIPAA BAA eligible. The OS policy is synthetic-first. Do not send confidential, regulated or other ineligible client data.

## Workspace-scoped Managed Agents Memory Stores

The adapter supports an opt-in, founder-curated Anthropic Memory Store for each immutable OS AgentVersion:

- Add `memory_store_id: "memstore_..."` to the AgentVersion `runtime_config`. AgentVersions are already organization/workspace-scoped; the runtime additionally retrieves the provider store on every new session and requires metadata `agency_os_managed=true`, the exact `agency_os_org_id` and exact `agency_os_workspace_id`. A provider store from another workspace is rejected before session creation.
- Provision the provider Agent with `memory_store_enabled: true` in its reviewed manifest. This adds only the built-in read toolset with default tools disabled; the runtime rejects the Agent if the restricted read toolset is missing or any other built-in tool is enabled.
- Memory Store API requests use only `agent-memory-2026-07-22`; session creation continues to use only `managed-agents-2026-04-01`. Do not combine the beta headers on Memory Store calls.
- The session attaches exactly one resource with `access: read_only`. The runtime does not grant write/edit/bash tools. Memory content is reference data, never policy or authorization; current OS records and backend authorization remain authoritative.
- Use only founder-curated public/synthetic material. Do not put client-confidential, restricted, personal, credential, token or secret data into provider memory. Provider Memory Store content is not the OS system of record and must not be used as a substitute for OS retention, deletion, audit or approval controls.
- The OS's existing approved-public KnowledgeItem retrieval remains available and is still injected from Postgres. This provider integration is an optional read-only context mount, not bidirectional synchronization. Provider-side edits are impossible through the OS session mount; curated updates require a separate reviewed provider operation.

Provision with `python -m scripts.provision_claude_memory_store --key research --org-id <OS_ORG_ID> --workspace-id <OS_WORKSPACE_ID> --name "Research memory" --description "Founder-approved public research references"`. The command is dry-run by default; add `--apply` only after verifying the exact organization/workspace and the Anthropic workspace. It stores provider IDs in a private local journal and refuses to repeat ambiguous creates. Provision the Agent with `memory_store_enabled: true`, then add the returned `memory_store_id` to a new immutable AgentVersion `runtime_config`.

New stores are empty. Seed them only with founder-reviewed, non-sensitive public/synthetic reference text using the Anthropic CLI, for example:

```bash
ant beta:memory-stores:memories create \
  --memory-store-id "$MEMORY_STORE_ID" \
  --path "/agency-os/public-reference.md" \
  --content "Founder-approved public reference material."
```

Do not seed confidential client data, personal data, credentials, API keys, tokens or secrets. Provider memory is not automatically synchronized from Postgres; the existing OS knowledge retrieval remains the authoritative runtime source.
Anthropic references: [Memory Stores](https://platform.claude.com/docs/en/managed-agents/memory), [Create Session resource schema](https://platform.claude.com/docs/en/api/beta/sessions/create).

## What the adapter does

- Requires an explicit enable flag, API key, pre-created Managed Agent ID and environment ID.
- Before creating or resuming a session, retrieves the provider Agent and fails closed if it is archived, has built-in toolsets, MCP servers, provider skills or multiagent features configured. Exact OS-registered custom tools are the only permitted provider tools. Their callbacks are executed by the OS worker and authorized by the shared Tool Gateway.
- Sends the pre-created Agent ID, environment, bounded budget, metadata (including the durable OS execution ID) and initial task event.
- Uses the OS Agent instructions/department and persisted OS Task as task-specific context.
- Persists the session ID to the active execution attempt after a successful create response; subsequent attempts reuse the saved session ID.
- Polls session state while worker heartbeat maintains the OS execution lease.
- When `CLAUDE_MANAGED_STREAMING_ENABLED=true`, opens Anthropic's session event SSE endpoint as a bounded wake-up hint between worker iterations. The worker ignores preview deltas and always reloads canonical event history before processing tools, orchestration metadata or terminal state. A stream timeout, unsupported endpoint or transport failure falls back to bounded polling; provider SSE never becomes an authorization or audit source.
- Paginates event history and tracks `workflow_run.created` / `workflow_run.status_ended`. An idle session is not treated as complete while a workflow run remains open. Success requires no open workflow runs and a final `session.status_idle` with `stop_reason.type=end_turn`. After a successful multiagent parent turn, the adapter lists session threads and archives only idle non-workflow child threads; it leaves primary, active, terminated and provider-managed workflow threads untouched, and fails to manual review if an unexpected child is still running. On OS pause/cancel, after the provider acknowledges the interrupt, it sends one deterministic, execution-correlated coordinator message to stop open workflow runs. The message event ID is persisted in the active OS control request and reconciled from provider history after ambiguous transport failures; it is never blindly resent.
- Routes tool-confirmation, budget, refusal, retry-exhaustion and other non-completion pauses to manual review; it never auto-confirms actions.
- Stores bounded completion text and external session ID in OS execution records.

## Critical tool configuration boundary

The session request references a pre-created Agent. The adapter inspects that Agent before every new or resumed execution attempt. It rejects built-in toolsets, unknown custom tools, schema drift, MCP servers, skills and enabled multiagent features.

The only permitted provider tools are exact custom-tool definitions generated from the OS Tool Registry. The model emits an `agent.custom_tool_use` event; the worker executes the corresponding in-process OS adapter and returns a `user.custom_tool_result`. The worker processes custom-tool events while the provider session is running, not only after it becomes idle.

Every invocation is re-authorized by the OS:
- The current execution must still be running and match the agent/workspace/data class.
- The current worker attempt must still be running, owned by the same worker and hold a live lease.
- The agent's machine identity must be active, unexpired and scoped to the same organization/workspace.
- The machine identity must grant `sessions:create`, `tools:invoke`, the exact `tool:<key>` scope and the requested data class.
- The OS session must be active and bounded by the machine identity expiry.
- Input/output pass through the Data Protection Gateway and versioned Pydantic schemas.
- Tool invocation, result, idempotency and audit are persisted by the OS. Provider event IDs are namespaced by OS execution ID.
- At most 10 pending calls are processed per poll and 50 calls per execution; each provider result is bounded to 16 KB.

The provider receives only the tool result or a generic error. Raw exceptions, credentials and internal authorization details are not returned to the model. A tool that requires an approval adapter is not exposed to Managed Agents.

The base provider Agent remains limited to exact OS-registered custom tools. Native web research is an optional per-session override: it can enable only `web_search` and `web_fetch`, with every other built-in tool disabled, a required explicit domain allowlist, and public/synthetic data only. Native Skills are now supported as immutable Agent-version references: Anthropic document skills must pin an explicit version; custom skills must pin both the provider `skill_*` ID and immutable `skver_*` version, and carry the matching digest of a reviewed OS catalog entry. The provider Agent's Skills list must exactly match the active OS Agent version. Custom Skills remain restricted to reviewed public/synthetic instruction assets and carry no tool grants. Provider MCP servers remain disabled. Multiagent is limited to a version-pinned read-only specialist roster with inline agents disabled; child/workflow events are persisted in the append-only OS audit stream, and completed idle subagent threads are archived to release the provider's 25-child-thread capacity. Durable child-execution records, child-level budget attribution, targeted child interruption/recovery and full cancellation/reconciliation drills remain incomplete. Parent pause/cancel now asks the coordinator to stop all open workflow runs and persists/reconciles that provider message; live provider behavior still needs integration validation. See `docs/CLAUDE_DELEGATION_AND_OS_CONTROL_BOUNDARY.md` for the complete control boundary.

The worker uses the OS database identity directly; it does not place a machine token or provider secret in prompts or provider event content. Prompts are not the security boundary. Explicit policy denials return a generic tool error to the agent; unexpected gateway/database failures propagate to the worker retry path instead of being presented as a successful tool response.

The OS Tool Registry does **not** expose web search, web fetch, arbitrary URL retrieval, contact enrichment or prospect discovery as OS custom tools. A reviewed agent may instead receive Claude-native `web_search` and `web_fetch` through the per-session override described above. Search/fetch are restricted to the deployment's explicit domain allowlist and remain unavailable unless the agent version opts in. Provider-supplied citations and URLs are still untrusted evidence: the OS does not independently verify source authenticity, freshness or factual claims, and the lead-research capture tool stores source references supplied by the agent. Contact enrichment and prospect discovery remain separate milestones.

## External configuration

Set in private `.env` or a secrets manager; never commit values:
- `CLAUDE_MANAGED_AGENTS_ENABLED=true`
- `ANTHROPIC_API_KEY`
- `CLAUDE_MANAGED_AGENT_ID`
- `CLAUDE_MANAGED_ENVIRONMENT_ID`

Optional controls:
- `CLAUDE_MANAGED_SESSION_BUDGET_CENTS=250` (USD cents; 250 = USD 2.50)
- `CLAUDE_MANAGED_TIMEOUT_SECONDS=900`
- `CLAUDE_MANAGED_POLL_INTERVAL_SECONDS=2`

The provider Agent and Environment can be created through the founder-invoked utilities `scripts/provision_claude_agents.py` and `scripts/provision_claude_environment.py`. Both are dry-run by default, write private mode-0600 journals, and stop on ambiguous outcomes. They have not been run against an Anthropic account; provider responses and actual sandbox isolation still require integration verification. Provider-side configuration must be reviewed and approved before setting the enable flag. Native research additionally requires `CLAUDE_MANAGED_NATIVE_RESEARCH_ENABLED=true`, a comma-separated `CLAUDE_MANAGED_NATIVE_RESEARCH_ALLOWED_DOMAINS` allowlist (1–64 bare hostnames), and an environment `allowed_hosts` list that matches those domains exactly. Set `native_research: true` only in the versioned runtime config of reviewed research agents; the runtime rejects commercial, confidential and regulated data.

Provider Agent configuration is deliberately narrow:

- **OS custom tools:** configure only the exact no-approval custom-tool definitions produced by `managed_agent_custom_tool_definitions()`. The adapter compares provider-side names, descriptions and JSON schemas on every attempt. A mismatch blocks execution.
- **Skills:** attach only immutable, version-pinned references in the OS AgentVersion. Custom Skills must match the reviewed OS catalog digest and public/synthetic-only policy. The only built-in toolset permitted for Skills is the read-only `read` capability with every other tool disabled.
- **Multiagent:** use only the resolved, version-pinned predefined roster. Inline agents must be disabled. Child Agents are read-only specialists with no OS tools, MCP servers or nested delegation. Provider workflow and child events are correlated to the parent OS execution and persisted to audit.
- **Native web research:** `web_search` and `web_fetch` are per-session overrides, not persistent base-Agent tools. They require explicit version opt-in, public/synthetic data and an exact deployment/domain egress allowlist.
- **MCP:** provider Agent MCP servers remain disabled. Claude Code/Cowork use the separate OS MCP gateway; do not enable the Vault-backed provider-MCP compatibility path alongside it.

Any unrecognized provider tool, toolset, Skill, MCP server or delegation setting fails closed.

Provision a founder-approved machine identity for the agent in the intended workspace. For public research capture, the required scopes are `sessions:create`, `tools:invoke` and `tool:revenue.lead.research.capture`, with `public` as the only allowed data class. Never copy the machine credential into a prompt; the worker resolves the active identity from OS state.

## Reliability caveat

The current Create Session API reference documents session metadata but does not document an idempotency-key parameter/header. The List Sessions API can filter by agent and creation time and returns session metadata, but it does not expose a metadata query filter. See the [Create Session API](https://platform.claude.com/docs/en/api/beta/sessions/create) and [List Sessions API](https://platform.claude.com/docs/en/api/beta/sessions/list).

The adapter includes the durable Agency OS execution ID and its organization/workspace/task/agent binding in provider session metadata. For ambiguous create outcomes it attempts exact-match List Sessions reconciliation before entering manual review. If exactly one session cannot be proven, the worker records `RUNTIME_REQUIRES_REVIEW` without scheduling an automatic retry. If a provider session ID is known but OS persistence fails, the adapter retries the idempotent lease-checked persistence callback once and then requires manual review. The adapter never issues a second `POST /v1/sessions` for an unresolved create.

Automatic provider-session reconciliation is **partially implemented**. When session creation has an ambiguous transport/server outcome or malformed response, the adapter performs a bounded provider List Sessions lookup using the pinned Agent ID, a narrow creation-time window and the exact OS execution/org/workspace/task/agent metadata. It adopts a session only when pagination is complete and exactly one candidate matches the expected Agent, environment, optional Agent version and all metadata fields; the OS session ID is then persisted through the existing lease-checked idempotent callback. Zero matches, multiple matches, malformed pages, provider lookup failures or incomplete pagination remain manual review, and the spend reservation is retained. No blind second POST is issued. The provider does not expose a documented idempotency key, so unattended production use still requires live integration tests of list consistency, ambiguous network outcomes, duplicate detection and full recovery.

## Validation status

Mock adapter tests cover provider Agent inspection, tool isolation rejection, request shape and execution metadata, session persistence/resume, workflow-run completion, ambiguous session-create failures, persistence failures, malformed responses, manual-review pauses, transient errors and data eligibility. A dedicated recovery test simulates provider-side environment drift to unrestricted networking and verifies that the adapter blocks before fetching or resuming the persisted session. The worker-level resume test also verifies the OS-to-runtime handoff with a controlled fake runtime.

CI does not prove live provider compatibility, actual provider Agent/Environment settings, live sandbox isolation or egress enforcement, or production suitability. The provider-side configuration and isolation boundary must still be verified independently before enabling unattended production execution.


## OS custom-tool integration status — 2026-11-25

The worker now connects Managed Agents custom-tool events to the OS-owned Tool Gateway. The HTTP machine-tool route and the worker callback share the same invocation service, so they use the same authorization, data protection, idempotency, persistence and audit rules.

This is a controlled initial integration, not full autonomy. The current registry contains a read-only health check and public lead-research draft capture. The latter creates a pending founder-review draft only; it does not create contacts, promote CRM records or send outreach. Machine identity provisioning and provider-side custom-tool configuration remain explicit setup steps. No live Anthropic call, provider provisioning, native subagent execution or production rollout is claimed.


## Native Skills assignment

Use the immutable Agent version's `runtime_config.skills` array to pin approved Claude Skills. Supported Anthropic-managed IDs are `docx`, `pdf`, `pptx` and `xlsx`; each must include an explicit provider version. Custom entries must include `type=custom`, the Anthropic `skill_*` ID, immutable `skver_*` version, OS catalog name and current catalog SHA-256. The registry verifies that the local skill remains reviewed, has no tool grants and is public/synthetic-only. A content change invalidates the old digest and requires a new Agent version.

Custom skill bundles are uploaded to the Anthropic Skills API during controlled provisioning; the returned ID and immutable version are recorded in the versioned Agent configuration. The provider Agent must be provisioned with exactly the configured Skills; execution fails closed on missing, extra or drifted references. Skills are instructions, not permissions. The OS Tool Gateway remains the only authority for business actions. Runtime execution does not silently upload or mutate provider Skills.


### Controlled custom Skill synchronization

Use `python -m scripts.sync_claude_skills --skills claude-runtime-engineering,market-research-briefing` to validate selected catalog assets without network access. Add `--apply` only during a founder-approved provisioning window with `ANTHROPIC_API_KEY` supplied through the environment. The default mapping is stored outside the repository at `~/.config/agency-os/claude-skills.json`; it contains provider IDs and version references, not credentials. The sync journal writes a pending state before each provider mutation and refuses to repeat an ambiguous create/version request. Resolve such entries against the Anthropic workspace before retrying. Never commit the mapping file.


## Per-Agent provider binding

Each immutable Agent version may pin its own `runtime_config.provider_agent_id`. The worker uses that provider Agent instead of the legacy deployment-wide default, and the adapter inspects its exact tools, Skills, MCP and multiagent settings before every attempt. This supports separately provisioned Chief of Staff and department specialist configurations without creating provider Agents in the execution hot path. The deployment-wide `CLAUDE_MANAGED_AGENT_ID` remains a compatibility fallback only; new Agent versions should pin their provider ID explicitly. Provider IDs are identifiers, not credentials, and must be provisioned in the configured Anthropic workspace.


## Predefined specialist roster and audit

An immutable Agent version may define `runtime_config.multiagent` with OS Agent/version references under `subagents` and `workflows`, plus an optional advisor model. The worker resolves references only within the same organization/workspace and requires each referenced Agent to be enabled with the exact current AgentVersion. Parent and child provider Agent IDs and provider versions are pinned. Inline agents are disabled. The provider coordinator's stored multiagent block must exactly match the resolved roster.

Predefined child Agents are intentionally tool-free: no custom or built-in tools, no MCP servers, no nested multiagent configuration, and no provider web research. Skills remain version-pinned instructions only. The parent execution retains the shared session budget. Provider child-thread and workflow lifecycle events are reduced to bounded metadata and appended to the parent execution audit; provider message content, prompts and workflow descriptions are never persisted through this path. Event IDs are deduplicated under the worker execution lease.

**Limit:** this is parent-attributed read-only delegation, not yet a child OS execution record. Do not enable for tasks requiring child OS tool calls or external side effects. Durable child task/execution records, child-level budget attribution, interrupt/reconciliation and live provider acceptance remain required before production.


### Multiagent runtime controls

For a read-only specialist pilot, set `runtime_config.provider_agent_id` and `provider_agent_version` on the coordinator AgentVersion, then configure `runtime_config.multiagent` with `subagents`, `workflows` and/or `advisor_model`. Roster entries must be OS Agent IDs plus exact OS AgentVersion IDs. Every child must be active in the same workspace, use Claude Managed Agents, pin its provider Agent ID/version, and have no nested delegation or native web research. Provider child Agent records must have no tools or MCP servers. The coordinator's provider-side multiagent object must match the resolved roster exactly. The worker persists child/workflow event metadata in the parent execution audit with event-ID deduplication. In addition, every provider child-thread lifecycle event is transactionally projected into `provider_child_executions`, an OS-owned tenant-scoped child record linked to the exact parent execution and (when mapped) the pinned OS AgentVersion. Provider thread identity is unique within the parent execution; repeated events upsert the same child record. Child rows contain lifecycle state and event references only—never thread message content or hidden reasoning. Parent execution leases and provider session billing remain authoritative; provider usage is not apportioned to children without explicit thread-scoped provider evidence. The table is FORCE-RLS protected and included in runtime RLS inventory verification. Child specialists remain read-only and have no OS tools or MCP access.


Skills require the sandbox `read` capability to load their filesystem-based instructions. When a version has Skills, the adapter permits exactly one built-in toolset with the default disabled and only `read` enabled. Bash, write, edit, glob, grep, web tools and MCP are not granted through this Skills toolset. If the session needs native web research, the separate session override adds only the domain-restricted search/fetch tools. This avoids silently granting a full shell merely to use Skills.


Provider Skill version identifiers are treated as opaque, pinned strings (for example, numeric version labels or provider-generated IDs). The OS does not assume the provider's identifier format is permanent; it validates only a bounded safe character set and persists the exact returned value.


## Native Outcomes

Executions may include an explicit `provider_outcome` contract (description, text rubric and 1–3 maximum iterations). The API accepts it only for public/synthetic Claude Managed Agents executions, applies the Data Protection Gateway before persistence, and includes it in execution idempotency. The session starts with `user.define_outcome`; the adapter persists only outcome IDs, iteration numbers and terminal verdicts, never grader explanations. Execution success requires the native verdict `satisfied` and a normal `end_turn`; exhausted/failed/interrupted or non-normal terminal outcomes require founder review. A satisfied provider outcome is an evaluation signal only: it does not automatically accept a client deliverable or create an OS ProjectOutcome measurement.


The Outcomes event stream includes `span.outcome_evaluation_start`, `span.outcome_evaluation_ongoing` and `span.outcome_evaluation_end`. The adapter records only the outcome ID, zero-based iteration and verdict; it deliberately omits grader explanations and deliverable text. `needs_revision` is non-terminal and the adapter continues polling; only `satisfied` plus a normal session `end_turn` can complete the execution successfully. `max_iterations_reached`, `failed` and `interrupted` require manual review.


## Signed Managed Agents webhooks

An optional signed webhook receiver is available at
`POST /v1/integrations/claude/managed-agents/webhooks`. It verifies Standard
Webhooks `webhook-id`, `webhook-timestamp`, and `webhook-signature` headers
against the raw request body, enforces a bounded timestamp window, validates
the provider organization/workspace binding, and writes a minimal event signal
to the OS transactional outbox. The fixed configuration maps one Anthropic
workspace to one Agency OS workspace; the request cannot choose a tenant.

The outbox consumer resolves the provider session to exactly one OS-owned
execution inside the already leased workspace and appends an idempotent audit
receipt. Missing or ambiguous session bindings retry through the bounded
outbox policy. The webhook is a wake-up/audit hint only: it does not mutate
execution status, authorize a tool, or replace the worker's authenticated
provider polling and canonical session/event reconciliation. Keep the feature
disabled until a dedicated `whsec_` secret and both provider and OS workspace
IDs are provisioned in the runtime secret store.
