# Managed Agents Vault credential cleanup

The worker's existing workspace-maintenance capability is the only authorization
for this cleanup. There is no global credential inventory endpoint and no new
execution transport.

## Lifecycle

1. Execution revokes the OS bearer credential first. If a provider credential ID
   is known, its OS status becomes `delete_pending`.
2. The maintenance worker claims due rows only inside its active workspace.
   PostgreSQL records the worker ID, attempt count, and a bounded 300-second lease.
3. Outside the database transaction, the Managed Agents adapter reads the
   configured Vault and selects only the exact persisted provider credential ID.
4. If it is not already archived, the adapter archives it and reads provider
   state again. A successful POST alone is not accepted as proof.
5. A workspace-scoped SECURITY DEFINER function marks the OS row `deleted`
   only when the exact provider ID, worker lease, workspace capability, and
   revoked state still match.
6. Failures are retried with bounded exponential backoff. After eight claimed
   attempts the row remains `delete_pending` and is flagged for manual review;
   it is not treated as deleted and continues reserving Vault capacity.

## Recovery and safety

- A process crash leaves a durable lease; another pass can reclaim the row after
  lease expiry.
- Provider calls are never made inside a database transaction.
- A retry first reads provider state, so an already archived credential is
  verified and completed idempotently.
- Ambiguous Vault-create outcomes without a persisted provider ID are not
  guessed or matched by broad metadata. They remain for manual reconciliation.
- Tokens, auth payloads, and provider secrets are never selected by cleanup SQL
  or written to logs.
- The worker can see only the active workspace; function execution is denied
  without its transaction-scoped workspace capability.
