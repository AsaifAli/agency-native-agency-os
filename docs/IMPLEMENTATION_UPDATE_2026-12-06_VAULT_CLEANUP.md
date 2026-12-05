# Implementation update — Vault credential cleanup worker

- Added focused worker orchestration tests for exact persisted Vault ID handling, provider archival success, idempotent OS completion, fixed-code retry recording, fail-closed completion/retry transitions, non-PostgreSQL no-op behavior, and bounded worker inputs.
- Extended PostgreSQL role-boundary coverage to assert that only `agency_os_worker` can execute the three Vault cleanup RPCs; the app role is explicitly denied.
- Corrected cleanup operations documentation to match the bounded 300-second credential lease.
- Existing implementation uses durable `delete_pending` state, exact provider IDs, exact-ID GET → archive → GET verification, lease fencing, bounded exponential retry, eight-attempt manual review, and worker integration inside the active workspace maintenance capability.
- Tests are authored but not executed. CI remains intentionally deferred until all implementation work is complete.
- Live Anthropic Vault provisioning and provider-backed recovery drills remain external activation/verification tasks.


## Revocation-to-cleanup integration

Machine identity revocation and founder-approved client runtime authorization revocation now revoke all associated machine-session credentials in the same OS database transaction. Credentials with complete persisted Vault references transition to `delete_pending`, which makes them eligible for the existing bounded Vault cleanup worker. Credentials marked active without both a Vault ID and provider credential ID transition to `failed` and are counted for manual review; the OS does not claim that provider cleanup occurred.

Both paths lock their parent authorization before sessions and child credentials, preserve idempotent retry behavior for previously revoked parents, and record counts in the audit event. Provider archival remains asynchronous and is only complete after the existing worker verifies the exact provider credential is archived and persists the completion transition. Session-level revocation and TTL expiry now use the same local revoke-and-queue transition: expired sessions revoke outstanding session credentials, queue exact Vault references, and flag incomplete references for manual review. The service-session revoke route serializes on the session row and reports the persisted cleanup state.
