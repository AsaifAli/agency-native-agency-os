# Anthropic native capabilities and Claude Code plugins

**Decision:** Use Anthropic-managed capabilities wherever they replace custom orchestration without weakening Agency OS control. Claude Code plugins are developer-workbench extensions; they are not Managed Agents plugins and are not installed into the Agency OS runtime.

## 1. What is enabled in this repository

The project-level `.claude/settings.json` registers only the two official Anthropic GitHub marketplaces and enables a small, purpose-selected set of plugins:

| Marketplace | Enabled plugin | Purpose |
|---|---|---|
| `claude-plugins-official` | `agent-sdk-dev` | Claude Agent SDK engineering guidance |
| `claude-plugins-official` | `feature-dev` | Structured codebase exploration and feature implementation |
| `claude-plugins-official` | `frontend-design` | High-quality frontend design and implementation |
| `claude-plugins-official` | `security-guidance` (opt-in; disabled by default) | Security-focused edit and diff review after explicit data-egress review |
| `anthropic-agent-skills` | `document-skills` | Official Excel, Word, PowerPoint and PDF skills |
| `anthropic-agent-skills` | `claude-api` | Claude API, Managed Agents and SDK documentation |

Both official marketplaces are pinned to reviewed Git commit SHAs and auto-update is disabled, so upstream changes do not silently alter the engineering workbench. Update those pins only through a reviewed change. Project settings register/enable plugins but do not install them automatically. `security-guidance` is deliberately disabled by default: its Stop/commit hooks transmit diffs and related source files to a model endpoint. Enable it only after approving that code-egress path and its credential configuration. On a trusted project checkout, install once:

```bash
claude plugin marketplace add anthropics/claude-plugins-official
claude plugin install agent-sdk-dev@claude-plugins-official --scope project
claude plugin install feature-dev@claude-plugins-official --scope project
claude plugin install frontend-design@claude-plugins-official --scope project
 # Optional only after reviewing the plugin's code-egress behavior:
# claude plugin install security-guidance@claude-plugins-official --scope project

claude plugin marketplace add anthropics/skills
claude plugin install document-skills@anthropic-agent-skills --scope project
claude plugin install claude-api@anthropic-agent-skills --scope project
```

Claude Code must be installed and the repository must be trusted before project plugins load. If a plugin is enabled in project settings but absent from the local plugin cache, install it using the commands above. Do not install plugins that add external MCP servers or credentials without a separate integration/security review.

### Deliberately not enabled

- `code-review` and `pr-review-toolkit`: PR-oriented workflows are not the current main-branch operating model.
- `commit-commands`: includes PR-oriented automation; commits and pushes remain explicitly controlled.
- `plugin-dev`: no current requirement to build custom Claude Code plugins.
- `example-skills`: broad demo collection; select and review individual skills instead of enabling the entire set.
- Third-party integrations (Slack, cloud, CRM, ticketing, etc.): do not add a second authorization path beside the OS Tool Gateway.

## 2. Official Anthropic Agent Skills for Managed Agents

Managed Agents uses its own `skills` array, not the Claude Code plugin system. The OS runtime validator already permits Anthropic's four prebuilt document skills:

| Skill ID | Use when | Recommended roles |
|---|---|---|
| `docx` | Draft/edit structured Word documents | Solutions, proposals, delivery, client success |
| `pdf` | Extract, analyze or create PDFs | Research, legal/risk review, delivery, QA |
| `pptx` | Create/edit slide decks | Chief of Staff, solutions, sales, marketing |
| `xlsx` | Analyze/create workbooks | Research, finance, sales operations, delivery analytics |

Attach only the skill(s) required by the task to the immutable OS AgentVersion `runtime_config.skills`:

```json
{
  "skills": [
    {"type": "anthropic", "skill_id": "docx", "version": "latest"},
    {"type": "anthropic", "skill_id": "pdf", "version": "latest"}
  ]
}
```

The Managed Agents provisioning adapter validates and forwards these references and adds only its restricted read toolset. The provider's document skills are already available in the workspace; they do not need custom skill uploads. Prefer the smallest relevant skill set because attached skills add startup/context overhead. The OS AgentVersion remains the source of truth for the chosen skill set.

Custom OS skills remain version-pinned to a reviewed catalog digest. The MCP Skills endpoint publishes only the enabled, reviewed catalog entries. A skill supplies instructions and resources; it never grants tools, workspace access, consent or approval.

## 3. Subagents and orchestration — actual implementation status

**Implemented foundation (code present):**
- A Managed Agents coordinator can be configured with a version-pinned roster of OS Agents and immutable AgentVersions.
- The resolver restricts roster members to active agents in the same organization/workspace, prevents self-reference and requires Claude provider Agent ID/version pins.
- Provider multiagent configuration supports native subagent threads, dynamic workflow rosters and an advisor model.
- Inline agents and nested delegation are disabled; predefined child agents are validated as read-only specialists with no MCP servers or OS tools.
- Provider thread/workflow/outcome lifecycle events are validated, deduplicated and appended to the parent execution's audit metadata.
- Parent interruption includes workflow stop handling; completed idle non-workflow child threads are archived.
- Provider session budgets and native Outcomes are integrated into the Managed Agents execution path.

