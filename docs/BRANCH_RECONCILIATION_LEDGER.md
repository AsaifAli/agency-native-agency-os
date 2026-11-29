# Branch Reconciliation Ledger

**Repository:** `AsaifAli/agency-native-agency-os`  
**Target:** `main` only  
**Audit date:** 2026-11-29  
**Audited main commit:** `df73e7c0eebbca1bcb1c59a0ad46cfacfa5955a6`

## Reconciliation rule

A branch is not merged merely because it has commits not reachable from `main`. These branches diverged from older snapshots (some are more than 1,800 commits behind). A wholesale merge can reintroduce obsolete modules, duplicate Alembic revisions, weaken tenant controls, or overwrite later fixes. Reconciliation therefore means checking each branch's unique files and behavior against current `main`, retaining the newer implementation, and porting only a verified missing capability.

No branch was created for this audit. No branch was deleted or force-updated. There were no open PRs at the time of this audit.

## Branch inventory and disposition

| Branch | Reconciliation result | Evidence / action |
|---|---|---|
| `docs/post-merge-readiness-2026-11-25` | Reconciled | Its implementation status, README, scope/acceptance, integration map, website intake, and workforce authority documents all exist on `main`. |
| `feat/agency-learning-cowork-hybrid` | Already contained | No branch-only commits relative to the merge base; current workforce and learning implementation is on `main`. |
| `feature/agency-knowledge-foundations` | Superseded/integrated | Private Operations models, routes, UI, migration `a7b2c9d4e1f6`, and tests exist on `main`; do not merge its older snapshots. |
| `feature/agency-os-chief-of-staff-orchestration` | Superseded/integrated | Workforce/orchestration code and migration `4d9e7a1c6b30` exist on `main`. |
| `feature/agency-os-v5-stabilization` | Superseded/integrated | Its workforce, runtime, intake, and security-skill paths exist on `main`; current versions are newer. |
| `feature/channel-specific-call-consent` | Integrated | Consent fields, constraints, migration `f9c2a6d8e410`, route enforcement, and telephony tests exist on `main`; main's migration is more retry-safe. |
| `feature/claude-chief-of-staff-plan-drafts` | Superseded/integrated | Plan-draft and orchestration code, migration `a7c2d59e481b`, and tests exist on `main`. |
| `feature/contracts-client-onboarding` | Integrated | Service catalogue, contract register, client onboarding migrations and operations UI/API exist on `main`. |
| `feature/engagement-models-agentic-workflows` | Integrated | Proposal engagement, research/outreach draft and retainer migrations plus related APIs/UI exist on `main`. |
| `feature/founder-lead-pipeline` | Already identical | Its `frontend/app/leads/page.tsx` blob SHA matches `main` exactly. |
| `feature/managed-agent-custom-tools` | Superseded/integrated | Current machine identity, data protection, tool gateway, runtime and worker tool execution paths are on `main`; retain current versions rather than old file snapshots. |
| `feature/managed-agents-mcp-bridge` | Superseded by newer implementation | Main has the newer MCP server, session credentials, service-session binding, provider lifecycle migration `r4b8d2f6a103`, and dedicated MCP/credential tests. The branch's older read-only transport and migration `r8f4c2a1d7e6` must not be merged. |
| `feature/outbound-communications-foundation` | Integrated | Outbound communication model/API/UI, migration `h7f3a5c9d2e6`, and tests exist on `main`. |
| `feature/outreach-tenant-integrity` | Integrated | Tenant-integrity migration `m3f9c2a7e514`, data protection and PostgreSQL tests exist on `main`. |
| `feature/private-ai-ops` | Already contained | No branch-only commits relative to the merge base; Private Operations is on `main`. |
| `feature/proposal-catalogue-snapshot` | Integrated/superseded | Proposal and service catalogue paths are on `main`; do not reintroduce the branch's old operations model/routes. |
| `feature/revenue-research-review-ui` | Integrated/superseded | Research draft UI and supporting documentation exist on `main`. |
| `feature/revenue-research-tool` | Integrated | Lead research drafts, machine-identity/tool gateway integration, migration `p6d8e2a4f913`, and current UI/API exist on `main`. |
| `feature/telephony-outbound-approval` | Integrated with a safer mainline implementation | Main now requires `telephony.outbound_call` founder approval bound to the exact call/workspace/payload, enforces a 15-minute decision-age limit, consumes approval atomically with queue status/audit/outbox writes, and rechecks channel consent, destination match and lead suppression under row locks. Recording consent now has an auditable evidence route; transcript ingestion and retrieval require current evidence-backed consent. Dedicated tests are committed; latest backend CI is still pending/failing on migration-graph work. No live voice-provider or conversational voice-agent adapter is implemented. Do not merge the branch’s unused schema/migration. |
| `feature/tenant-dpg-hardening-rebased` | Integrated | Outreach tenant integrity and DPG hardening migrations/tests exist on `main`; current implementations are newer. |
| `hardening/agent-tool-discovery-grants` | Superseded by stronger tests | Main has workforce-capability-gated tool discovery and tests for hidden tools when the approval adapter is unavailable, plus later machine/session controls. |
| `hardening/tool-session-call-limits` | Superseded by stronger tests | Main has the machine-scope allowlist/default-limit/idempotent replay test and more comprehensive session/MCP coverage. |
| `integration/agency-os-consolidated-2026-11` | Already contained | No branch-only commits relative to the merge base; current consolidated system is on `main`. |
| `integration/consolidated-agency-os-2026-11-26` | Superseded/integrated | Its orchestration link-scope migration `c4d6e8f0a2b5`, audit/data-protection/tool-gateway paths and tests exist on `main`. |
| `integration/phase-1-execution-reliability` | Superseded by stronger tests | Main's PostgreSQL worker/outbox test file contains all branch test names plus later crash, concurrency, heartbeat, redelivery and recovery coverage. |
| `security/audit-chain-design-2026-11` | Integrated as documentation | `docs/AUDIT_EVENT_CHAIN_DESIGN.md` exists on `main`; the current checkpoint capability design is also documented separately. |
| `security/audit-checkpoint-capability-v2` | Safe subset integrated | Checkpoint login role/bootstrap, environment wiring and static tests are on `main`; do not merge the stale branch snapshot. |
| `security/audit-checkpoint-capability-v4` | **Rejected pending redesign** | Contains an unvalidated capability migration with SQL and lock-order defects. It is not merged. Rebuild test-first on current migration head. |
| `security/audit-checkpoint-event-capability` | Safe subset integrated | Role bootstrap and checkpoint capability design are on `main`; event-bound capability SQL is not yet implemented. |
| `security/audit-checkpoint-role-v3` | Safe subset integrated | Role bootstrap, CI wiring, PostgreSQL role-isolation tests and design document are on `main`. |
| `security/consolidated-session-and-dpg-hardening` | Already contained | No branch-only commits relative to the merge base; current session lifecycle and DPG implementation is on `main`. |
| `security/machine-identity-rls-lookup` | Integrated | Human workspace authorization migration `v2c4e6a8b0d2` and PostgreSQL RLS tests exist on `main`. |
| `security/worker-maintenance-identity-exclusivity` | Already integrated | Branch is behind main with no branch-only commits; maintenance identity exclusivity is retained on `main`. |
| `test/main-postgres-worker-lease-recovery` | Superseded by stronger tests | Main's worker PostgreSQL tests include the branch coverage plus newer lease-generation, crash recovery, heartbeat and outbox tests. |
| `test/postgres-worker-lease-recovery` | Superseded by stronger tests | Main's worker PostgreSQL tests contain no branch-only test names and include additional reliability cases. |

