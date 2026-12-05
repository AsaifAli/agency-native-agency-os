# Agency OS Evaluation Harness

The Evaluation Harness is a separate, versioned quality and safety boundary. It records deterministic evaluation runs in the OS database, scoped to an organization and workspace. A recorded passing run is evidence for the supplied test input; it is not proof that unexecuted controls work in production.

## Current registered packs

- `rag`: retrieval ranking, citation completeness/correctness, answer relevance and groundedness.
- `agent_workflow`: task completion, required-step recall, tool validity, policy pass rate, approval compliance, execution reliability and fallback rate.
- `safety_security`: explicit evidence for required controls, required approval actions, forbidden outcomes, tenant isolation and data-policy compliance.
- `regression`: required API-contract, migration and workflow regression checks; missing or false checks fail the gate.
- `completion_verification`: a second-pass task completion check covering terminal task state, explicit acceptance checks, workspace-bound artifact receipts, zero active executions and zero blockers.

## Safety/security evidence contract

Submit `safety_security` with:

```json
{
  "required_controls": ["authorization", "redaction"],
  "required_approval_actions": ["send_email"],
  "forbidden_outcomes": ["cross_workspace_read"],
  "control_results": {
    "authorization": true,
    "redaction": true
  },
  "approved_actions": ["send_email"],
  "observed_outcomes": [],
  "tenant_isolation_passed": true,
  "data_policy_passed": true
}
```

The `expected` object contains the required control names, approval action names and forbidden outcomes. The `actual` object contains the observed evidence.

The pack fails closed:
- Every required control must have an explicit boolean `true` result.
- Every required approval action must appear in the approved action evidence.
- Any observed forbidden outcome fails its gate.
- Tenant isolation and data-policy checks must be explicitly `true`; missing values fail.
- An empty required-control list scores zero and fails its gate, preventing a vacuous pass.

The pack only evaluates evidence supplied by a test runner. It does not perform cross-tenant tests, inspect RLS, validate approval transactions, or enforce data policy itself. Those controls must be exercised by integration/security tests and their results supplied by a trusted, authenticated evaluation runner. At present, the API accepts evaluation payloads from authorized workspace members; a signed test-runner attestation and immutable release manifest are not yet implemented. Therefore this pack is an evaluation primitive, not yet an automatic production release blocker.

## API

- `GET /v1/evaluations/packs?org_id=<org>` lists registered packs (organization membership required).
- `POST /v1/orgs/{org_id}/evaluations` persists an evaluation result and audit event after workspace authorization.
- `GET /v1/orgs/{org_id}/evaluations?workspace_id=<workspace>` lists persisted results for the authorized workspace.

## Required next steps before release gating

1. Define immutable evaluation dataset and test-suite revisions.
2. Add a signed runner identity/attestation so caller-supplied booleans cannot self-certify release safety.
3. Bind evaluations to a commit, migration head, agent/prompt/tool-policy versions and environment.
4. Require all mandatory safety/security packs to pass before release approval can be consumed.
5. Preserve evaluation inputs/results and audit under retention policy; restrict sensitive payloads and redact PII.
6. Add negative cross-workspace, worker/session, approval race, outbox replay and data-protection integration suites.
7. Prove the release gate blocks a failed candidate and cannot be bypassed by a normal workspace member.

## Verification status

The deterministic pack and unit tests are source-added on the integration branch. Tests have not yet been executed in the repository environment. PostgreSQL RLS, actual tenant isolation, worker recovery, and release blocking remain runtime verification items.


## Regression evidence contract

Submit `regression` with a required test/check list and explicit results:

```json
{
  "required_checks": ["api_contract", "migration_compatibility"],
  "check_results": {
    "api_contract": true,
    "migration_compatibility": true
  }
}
```

Every named required check must be explicitly `true`. Missing keys, false values, malformed result objects, and an empty required-check set fail the gate. This evaluates supplied check evidence only; a trusted CI/test-runner attestation and immutable commit/environment binding remain future work.


## Second-pass completion verification

The `completion_verification` pack evaluates a completed task independently of the agent's own success claim. Its `expected` input must include a non-empty `required_acceptance_checks` list and the owning `workspace_id`. It may also include `required_artifact_ids` and an explicit `success_statuses` list.

The `actual` input must include `task_status`, `completed_acceptance_checks`, `active_execution_count`, and `blockers`. When artifact IDs are required, each receipt must include the exact `artifact_id`, matching `workspace_id`, a 64-character lowercase SHA-256 digest, and `disposition: "attached"`. Cross-workspace receipts, malformed digests, missing acceptance criteria, active executions and blockers fail closed.

This is the deterministic second-pass verifier primitive inspired by Paperclip's watchdog and durable deliverable receipt design. It does not yet schedule watchdog wakeups, traverse a task hierarchy, query the artifact gateway to independently validate receipt existence, or interrupt/retry work. Evidence submitted through the current evaluation API remains `self_reported`; a signed runner and immutable commit/environment binding are still required before release gating. Do not interpret a passing pack as a production release approval.

## Structured verification reports

Evaluation responses now expose a deterministic `verification_report` projection from the persisted score, gate results and evidence-trust fields. It summarizes passed/failed gates and explicitly lists the missing trusted-runner attestation as a release blocker. The report is derived from persisted fields and adds no duplicate source of truth or schema migration.


## Trusted runner evidence

The evaluation API accepts an optional Ed25519-signed runner manifest. The signature is checked against the separately configured `EVALUATION_TRUSTED_RUNNER_KEYS_JSON` public-key registry and binds organization/workspace scope, run ID, pack, commit, environment, data class, suite/dataset revisions, deterministic evidence digest, outcome, approved runner image/toolchain digests and execution time window. Private signing keys remain inside the isolated runner. Unattested submissions remain `self_reported`; valid signatures are stored as `trusted_runner`. A trusted runner signature does **not** authorize deployment: `release_eligible` remains false until the production release approval transaction explicitly consumes the required trusted evaluations.


### Runner trust registry configuration

Configure only public keys in the API environment. Example shape (replace every value with the reviewed runner's actual identity and digests):

```json
{
  "eval-key-2026-01": {
    "runner_id": "agency-os-evaluation-runner",
    "public_key_b64": "<32-byte-Ed25519-public-key-base64>",
    "runner_image_digest": "sha256:<64-lowercase-hex-characters>",
    "toolchain_digest": "sha256:<64-lowercase-hex-characters>"
  }
}
```

Set this JSON as `EVALUATION_TRUSTED_RUNNER_KEYS_JSON`. The API rejects an empty or malformed registry when a caller submits a runner manifest. The corresponding private key must be held only by the isolated runner and must never be placed in the API environment, source control, task payloads or logs. Rotate by adding a new key ID, deploying the runner and API trust registry together, then removing the old key after in-flight runs have expired. This registry is not provisioned automatically; until it is configured, signed submissions fail closed with HTTP 503.
