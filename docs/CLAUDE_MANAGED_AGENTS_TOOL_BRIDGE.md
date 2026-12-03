# Claude Managed Agents — OS Tool Bridge Design

**Status:** The native Managed Agents custom-tool callback path, exact OS Tool Registry checks and worker-side authorization are implemented in code; live Anthropic activation and end-to-end provider acceptance remain unverified. The generic Agency OS MCP transport is implemented for founder-provisioned Code/Cowork service identities and can also serve execution-bound OS agents when explicitly configured. Provider Vault-backed MCP remains separately disabled until its end-to-end lifecycle is verified.

## 1. Objective

Connect Claude Managed Agents to the Agency OS through application-executed custom tools. Claude may request a registered tool; the OS worker validates and executes it using OS-owned identity, workspace scope, data eligibility, workforce capability grants, approvals, budgets, persistence and audit. An MCP connector remains a future alternative if direct provider-to-OS connectivity becomes necessary.

This is an internal operating capability, not a public SaaS integration.

## 2. Current baseline

The current main branch contains:

- Founder-issued machine identities with digest-only long-lived credentials, workspace scope and explicit scopes/data-class grants.
- Bounded machine sessions and worker-driven expiry.
- A code-owned, versioned Tool Registry and REST Tool Gateway.
- DPG-protected tool inputs/outputs, idempotent invocation records and success audit.
- Only two registered tools: `system.health.read` and `revenue.lead.research.capture`.
- A Claude Managed Agents adapter that permits exact OS-registered custom tools, version-pinned reviewed Skills with a read-only sandbox tool, optional domain-restricted native research, and a pinned read-only predefined specialist roster with audit event persistence. Provider MCP remains disabled.

The generic REST/MCP gateway is a separate transport and is not required for Managed Agents custom-tool callbacks. The first custom-tool path does not require a public MCP endpoint or per-session Vault credential. Provider MCP remains deferred unless a concrete use case justifies its additional credential and lifecycle complexity.

## 3. Trust boundaries

1. **Claude is an untrusted execution runtime.** Prompt instructions are not authorization.
2. **The OS worker custom-tool handler is a narrow adapter.** It exposes only tools registered and enabled by OS policy; it never exposes SQL, ORM models, arbitrary HTTP, shell, filesystem, or provider credentials.
3. **Every tool call is re-authorized.** Check active machine identity, exact session, workspace, data class, tool scope, tool version, action policy, budget and approval state on every invocation.
4. **The custom-tool path sends no OS bearer credential to the provider.** The worker handles tool events and authorizes each call against the persisted OS execution, machine identity, session and capability grants. If a future MCP connector is selected, it must use a session-bound token—not the machine identity's reusable credential—and persist only its digest.
5. **Provider-side tools remain least-privilege.** Skills may use only the read-only sandbox tool; native web search/fetch require the explicit per-session domain allowlist; predefined child agents are tool-free and cannot access MCP. Bash, write, edit and arbitrary filesystem access remain disabled.
6. **All business state remains OS-owned.** The provider's session history is not the system of record for tasks, CRM, approvals, costs or audit.

## 4. Proposed components and contracts

### 4.1 Optional future MCP connector credential (deferred)

Add an OS-owned credential record linked by composite foreign key to one `AgentSession` and its `MachineIdentity` scope. Store:

- Credential ID, org ID, workspace ID, machine identity ID and session ID.
- SHA-256 token digest and non-secret display prefix.
- Created/expiry/revocation timestamps and credential version.

Issue a high-entropy, single-session token only after the OS session is persisted. The token must expire no later than the session or machine identity and be invalidated on session close, cancel, expiry, identity revocation or administrative revoke. Never store plaintext token.

The MCP request's bearer token determines the machine identity and exact session. The model must not supply or override the session ID as a tool argument.

### 4.2 Managed Agents custom-tool callback (preferred first path)

Do not expose a new public MCP endpoint for the first integration. Configure only exact OS-registered Managed Agents custom tool definitions on the provider Agent. The OS worker polls provider events, recognizes `agent.custom_tool_use`, executes the callback in-process through the shared OS Tool Gateway service, persists invocation and audit, then posts the matching `user.custom_tool_result`.

For every event, the worker must revalidate the active execution lease, attempt, machine identity, session, workspace, data class, WorkforceCapability grant, tool scope, action policy, budget and approval state. The provider event is untrusted input, not authorization. Bound pending/total calls, event pagination, result bytes, polling and execution duration. Unknown events, schema drift, stale leases, revoked identities, expired sessions and policy denials fail closed. Provider/network calls remain outside database transactions; return success to Claude only after durable invocation persistence.

### 4.3 Tool exposure

The custom tool definitions configured on the provider Agent are a static, versioned allowlist. Runtime authorization is the intersection of:

- Code-registered tools.
- The machine identity's explicit `tools:invoke` and `tool:<key>` scopes.
- The active session data class.
- The agent's OS capability grants and runtime policy.
- The current tool version and enabled state.