## Explicitly retained gaps

1. **Outbound call founder approval:** implement a complete workflow against current `main`. It must bind approval to the exact call, organization, workspace and action; require explicit founder authority; consume approval and queue the call in one transaction; re-check channel consent and suppression at queue time; emit audit/outbox records atomically; and prevent replay or stale approval. The old branch is not a working implementation of this behavior.
2. **Independent audit checkpoints:** the dedicated checkpoint DB role and design are present, but event-bound capabilities, signer/storage, and independent verification are not yet production integrated. Rebuild from tests on the current Alembic graph; do not reuse the v4 migration.
3. **Branch cleanup:** keep all historical branch refs until the reconciliation work and CI gates are complete. No deletion or force-update was performed.

## Verification status

- Branch refs enumerated and compared against `main`.
- Key feature migrations, current implementation files and tests checked for presence on `main`.
- PostgreSQL worker/lease test branches compared by test function names; current `main` has broader coverage.
- The latest CI run at audit time was pending. Earlier CI runs failed on backend integration tests, including approval/founder-authority fixture mismatches, checkpoint-role bootstrap assertions, a migration graph ancestry assertion, and other existing backend test mismatches. These are not marked as passing.
- This ledger records reconciliation decisions; it does not claim every historical commit was merged or every feature is production-ready.
