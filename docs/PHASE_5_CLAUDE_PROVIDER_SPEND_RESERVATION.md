# Phase 5 — Claude provider spend reservation contract

**Status:** Implemented on main; local full PostgreSQL Compose suite and GitHub Actions CI passed on main commit `90ec7e9f5ee604460901a59640395466e87033a3`.
**Owner:** Founder retains policy and activation authority.
**Scope:** Claude Managed Agents provider spend only.

## 1. Purpose

Add an OS-owned financial control layer around provider usage. The provider remains responsible for its per-session hard cap; Agency OS becomes responsible for workspace-level cumulative accounting, reservation, settlement, and recovery. The provider usage observation ledger remains append-only evidence and is not itself a budget ledger.

## 2. Scope and currency

- Budget account scope: one organization + workspace + provider.
- Initial provider: `claude_managed_agents` only.
- Accounting currency: USD, integer cents (`USD` minor units). Store no floating-point money.
- Period: UTC calendar month, represented by explicit `period_start` and `period_end` timestamps. Period boundaries are calculated once and persisted; do not recalculate historical periods from a changed timezone setting.
- Workforce capability budgets (currently configured in INR) and project/commercial budgets remain separate. No FX conversion is allowed in this milestone.
- No monthly amount is invented. A missing or disabled workspace policy means no monthly cap is enforced. The existing Claude per-session provider cap remains independent.

## 3. Reservation amount

At dispatch time, reserve the currently configured Claude per-session maximum in USD cents (currently `CLAUDE_MANAGED_SESSION_BUDGET_CENTS=250` by default). Read the effective value from validated runtime configuration; do not duplicate the default in accounting code.

A reservation is created for each new billable provider session/attempt, using a stable idempotency key derived from the execution attempt. A retry that resumes the same persisted provider session must not create a second session reservation. If a retry creates a genuinely new provider session, it requires a new reservation and is charged against the same workspace-period account.

## 4. Data model contract

### Workspace provider budget policy

Fields:
- `id`, `org_id`, `workspace_id`, `provider`
- `currency` constrained to `USD`
- `period_kind` constrained to `calendar_month`
- `limit_minor` nullable positive integer; NULL means no monthly cap is configured
- `enabled` default false
- `created_at`, `updated_at`, actor/audit references

Unique scope: organization + workspace + provider. The row is the serialization point for concurrent reservations. Enabling a policy requires an explicit founder-authorized action and a non-null limit. No public agent/tool can enable or raise a cap.

### Provider spend account / period

Fields:
- organization, workspace, provider, currency
- persisted period start/end
- reserved amount, settled amount, unknown amount
- optimistic version or row-lock discipline
- unique organization + workspace + provider + period start

Only USD cents are supported in this first adapter.

### Reservation ledger

Append-only financial events, with a current reservation projection or locked account counters:
- `reserved`, `settled`, `released`, `unknown`, `manual_adjustment`
- amount in USD cents, event timestamp, idempotency key
- exact execution, attempt, provider session and usage-observation references
- reason/source and actor identity

Never mutate or delete financial evidence. Corrections are compensating entries. Enforce uniqueness for reservation identity and settlement observation identity.

## 5. Transaction boundaries

### Before provider dispatch

1. Validate runtime eligibility and resolve exact workspace/execution/attempt scope.
2. Begin a short PostgreSQL transaction.
3. Lock the policy/account row for the current UTC month.
4. Recheck policy state, period, currency and idempotency.
5. If a cap is enabled, calculate settled + reserved + unknown + requested reservation. Reject if it would exceed the configured limit.
6. Persist the reservation and audit event, then commit.
7. Only after commit may the worker make the external provider call.

If reservation fails, the provider must not be called. Never hold a database transaction open across the network call.

When no monthly cap is enabled, persist usage/reservation evidence according to the same idempotency contract, but do not claim the workspace is financially capped.

### After provider outcome

- Settle only from validated provider-reported USD list cost (`list_cost_minor`) associated with the exact provider session.
- Provider usage snapshots are cumulative per session. Select the latest authoritative cumulative snapshot; never sum repeated snapshots for the same session.
- Settlement is idempotent by reservation + observation identity.
- Release the unused portion only when provider session state and usage are authoritative and terminal.
- If outcome or usage is ambiguous, preserve the reservation as `unknown`/held. Worker lease expiry is not evidence of zero cost.
- Provider reads/reconciliation occur outside DB transactions. Lock and revalidate execution, attempt, session and reservation state before persisting their result.

## 6. Concurrency and isolation

- Serialize all reservations for a workspace/provider/period on the account row, or use an equivalent PostgreSQL conditional update with a proven compare-and-set predicate.
- A concurrent reservation test must demonstrate that the aggregate cannot exceed an enabled cap.
- All budget, account and ledger rows must carry `org_id` and `workspace_id`, have scoped foreign keys, RLS, and least-privilege app/worker grants.
- Add the new tables to the explicit tenant RLS inventory and ORM/RLS parity checks.
- A workspace worker can only reserve/settle against its own execution's exact workspace scope. No client-supplied workspace identifiers may widen authority.