The provider receives only safe names, descriptions and JSON input schemas. Every `agent.custom_tool_use` event repeats authorization and DPG checks in the worker. A tool omitted from the runtime allowlist is rejected even if the provider emits it.

Initial rollout must expose only:
- `system.health.read` for a read-only smoke test.
- `revenue.lead.research.capture` for public-data research drafts, with its existing strict schema and founder-review boundary.

Do not expose CRM promotion, contacts, outreach dispatch, pricing, contracts, payments, production deployment, destructive operations or permission changes through this first bridge.

### 4.4 Idempotency and durable invocation

Reuse the OS Tool Registry and invocation service rather than creating a second execution path. Custom tool callbacks must create the same durable invocation and audit records as REST calls.

For the initial draft-capture tool, define a deterministic idempotency strategy that survives provider retries and does not collapse distinct intentional drafts. Same key plus same canonical sanitized request replays the stored result; same key plus a different request is a conflict. In-flight duplicates must not execute concurrently. Do not infer exactly-once delivery from MCP request IDs.

Keep external provider/network calls outside database transactions. The tool bridge itself must not perform external side effects.

### 4.5 Claude Managed Agents configuration (custom tools)

The saved Agent declares only exact `type: custom` tools with names, descriptions and JSON input schemas generated from the OS Tool Registry. The adapter verifies the provider Agent's actual custom tool definitions against the current registry on every execution and resume; schema drift, duplicate names, built-in toolsets, MCP servers, skills and provider multiagent features remain disabled.

The adapter must not create a new provider Agent on every execution. Maintain a versioned, OS-controlled provider Agent configuration and verify its actual tools/configuration before use. Do not silently accept drift in provider-side configuration.

The OS worker handles each custom tool event and returns a bounded, sanitized result. No OS machine credential or session bearer is included in the provider Agent definition, session prompt or event payload. The worker's Anthropic API credential remains a restricted runtime secret and is never exposed to the model. Vault credential lifecycle is not required for this custom-tool path; it remains mandatory only if the MCP connector is later adopted.

### 4.6 Runtime lifecycle

Required sequence:

1. Claim the OS execution and persist an active `AgentSession` with exact identity, workspace, purpose, data class and expiry.
2. Create/resume the Managed Agent session with the approved budget and persist provider session ID before polling or event processing.
3. Verify the provider Agent's custom tool allowlist and schema/version against the OS registry.
4. On each `agent.custom_tool_use`, revalidate the execution lease, attempt, identity, session, workspace, data class, workforce capability and tool authorization.
5. Apply DPG, validate the exact schema, execute only the registered in-process adapter and persist invocation/result/audit.
6. Post the matching `user.custom_tool_result` only after durable OS success; return generic policy errors without leaking internal details.
7. Reconcile provider session status and all tool invocations before marking the OS execution complete.
8. On worker crash or unknown provider result, recover by persisted provider event/session IDs and idempotency records; do not blindly create a replacement session or repeat a write.

A timeout or lost response is an unknown outcome until reconciled. Provider session completion alone does not prove that every OS tool invocation was persisted successfully.

## 5. Approval, budget and data policy

- The custom-tool bridge cannot approve actions. Founder approval remains an OS-owned, single-use authorization consumed atomically with the protected action.
- Tool risk levels and approval metadata are enforced by the OS gateway, not trusted from provider tool descriptions.
- Per-session and per-tool budgets must be checked before invocation and recorded with actual usage where measurable.
- The first integration remains public/synthetic-only. Commercial data requires client authorization and runtime eligibility. Confidential and regulated data remain ineligible for Managed Agents under the current product restrictions.
- Agent-generated source content and tool arguments are untrusted. Apply DPG before validation and persistence, and sanitize provider output before returning it to the runtime.
- No secrets, full credentials, raw client payloads or unnecessary PII in logs, audit metadata or prompts.

## 6. Failure handling and observability

Persist and monitor:
- OS execution ID, machine identity ID, OS session ID, provider session ID, provider vault/credential references, correlation ID and tool invocation IDs.
- Provider status, custom-tool event/result errors, tool error code, attempt count, elapsed time, budget/cost and cleanup state.
- Retry classification, lease/heartbeat, cancellation, dead-letter and reconciliation outcome.

Use bounded retries with backoff for transient failures only. Authentication, policy, schema and data-protection failures are non-retryable until corrected. A provider session with unresolved custom-tool events or missing tool results must not be marked successful merely because its text turn reached `end_turn`.

## 7. Required tests before enabling

### Unit and contract tests
- Wrong identity, workspace, session, data class, scope, tool version or disabled tool is rejected.
- Provider custom tool definitions match the versioned OS registry exactly; unknown and hidden tool calls are denied.
- DPG blocks secrets and redacts PII before schema validation/persistence.
- Invalid schemas, oversized inputs/outputs and malicious/untrusted tool results fail closed.
- Idempotent replay, same-key/different-payload conflict and concurrent duplicate calls.
- Custom-tool callback errors never reveal provider secrets, SQL or internal exception strings.

