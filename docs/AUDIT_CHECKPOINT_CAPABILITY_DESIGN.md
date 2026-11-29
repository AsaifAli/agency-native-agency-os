# Audit checkpoint capability design

**Status:** Role bootstrap, provider-neutral checkpoint payload/sign-persist helpers, transactional request production, and the first isolated PostgreSQL capability layer are implemented in source. Migration `a2c4e6f8b0d2` backfills existing non-empty chains and emits null-workspace requests every 100 chain events. Migration `b2d4f6a8c0e2` adds dedicated-login RPCs to claim one event, renew a fenced lease, and read capability-bound chain material. Migration `c3e5f7a9b1d3` adds fenced completion and failure RPCs that atomically publish or retry/dead-letter the exact active event while invalidating its capability. Migration `d3f5a7b9c1e4` adds a narrowly scoped outbox status-transition trigger so exhausted-lease dead-lettering and other non-processing transitions also invalidate stale capabilities. Migration `d4f6a8b0c2e4` makes completion/failure acknowledgements idempotent when a database commit succeeds but the worker loses the response. CI verification of these migrations/RPCs is pending. A provider-injected checkpoint coordinator and dedicated PostgreSQL RPC adapter now exist in source. The isolated worker coordinator and polling loop are implemented in source, but no standalone worker service is registered. No production signer, trusted key-registry provider, or immutable storage adapter is configured.

## Database identity

Use a dedicated login, `agency_os_checkpoint_worker`, with `NOINHERIT`, `NOBYPASSRLS`, and no elevated role attributes. It must not be a member of the app, ordinary worker, or migrator roles.

The bootstrap intentionally grants no schema usage, table, sequence, or function privileges. Migrations `b2d4f6a8c0e2` and `c3e5f7a9b1d3` grant the dedicated login schema `USAGE` and `EXECUTE` only on seven `SECURITY DEFINER` RPCs in `agency_os_checkpoint`; it grants no direct table or sequence access. The RPCs are owned by `agency_os_migrator`, validate the login identity through `session_user`, and use a fixed search path. These controls still require a successful PostgreSQL CI run.

The adapter reads only `AGENCY_OS_CHECKPOINT_DATABASE_URL`, rejects non-PostgreSQL URLs and usernames other than `agency_os_checkpoint_worker`, creates a bounded two-connection pool, and verifies the live role and exact RPC grant/security allowlist before returning. On verification failure it disposes the pool. When a separate worker service is configured, the credential must be injected only into that service—not the API, ordinary tenant worker, or migration service.

## Existing database volumes

The official PostgreSQL image runs `docker-entrypoint-initdb.d` scripts only when initializing an empty data directory. Updating `01-roles.sh` does not provision this role in an existing volume.

For an existing environment, provision the role through a separately reviewed, authenticated DBA operation using the environment's secret manager and the same role attributes. Do not delete or recreate the database volume, put the credential in command history, or grant broad privileges as a shortcut.

## Event-bound capability boundary

The future checkpoint process must not query tenant inventory or arbitrary outbox rows. It receives one event-bound capability at a time, tied to an exact event, organization, worker identity, token digest, expiry, monotonic lease generation, and revocation state.

The implemented RPCs are:
- `agency_os_checkpoint.claim_audit_checkpoint`: claims one due schema-v1 request atomically using row locking and `SKIP LOCKED`, creates a token-digest capability and increments the lease generation on reclaim;
- `agency_os_checkpoint.renew_audit_checkpoint`: renews only a live matching event, worker, token digest and generation;
- `agency_os_checkpoint.read_audit_checkpoint_material`: returns the chain entry and current head only through the matching live capability;
- `agency_os_checkpoint.complete_audit_checkpoint`: publishes only the exact active event and atomically invalidates/completes its capability;
- `agency_os_checkpoint.fail_audit_checkpoint`: records a validated error code, invalidates the exact active capability, and applies bounded exponential retry or dead-lettering based on the persisted attempt budget;
- `agency_os_checkpoint.verify_audit_checkpoint_snapshot`: under REPEATABLE READ or SERIALIZABLE, validates the live event capability, recomputes the complete organization chain against source audit events, checks the stored head, and returns only minimal verified hash/sequence fields plus the stable request timestamp; stale requests coalesce to the latest verified head;
- `agency_os_checkpoint.read_audit_checkpoint_created_at`: returns only the request's stable creation timestamp through the exact live capability.

The provider-injected coordinator calls these RPCs through the dedicated adapter, and the polling loop retries bounded failures without logging provider exception text. The generic workspace dispatcher must not be used for null-workspace checkpoint events. The loop remains disabled until a separate runtime is configured with reviewed signer, key-registry, and immutable-store adapters.

All seven implemented RPCs use a fixed safe `search_path`, are owned by `agency_os_migrator`, validate `session_user = 'agency_os_checkpoint_worker'`, and have EXECUTE granted only to that dedicated login. The checkpoint login has USAGE on the dedicated `agency_os_checkpoint` schema but no direct table, sequence, or private-schema access. Ordinary workspace workers must not execute these functions or see organization-level null-workspace checkpoint events. Existing workspace RLS must not be weakened. The shared checkpoint credential and caller-supplied worker label are not a substitute for a separately authenticated worker identity; protect the credential as a high-impact secret.