**Not yet complete / not production-ready:**
- Provider child threads do not yet have full first-class OS child-task/execution records with independent leases, attempts, deadlines, budget attribution and result artifacts.
- Targeted child interruption, child failure recovery and complete orphan reconciliation still need end-to-end tests.
- Live SSE event-delta streaming and signed provider webhooks are not integrated; current execution uses bounded event polling.
- Dynamic workflows/subagents must remain read-only until child execution records and cancellation/reconciliation are complete. Provider child threads share a session sandbox/filesystem; separate thread context is not a tenant or security boundary.
- Live Anthropic account provisioning and a real synthetic-data smoke test are external validation steps.

Do not treat a coordinator, roster entry, Markdown profile or provider thread as an OS workforce identity or child execution. The OS must persist the task/delegation graph and enforce authorization. The current read-only provider delegation pilot is not permission to let subagents perform side effects.

### Private business workflow tool integration

The OS Tool Gateway now exposes two first-party Managed Agents custom tools: business.workflow.context.read and business.workflow.draft.save. They support front-desk lead response, meeting-to-proposal preparation and receivables follow-up. The tools are commercial-data-only, require founder-provisioned machine scopes and explicit workforce capability grants, and create only founder-reviewable drafts. They do not send messages, approve proposals, set pricing, issue invoices or reconcile payments. See docs/PRIVATE_BUSINESS_WORKFLOWS.md for the tool contract and operator activation gates. This is code integration only; no live Anthropic account, Managed Agent or production provider smoke test is claimed.

## 4. Additional native capabilities: adoption decisions

| Anthropic capability | Decision | Reason / gate |
|---|---|---|
| Built-in web search/fetch | Use when explicitly enabled for public/synthetic research with domain restrictions | Already supported behind per-agent opt-in and allowed-domain policy |
| Native subagents / session threads | Use for independent, read-only specialist work | Roster and provider configuration exist; child execution lifecycle still incomplete |
| Dynamic workflows | Use only for bounded read-only multi-phase work | Native workflow events are audited; child-level accounting/recovery remains a gap |
| Advisor | Use selectively for high-impact reasoning | Configurable in native multiagent roster; budget it explicitly |
| Native Outcomes | Use where a measurable rubric is useful | Outcome definition, evaluation events and bounded iteration are integrated |
| Session budgets | Keep mandatory | OS reserves budget and provider session receives a hard cap |
| Vaults | Use for narrowly scoped external MCP credentials | Keep secrets out of prompts; credential and tool scopes must match OS grants |
| SSE event deltas | Next native integration | Replaces polling for live progress; deltas are provisional UI signals, not durable audit events |
| Webhooks | Next native integration | Signed notifications should wake workers; fetch canonical provider events and deduplicate before state changes |
| Memory Stores | Opt-in read-only integration implemented | Immutable workspace-scoped AgentVersion may pin a provider store; runtime verifies exact OS org/workspace metadata, requires the restricted read toolset, and attaches only `read_only`. Postgres KnowledgeItems remain authoritative; provider-side sync, retention/deletion reconciliation and live-provider acceptance remain separate gates |
| Dreams | Defer | Research-preview capability; memory promotion requires evaluation and founder-governed review |
| GitHub repository mounts | Defer by default | A mounted repo expands the provider sandbox's read scope and may bypass OS-scoped repository authorization |
| File uploads/resources | Use OS artifact gateway first | Need scoped artifact IDs, malware/type checks, retention and cleanup before provider mounts |
| Scheduled deployments | Do not duplicate | OS scheduler owns recurring tasks, approvals and audit |
| Self-hosted sandboxes/workers | Evaluate after worker isolation is proven | Native worker lifecycle must be reconciled with OS leases, sandboxing and cancellation |
| Permission policies | Use as defense in depth | OS Tool Gateway remains authoritative; provider policies cannot replace backend authorization |

## 5. Native feature integration rules

1. Keep Managed Agents behind the provider adapter and pin the beta/API contract.
2. Persist OS execution, spend reservation, data class, workspace, agent version and approval context before provider calls.
3. Treat provider events as at-least-once and potentially out of order. Deduplicate by provider event ID; reconcile from canonical provider history.
4. Treat event deltas as ephemeral progress only. Persist final messages, tool outcomes, usage and artifact references in OS records.
5. Verify webhook HMAC/signature and timestamp/replay window before accepting a wake-up. A webhook is a notification, not an instruction or authorization grant.
6. Use the OS Tool Gateway for every OS read/write. Never give a Claude plugin or MCP connector direct database credentials.
7. Keep sensitive actions, commitments, pricing, contracts, payments, production releases, permission changes and deletion behind OS approval gates.
8. Managed Agents remains beta and is not ZDR/HIPAA eligible. Do not send confidential, regulated or client-restricted data unless runtime eligibility and client authorization are explicitly established.

## 6. Official references reviewed

- Managed Agents overview: https://platform.claude.com/docs/en/managed-agents/overview
- Multiagent orchestration: https://platform.claude.com/docs/en/managed-agents/multiagent-orchestration
- Events and streaming: https://platform.claude.com/docs/en/managed-agents/events-and-streaming
- Outcomes: https://platform.claude.com/docs/en/managed-agents/outcomes
- Permission policies: https://platform.claude.com/docs/en/managed-agents/permission-policies
- Skills for Managed Agents: https://platform.claude.com/docs/en/managed-agents/skills
- Agent Skills API quickstart: https://platform.claude.com/docs/en/agents-and-tools/agent-skills/quickstart
- Anthropic Skills repository: https://github.com/anthropics/skills
- Anthropic Claude Code plugins: https://github.com/anthropics/claude-plugins-official
- Managed Agents cookbooks: https://github.com/anthropics/claude-cookbooks/tree/main/managed_agents