### Integration and recovery tests
- Managed Agent custom-tool events are dispatched only through the OS worker callback; results are posted only after durable invocation persistence.
- Provider session errors, missing tool results and incomplete event histories block success.
- Tool invocation persists before success is returned to Claude.
- Session expiry/revocation invalidates custom-tool calls immediately.
- Worker crash after provider session creation, tool execution and provider completion is reconciled without duplicate writes.
- Duplicate provider events after retry or OS session renewal replay the original durable result without executing a second write.
- Cross-workspace isolation across custom-tool calls, API routes, sessions and invocation records.
- PostgreSQL 16 migration/locking tests, not SQLite-only evidence.

### Release gate
Do not enable custom tools for Managed Agents until the above tests pass, the provider Agent definition is reviewed/version-pinned, capability checks are enforced by backend code, retry/replay behavior is proven, and a founder-approved synthetic pilot is completed. Keep the current no-provider-tools behavior until then.

## 8. Implementation sequence

1. Refactor the current REST Tool Gateway into one shared invocation service without changing its behavior.
2. Add execution/session-bound custom-tool dispatch in the worker, including lease checks and durable provider-event idempotency.
3. Enforce WorkforceCapability grants, machine identity scopes, action policy, data class and budget before dispatch.
4. Add exact provider Agent custom-tool configuration and schema-drift checks.
5. Add tests for denial, workspace isolation, revocation, expired lease/session, duplicate events, retry after session renewal, provider errors and crash recovery.
6. Run PostgreSQL 16 migration/integration tests and a synthetic end-to-end pilot.
7. Enable only the first two low-risk tools after founder review; expand capabilities one tool at a time.
8. Adopt an MCP connector only if a concrete use case requires provider-side connectivity; implement its deferred session-token/vault lifecycle separately.

## 9. References

- [Claude Managed Agents tools and custom-tool event flow](https://platform.claude.com/docs/en/managed-agents/tools)\n- [Claude Managed Agents MCP connector](https://platform.claude.com/docs/en/managed-agents/mcp-connector)
- [Claude Managed Agents vaults](https://platform.claude.com/docs/en/managed-agents/vaults)
- [Create a vault credential API](https://platform.claude.com/docs/en/api/http/beta/vaults/credentials/create)
- [Claude Managed Agents overview and data handling](https://platform.claude.com/docs/en/managed-agents/overview)

**Important:** Managed Agents is beta and is not eligible for Zero Data Retention or HIPAA BAA under the current documentation. Do not claim compliance or use ineligible data classes.


## Architecture decision review — 2026-11-25

**Decision: use Managed Agents custom tools through the OS worker as the first integration; defer a provider-facing MCP endpoint.**

Anthropic documents custom tools as application-executed calls: the agent emits `agent.custom_tool_use`, the session pauses, the application executes the tool and posts `user.custom_tool_result`. This matches the Agency OS worker model and avoids exposing a public MCP endpoint or issuing a provider-held OS session bearer credential for the first pilot.

The unmerged `feature/managed-agent-os-tool-execution` branch is a useful implementation reference, not merge-ready code. Source review found that it has execution-bound callbacks, machine-session persistence, event idempotency and focused tests, but it still needs:
- Explicit linkage from each tool call to an enabled WorkforceCapability for the exact Agent/member/workspace; machine identity scopes alone are not a substitute for the workforce grant.
- Retry recovery that can replay a committed invocation result if the provider event is re-delivered after the original OS session expired or was renewed.
- Integration against current main without reverting the current DPG, REST Tool Gateway, worker lifecycle, authorization and checklist work.
- Fresh focused tests, PostgreSQL 16 migration/locking verification and a synthetic end-to-end run.

The implementation is present on main, but live Anthropic provider activation has not been performed. MCP remains a valid future option when direct provider-to-OS connectivity is genuinely needed; if adopted, the session-bound token and Vault requirements above remain mandatory.


## Claude-side MCP boundary

The generic Streamable HTTP MCP transport is implemented as a thin integration adapter, not a standalone core OS service or alternative authorization plane. It forwards calls to the authenticated OS Tool Gateway. The OS rechecks service machine scopes or, for agent identities, the exact workforce capability grant; it also enforces session, workspace, data-class, DPG, idempotency and audit policy. The adapter owns only protocol translation and connection lifecycle. The OS remains authoritative for executions, results, business records, approvals and audit. Native Managed Agents custom-tool event callbacks remain a distinct transport and do not imply that provider-side MCP/Vault integration must be enabled.


## Shared client integration note

The provider-specific Managed Agents worker callback remains the preferred autonomous execution path and is not enabled merely by adding the generic MCP transport. Claude Code and Cowork use the shared, founder-provisioned Agency OS integration boundary described in [Agent Integration Contract](AGENT_INTEGRATION_CONTRACT.md). The generic MCP transport does not replace Managed Agents execution leases, provider event reconciliation or worker-owned execution state.