### Worker integration boundary

The capability-bound verify_audit_checkpoint_snapshot RPC now addresses the earlier privilege mismatch: the checkpoint login does not need direct access to public.audit_events or agency_os_private.audit_event_chain. The function verifies the full chain inside PostgreSQL and returns only the organization, latest verified head sequence/hash, serialization version, validity flag, and stable outbox request timestamp. It detects missing/orphaned entries, sequence gaps, previous-hash or event-hash mismatches, unsupported serialization versions, and stored-head mismatch. It also confirms the claimed request sequence exists, then safely coalesces an older request to the current verified head.

The snapshot RPC requires REPEATABLE READ or SERIALIZABLE and intentionally does not row-lock the outbox/capability records during the full-chain scan; row locks would block the independent lease heartbeat on long chains. The stable MVCC snapshot fixes the evidence being verified, while separate heartbeat transactions renew the lease and final completion/failure remains fenced by the capability token and generation.

app/audit_checkpoint_worker.py contains a provider-injected coordinator, lease heartbeat, snapshot validation, signature/store persistence, fenced completion, and a separate polling loop. app/audit_checkpoint_database.py contains the dedicated-role RPC adapter, environment factory, and startup role/grant verification. These are source implementations with synthetic/unit tests; they are not yet wired into a standalone service. They are intentionally not wired into the general workspace worker. No production signer, independently administered key registry, or immutable store adapter is configured. The shared checkpoint login and caller-supplied worker label are not a substitute for per-process identity; protect the credential as a high-impact secret and add independent worker authentication before enabling a live process.

## Event contract

- Type: `security.audit_checkpoint.requested`
- Schema version: `1`
- Aggregate type: `audit_chain`
- Aggregate ID: organization ID
- Payload: organization ID and committed chain sequence only
- Idempotency key: `audit-checkpoint:v1:<org_id>:<sequence>:<format_version>`

Implemented producer behavior: an `AFTER INSERT` trigger on `agency_os_private.audit_event_chain` emits `security.audit_checkpoint.requested` schema-v1 events at each 100-event boundary in the same transaction as the chain append. Migration cutover also enqueues one baseline request for each existing non-empty chain. Payload is limited to organization ID and committed sequence; the deterministic idempotency key includes organization, sequence and format version. The event is null-workspace and intentionally cannot be consumed by the ordinary workspace dispatcher. The capability-bound verification RPC checks that the requested prefix still exists, then coalesces stale requests to the latest verified chain head within one stable MVCC snapshot.

## Reliability and verification gates

External signer and immutable-store calls happen outside database transactions. Use deterministic object identity, provider-side conditional creation or monotonic enforcement, read-back, and independent signature verification. Ambiguous timeouts retry the same identity and read it before another write. At-least-once delivery is expected; consumers must be idempotent.

A dedicated-login denial suite exists at `tests/test_checkpoint_worker_role_postgres.py`. CI configures `AGENCY_OS_TEST_CHECKPOINT_DATABASE_URL` with the isolated `agency_os_checkpoint_worker` login. The suite asserts the actual session identity, non-inheriting/no-membership role attributes, absence of public/private schema usage, absence of direct table/sequence privileges, absence of EXECUTE on the producer trigger function, and denied direct reads from the outbox, audit events, chain ledger, checkpoint capability table, and chain heads. `tests/test_audit_checkpoint_capability_postgres.py` currently covers event-bound claim/material reads, event substitution rejection, expired-lease rejection before reclaim, stale-generation rejection after lease reclaim, concurrent claim exclusion, completion invalidation, bounded retry/dead-letter transitions, exhausted-lease capability invalidation, and ordinary-worker denial of claim/completion/failure RPCs. These are authored regression tests; their PostgreSQL execution remains unverified. Additional tests require completion and failure retries after simulated lost responses to return the persisted result without consuming another attempt or changing retry scheduling. The current test coverage does not yet prove all expiry/revocation paths, concurrent completion-vs-renewal races, retry scheduling across multiple attempts, or external signer/store behavior. A successful CI run on the current commit is still required before treating these checks as passed.

Current PostgreSQL integration tests are authored to cover event-bound claim/material access, event substitution and stale-generation rejection, concurrent claim exclusion, fenced completion, retry/dead-letter transitions, ordinary-worker denial, and dedicated-login privilege isolation. A successful CI result for the current revision has not been confirmed. Before enabling the process, PostgreSQL 16 integration tests must additionally prove:
- no direct checkpoint-role access to business, audit, private-chain, or generic outbox tables;
- ordinary worker cannot execute checkpoint functions;
- cross-organization and cross-event capability substitution fails;
- expired, revoked, and stale generations fail closed;
- concurrent claims cannot acquire the same event generation;
- lease expiry and reclaim work safely;
- producer rollback leaves neither chain append nor request event;
- existing workspace-scoped outbox tests remain unchanged and pass.

No independent tamper-evidence, compliance, or production-readiness claim is warranted until external signing, immutable retention, read-back verification, trust administration, and recovery drills are operational and independently tested.
