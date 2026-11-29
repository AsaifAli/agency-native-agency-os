# Phase 1 — Execution Reliability: Outbox Delivery Foundation

## Scope

This increment adds durable dispatch mechanics to the existing PostgreSQL transactional outbox. It does not replace the existing execution worker lifecycle, retry scheduler, execution leases, heartbeats, or expired-execution recovery.

## Existing execution foundation retained

- Execution claims use row-level locking with `FOR UPDATE SKIP LOCKED`.
- Attempts are persisted and associated with a worker ID.
- Worker leases and heartbeat renewals are persisted.
- Runtime calls occur outside database transactions.
- Retry scheduling uses bounded exponential backoff.
- Expired execution leases are recovered by worker maintenance.
- Execution idempotency is enforced by a database uniqueness constraint.

## Added in this increment

- Outbox delivery ownership (`claimed_by`) and expiring leases.
- Bounded delivery attempts (`max_attempts`) and sanitized `last_error`.
- Publication timestamp (`published_at`).
- Concurrent-safe batch claiming with `FOR UPDATE SKIP LOCKED`.
- Handler invocation outside database transactions.
- At-least-once delivery with retry backoff and dead-letter transition.
- Recovery/reconciliation of expired processing leases.
- Worker maintenance integration for registered event handlers.
- Synthetic SQLite regression tests and opt-in PostgreSQL integration tests for worker concurrency, lease recovery, batch heartbeat renewal, and dispatcher process-crash redelivery.

## Delivery contract

A handler receives an immutable `OutboxMessage` containing the event ID, schema version, payload, and idempotency key. Handlers MUST use the idempotency key to deduplicate side effects. A process can crash after a side effect but before the outbox acknowledgement commits; redelivery is therefore expected and exactly-once delivery is not claimed.

Only explicitly registered event types are claimed. Unknown event types remain pending; they are never silently marked published. The initial registry is intentionally empty. No external side-effect handlers are enabled by this change. Register a handler only after its authorization, data classification, idempotency, timeout, and failure behavior have been reviewed.

## Migration

Revision `e3f1a9c7b2d4` adds nullable delivery lease/claim fields, a publication timestamp, a bounded error field, a max-attempts column with a safe default, a check constraint, and a recovery index. It is additive; it does not delete or rewrite existing outbox rows.

Before applying it to a real database, take and verify a PostgreSQL backup. Then run:

```bash
docker compose run --rm migrate alembic upgrade head
docker compose run --rm migrate alembic current
```

Expected head: `e3f1a9c7b2d4`.


## Historical baseline verification

Verified historical GitHub Actions CI run on stabilization commit `4e914384bd1eef94c1ffe61b94ea5e284e6da8b0`:

- `python -m pytest -q -rs`: **133 passed, 0 skipped, 1 upstream Starlette/httpx deprecation warning**.
- PostgreSQL worker-concurrency, outbox-concurrency and expired-lease/dead-letter recovery tests ran as part of the suite and passed.
- PostgreSQL execution-worker concurrency test passed.
- PostgreSQL outbox-worker concurrency test passed.
- PostgreSQL expired-lease recovery and dead-letter test passed.
- `git diff --check`: passed.
- `docker compose run --rm migrate alembic check`: no new upgrade operations detected.
- Alembic graph had one head and all migrations applied successfully to disposable PostgreSQL 16 CI database.

The PostgreSQL tests use the dedicated `agency_os_worker_test` database.
The migration was applied to the development database after a backup was
created and its archive was verified.

These results establish local development and test-database validation.
They do not establish production readiness or compliance.

## Current verification — consolidated branch

Verified GitHub Actions run `46247548770` on commit
`f5717694e63cff5a6570eb7f6b9fc825f656f6c9`:

- Backend and PostgreSQL integration suite: **729 passed, 0 skipped**.
- PostgreSQL 16 test database roles bootstrapped successfully.
- Alembic migration graph validated and all migrations applied to the
  disposable CI database.
- Hardened API/worker runtime image built and its non-root, read-only,
  no-capability runtime checks passed.
- Frontend TypeScript check and production build passed.
- The PostgreSQL outbox process-crash/idempotent-redelivery test and
  batch-heartbeat renewal test ran as part of the suite.

This is CI evidence for the branch commit and disposable test database. It does
not establish that the user's development or production database has been
migrated, that external handlers are safe to enable, or that production
readiness/compliance has been achieved.

## Delivery limitations

- The outbox handler registry is intentionally empty.
- No external event side effects are enabled.
- The PostgreSQL execution-worker recovery integration test kills a real child
  worker process after it has claimed and started an execution, then fast-forwards
  the test-owned lease and verifies persisted recovery and audit state.
- Outbox dispatch renews every claimed event lease through one bounded
  batch-heartbeat thread, including events waiting their turn in the sequential
  batch. Renewal verifies processing state, current worker ownership, and an
  unexpired lease before extending it. Acknowledgement and failure transitions
  independently reject expired owners.
- PostgreSQL tests for batch heartbeat renewal and dispatcher process death after
  a committed idempotent side effect kill the dispatcher before acknowledgement,
  recover the expired lease, redeliver, and assert one consumer side effect. Both
  tests passed in GitHub Actions run `46247548770`.
- Consumers must implement idempotency using the supplied idempotency key.
- The Founder Operations page displays founder-only, workspace-scoped outbox counts for pending, processing, retrying, expired leases, dead letters, published events, and oldest pending age. The API returns aggregate metadata only; alert delivery and metrics export remain unimplemented.

## Migration rollback policy

Revision `e3f1a9c7b2d4` intentionally blocks automatic downgrade because
some delivery columns may have existed before Alembic recorded this revision.

Before any future migration rollback:

1. Stop affected workers.
2. Take and verify a database backup.
3. Inspect the actual schema and migration history.
4. Prepare and review a database-specific recovery procedure.
5. Obtain approval before any destructive schema operation.

Do not bypass the downgrade guard or manually drop columns as a routine
rollback procedure.

## Remaining acceptance work

1. Define handler-specific authorization, idempotency, timeout, and failure
   behavior before registering any external handler.
2. Design and implement metrics export and alert delivery only after selecting
   an authenticated, least-privilege scrape/notification path. The current
   founder-only workspace summary is read-only UI telemetry, not a metrics
   exporter or alerting system. No notification provider or destination is
   configured, so no outbound alert side effects are enabled.
3. Complete the final code review and Phase 1 acceptance review.

The earlier `0845b3a` CI attempt exposed the artifact migration assertion and the child-process ORM metadata registration issue. The artifact constraint was corrected in `dbf0252`; the crash-test child now imports `app.models` to match the production worker import graph. Both fixes are covered by the successful `f571769` CI run above. No production event handlers are enabled.

## Operational configuration

- `OUTBOX_LEASE_SECONDS=120`
- `OUTBOX_BASE_RETRY_SECONDS=15`
- `OUTBOX_MAX_RETRY_SECONDS=3600`

Rows use `max_attempts=8` by default. Change this only through a reviewed schema/configuration change.

## Remaining before Phase 1 can be called production-validated

- Verify the additive migration against the actual development database only
  after a fresh, restorable backup; production migration remains a separate
  approval-gated operation.
- Complete handler-specific authorization, idempotency, timeout, and failure
  design before enabling any external handler.
- Design secure metrics export and alert delivery, including credentials,
  egress, recipient authorization, deduplication, retry policy, and audit.
- Complete final code review, threat-model review, and founder acceptance.
