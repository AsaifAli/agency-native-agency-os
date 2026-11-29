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
- Independent PostgreSQL heartbeat renewal for every claimed event in a batch, including events waiting behind a slow handler.
- Synthetic SQLite tests and PostgreSQL concurrency, lease-expiry, redelivery and process-crash recovery tests.

## Delivery contract

A handler receives an immutable `OutboxMessage` containing the event ID, schema version, payload, and idempotency key. Handlers MUST use the idempotency key to deduplicate side effects. A process can crash after a side effect but before the outbox acknowledgement commits; redelivery is therefore expected and exactly-once delivery is not claimed.

Only explicitly registered event types are claimed. Unknown event types remain pending; they are never silently marked published. The registry includes only an internal alert lifecycle sink that acknowledges already-committed alert/audit records; provider-facing side-effect handlers remain disabled unless explicitly configured. Register a handler only after its authorization, data classification, idempotency, timeout, and failure behavior have been reviewed.

## Migration

Revision `e3f1a9c7b2d4` adds nullable delivery lease/claim fields, a publication timestamp, a bounded error field, a max-attempts column with a safe default, a check constraint, and a recovery index. It is additive; it does not delete or rewrite existing outbox rows.

Before applying it to a real database, take and verify a PostgreSQL backup. Then run:

```bash
docker compose run --rm migrate alembic upgrade head
docker compose run --rm migrate alembic current
```

Revision `e3f1a9c7b2d4` is the original outbox-delivery migration, not the current repository head. The current `main` migration graph is joined by merge revision `c1d2e3f4a5b6`; verify `alembic heads` in the exact checkout before applying migrations, and require one head (`c1d2e3f4a5b6`) for this repository snapshot.


## Verification performed

Verified current `main` GitHub Actions CI run [46247147830](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/46247147830) on commit `0cdbb57db3315fd5073d18019f559ae7a87d6e4c`:

- `python -m pytest -q -rs`: **736 passed in 74.43 seconds**.
- PostgreSQL 16 integration includes concurrent worker/outbox claims, expired-lease recovery, dead-letter handling, stale-claim fencing, process-crash recovery after a synthetic consumer effect, idempotent redelivery, long-handler heartbeat renewal and batch-queued heartbeat renewal.
- Frontend TypeScript check and Next.js production build passed.
- Hardened API/worker runtime image verification passed.
- Isolated PostgreSQL role bootstrap, Alembic single-head validation, full disposable PostgreSQL migration upgrade and Python compilation passed.

The PostgreSQL tests use the dedicated `agency_os_worker_test` database.
The migration was applied to the development database after a backup was
created and its archive was verified.

These results establish local development and test-database validation.
They do not establish production readiness or compliance.

## Delivery limitations

- The outbox handler registry includes an internal alert lifecycle sink; no provider-facing alert handler is enabled.
- No external event side effects are enabled.
- PostgreSQL integration tests kill a dispatcher/worker subprocess after a synthetic consumer effect commits but before acknowledgement, then verify lease recovery and one durable effect after idempotent redelivery. This is not a live external-provider delivery test.
- Every claimed event has a heartbeat while it waits in the batch and while its handler runs. Renewal, acknowledgement and failure updates remain fenced by worker ID, active lease and claim generation.
- Consumers must implement idempotency using the supplied idempotency key; the outbox does not claim exactly-once side effects.
- Founder-only, exact-workspace summary and dead-letter endpoints expose redacted operational state. A founder-authorized Prometheus text endpoint exports bounded lifecycle counts, oldest eligible pending age, expired leases and exhausted pending counts without tenant-identifying labels. Durable operational alert records now support deduplicated reconciliation, occurrence counts, automatic resolution/reopening, founder acknowledgement and audit events. External alert delivery remains unimplemented.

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

1. Define handler-specific authorization, idempotency, timeout, and failure behavior before registering any external handler.
2. A dedicated machine-authenticated metrics route and scoped monitoring identity are now implemented. Provision a `service` machine identity with the sole scope `outbox:metrics:read`, `allowed_data_classes=["synthetic"]`, and a TTL of at most seven days through the existing founder-authorized, approval-gated machine-identity API. The bearer is shown once, successful scrapes are audited, and the route enforces the identity's exact organization/workspace. The existing founder-session metrics route remains available for interactive use. Remaining: the PostgreSQL RLS integration test is now added and covers exact-workspace rows, same-organization null-workspace visibility, cross-workspace and cross-organization denial, and revoked credentials; CI execution is pending. Validate credential rotation operationally and verify an actual deployed Prometheus scrape configuration. The current outbox RLS policy permits organization-level null-workspace rows to machine principals within the same organization; the metrics handler excludes those rows by filtering the exact workspace. Do not expose generic outbox reads to this monitoring identity. Never place founder browser-session tokens in Prometheus. External notification delivery is optional and remains unconfigured; if enabled later, it needs an approved channel, authenticated OS action, bounded retries, idempotency and a stop/reconciliation policy.
3. Validate lease duration and recovery behavior under representative staging load.
4. Complete the final code review and production-readiness review; do not infer production readiness from CI alone.

The prior version of this document also stated that PostgreSQL tests had not run, contradicting the validation record above. That stale statement has been removed. The CI result is reproducible evidence for this commit and its disposable PostgreSQL test database; it does not establish migration safety against the user's existing database or production readiness. No production event handlers are enabled.

## Operational configuration

- `OUTBOX_LEASE_SECONDS=120`
- `OUTBOX_BASE_RETRY_SECONDS=15`
- `OUTBOX_MAX_RETRY_SECONDS=3600`

Rows use `max_attempts=8` by default. Change this only through a reviewed schema/configuration change.

## Remaining before Phase 1 can be called production-validated

1. Apply the additive migration after a verified backup.
2. Run the PostgreSQL concurrency, batch-heartbeat, process-crash and idempotent-redelivery tests against the dedicated test database (verified in CI run 46247147830).
3. Register only the event handlers that have a defined consumer and idempotency strategy.
4. Exercise worker crash/restart and expired outbox lease recovery against PostgreSQL (synthetic subprocess recovery is covered; staging worker recovery remains outstanding).
5. Validate deployed Prometheus scraping and operational alert thresholds. Founder-only summary/dead-letter APIs, Prometheus exposition, and durable internal alert reconciliation are implemented; external paging/email/chat delivery is not.