## 7. Founder controls and audit

- Budget policy creation, enablement, limit changes and disablement require founder-authorized OS actions.
- Policy mutation and its audit event are atomic.
- The provider spend control has an emergency disable/stop-dispatch control separate from the provider's session cap.
- Budget exhaustion blocks new billable sessions and moves work to a safe paused/manual-review state. It must not terminate a running provider session based on a stale estimate.
- Dashboard must distinguish configured limit, settled, reserved, unknown, remaining, and period boundaries. Do not mix these values with project margin or INR capability budgets.

## 8. Required tests

1. Disabled-by-default policy does not invent or enforce a monthly amount.
2. Enabling without a positive USD-cent limit is rejected.
3. Wrong provider, currency or workspace scope is rejected.
4. Reservation is persisted before the provider adapter is invoked.
5. Duplicate reservation key is idempotent.
6. A resumed provider session reuses its existing reservation.
7. A genuinely new retry session reserves again against the same period account.
8. Concurrent PostgreSQL reservations cannot overspend an enabled cap.
9. Settlement uses provider-reported cost, not token-price estimates.
10. Repeated cumulative snapshots settle once and later snapshots replace earlier cumulative values.
11. Missing or ambiguous usage remains held/unknown; it is never treated as zero.
12. Terminal authoritative usage releases only the unused reservation.
13. Crash after provider completion but before local settlement is recovered through provider reconciliation.
14. Cross-workspace and cross-organization reads/writes are denied for app and worker roles.
15. Policy mutation and ledger entries are audited; append-only evidence cannot be updated/deleted by app/worker roles.
16. Existing INR workforce capability and project budget behavior remains unchanged.

## 9. Release gates

- Implement tests before behavior.
- Validate migration graph remains exactly one Alembic head.
- Run disposable PostgreSQL 16 migration, role-grant, RLS and concurrency tests.
- Run the complete backend suite and frontend typecheck/build on the exact commit.
- Verify provider adapter contract using synthetic/stubbed responses first.
- Do not enable a workspace monthly cap, activate live provider spend, deploy, or claim production readiness without separate founder authorization and staging evidence.

## 10. Implementation status and verified boundary

The Phase 5 runtime implementation is present on main:

- Tenant-scoped USD-cent policy, period account, reservation and append-only ledger models/migrations.
- Founder-authorized, version-checked policy mutation and audit; the monthly cap is disabled by default and no amount is invented.
- Policy and aggregate spend GET endpoints are available to active members with an exact workspace grant; policy PATCH and emergency-stop changes require explicit Founder Authority, not organization-owner role.
- Policy and aggregate spend GET endpoints are available to authorized workspace members; only explicit Founder Authority may change the policy or emergency dispatch stop.
- A separate founder-controlled dispatch stop for new Claude sessions.
- Worker-owned reservation committed before the Managed Agents create call; provider calls are not made when reservation or policy authorization fails.
- Attempt/session correlation, resume reuse, idempotent reservation and definitive-rejection release.
- Settlement from validated provider-reported list cost; ambiguous outcomes remain reserved/unknown until authoritative reconciliation.
- Bounded provider-session reconciliation, with provider reads outside database transactions and state revalidation before persistence.
- Founder Console budget page and workspace-scoped policy/summary APIs.
- PostgreSQL RLS inventory, scoped foreign keys, least-privilege worker grants, founder-only policy writes, and append-only ledger protection.

### Cumulative settlement semantics

Provider usage snapshots are cumulative for a session. A settled ledger row records the cumulative amount represented by that observation, not an incremental charge to be summed with earlier settled rows. The monthly account's settled_minor bucket reflects the latest authoritative observation for each session. A later observation replaces that session's prior booked amount by applying only the difference to the account bucket. Every observation remains independently recorded in the append-only ledger and audit stream. Duplicate or older observations do not change the account.

### Verification evidence and remaining gates

- Local focused implementation/integration slice: **189 passed** across provider-spend reservations/schema/migration, Managed Agents runtime, worker service and worker runner tests, including cumulative-snapshot replacement.
- Founder-run isolated PostgreSQL Compose full suite on `90ec7e9`: **1,549 passed in 122.82 seconds**; focused signed-report/data-protection regression group: **71 passed**.
- GitHub Actions push run [47066837957](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/47066837957) on main commit `524d317` completed successfully: **1,569 backend/PostgreSQL tests passed in 206.03 seconds**, frontend TypeScript check and production build passed, hardened runtime image build, PostgreSQL role bootstrap, Alembic graph validation, disposable PostgreSQL migration upgrade and Python compilation passed.
- Workspace-scoped spend reads and explicit Founder Authority-only policy writes are covered by regression tests in the passing full backend/PostgreSQL CI run above. The cap remains disabled by default; no live provider dispatch or production spend was exercised.
- Live Anthropic/Claude provider compatibility, staging isolation, deployment, backup restore and production readiness are not verified.

The monthly cap remains disabled by default. Do not enable a workspace monthly cap, activate live provider spend, deploy, or claim production readiness without separate founder authorization and staging evidence.
