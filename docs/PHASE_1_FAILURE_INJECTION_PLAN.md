# Phase 1 — Failure-Injection Acceptance Plan

**Current code baseline:** `main` at `2eecf87398ddb740b6132506ba2652122c3b3a6f` (2026-11-30).
**Current posture:** the synthetic PostgreSQL failure-injection cases for claim recovery, redelivery, lease fencing, concurrent claims, retry exhaustion and error sanitization are present in the current test suite. The exact current `main` CI run passed. Phase 1 remains **in progress** because operational/staging validation and the strict handler-duration/cancellation contract are not complete.
**Safety:** use synthetic events and the disposable PostgreSQL test database only. Never point failure-injection tests at a development, staging, or production database containing business data.

## Current CI evidence

GitHub Actions run [46305283754](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/46305283754) completed successfully on `e3e7e73e45d3c15ec4b6e198942264f115ea31d8`.

- Backend and PostgreSQL integration suite: **1,342 passed in 153.81 seconds**.
- Frontend TypeScript check and production build passed.
- Hardened API/worker runtime image verification passed.
- Isolated PostgreSQL test-role bootstrap, Alembic graph validation, migration application to the disposable PostgreSQL database, and Python compilation passed.

This is current CI evidence for the listed commit. It is not a staging/production recovery drill, a production migration rehearsal, or production-readiness approval.

## Failure-injection matrix

The current `main` suite contains PostgreSQL tests for these synthetic cases:

| Case | Injection / behavior | Current test evidence |
|---|---|---|
| A | Process dies after claim commit, before handler start; expired lease is reclaimed | `test_postgres_outbox_process_crash_after_claim_before_handler` |
| B | Process dies after consumer effect commits but before acknowledgement; redelivery is idempotent | `test_postgres_outbox_process_killed_after_side_effect_retries_idempotently` |
| C | Process dies after handler error but before retry-state persistence; lease recovery proceeds | `test_postgres_outbox_crash_after_handler_error_before_failure_commit` |
| D | Old delivery generation cannot renew, acknowledge, or record failure after reclaim, including reused worker ID | `test_postgres_outbox_claim_generation_fences_reused_worker_id` and lease-ownership tests |
| E | Expired processing lease is reconciled and a new worker completes the event | claim-crash/reclaim and expired-lease recovery tests |
| F | Concurrent PostgreSQL dispatchers claim different events using row locks and `SKIP LOCKED` | `test_postgres_outbox_workers_claim_different_events` |
| G | Exhausted delivery attempts transition to dead-letter | `test_postgres_outbox_recovers_expired_lease_and_dead_letters_exhausted_event` |
| H | Provider-like credentials in handler exception text are not persisted | `test_dispatch_failure_retries_and_redacts_credentials` |

The current suite also covers long-handler heartbeat renewal, queued-batch heartbeat renewal, stale-generation fencing, workspace-scoped payload-free health summaries, retry backoff and idempotent consumer redelivery. The full suite passing means these tests passed in the current CI run; it does not prove behavior against a live external provider.

## Implemented reliability contract

- Outbox delivery is **at least once**, not exactly once. Consumers must deduplicate with the stable `OutboxMessage.idempotency_key`.
- Only explicitly registered event types are claimed. Unknown event types remain pending.
- Handlers execute outside the claim transaction.
- Delivery claims use expiring leases and attempt-generation fencing.
- Independent heartbeats renew active leases, including events waiting behind a slow handler.
- A stale owner cannot acknowledge or persist a failure after lease expiry/reclaim.
- Retry attempts are bounded with exponential backoff; exhausted work becomes dead-letter.
- Persisted handler errors contain a safe error classification, not raw provider exception text.
- The current handler registry intentionally does not enable provider-facing external side effects.

## Remaining acceptance work

1. **Duration and cancellation boundaries:** existing configured adapters have local bounds: Claude Managed Agents enforces a configured session deadline (30–3,600 seconds) and bounded HTTP request timeouts; the optional n8n webhook uses a fixed per-request timeout (1–30 seconds). The dispatcher renews leases and fences stale acknowledgements, but it does not impose a universal deadline or forcibly interrupt an arbitrary synchronous Python handler/runtime. A Python thread timeout would not safely stop provider work. Before adding adapters, define a cooperative cancellation/deadline contract, provider-side request timeouts, and behavior for ambiguous completion. Add adapter-specific timeout/late-completion tests.
2. **Staging recovery drill:** exercise worker process crash/restart and expired outbox lease recovery in a controlled staging environment with synthetic data. Current evidence is disposable PostgreSQL CI, not deployed-worker evidence.
3. **Operational visibility:** metrics exposition and internal alert reconciliation exist in code and have tests. Verify a real deployed Prometheus scrape, alert thresholds, dashboards and operational ownership. External paging/email/chat delivery is not implemented.
4. **Dead-letter operations:** complete bounded, redacted dead-letter detail inspection and documented replay/reconciliation procedures. Do not replay by directly editing database rows.
5. **Migration/recovery operations:** rehearse the additive migration and worker recovery against a production-like disposable copy after a verified backup; measure and document recovery objectives. No production database operation is authorized by this plan.
6. **Handler/runtime registration gate:** keep new provider-facing handlers disabled until authorization, data classification, idempotency, bounded request/session duration, cancellation or interruption semantics, retry and ambiguous-failure behavior have been reviewed and tested. Existing opt-in n8n delivery remains limited to a minimized event envelope, fixed HTTPS destination, HMAC signature, idempotency key and bounded HTTP timeout.

## Release gate

Phase 1 is **not production-validated** until the remaining operational/staging checks above are completed and reviewed. The current CI pass establishes a strong implementation/test baseline, not production readiness or compliance.

No production deployment, production migration, provider handler activation, or destructive cleanup is authorized by this plan.
