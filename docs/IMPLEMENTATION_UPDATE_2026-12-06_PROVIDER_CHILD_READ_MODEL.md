# Implementation update — provider child execution visibility

- Added a workspace-scoped founder/operator/reviewer read endpoint at `GET /v1/orgs/{org_id}/executions/{execution_id}/provider-children`.
- The route verifies membership, allowed role, workspace grant and the exact parent execution before returning child-thread lifecycle rows.
- The response is a minimized projection: provider session/thread references, mapped OS agent/version, lifecycle status, event IDs/types and timestamps only. It does not expose provider messages, prompts, credentials or usage claims.
- Results are bounded to 1–500 rows; boolean/non-integer limits are rejected.
- Added route regression tests for workspace scoping, unknown parent execution and limit validation. Tests have not been run.
- Child-level cost/usage attribution remains unimplemented because the current provider event snapshots do not establish thread-scoped accounting evidence. Do not divide parent usage among children or infer child cost.
