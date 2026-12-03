# Red Team persistence and release-governance foundation

## Current status

The Red Team backend is implemented as a bounded, synthetic/public-data capability with workspace-scoped persistence and founder-controlled clearance. It is **not** a live client-scanning service and is **not** connected to a production deployment adapter. No production scan, deployment, compliance certification or client-data assessment is authorized by this foundation.

## Persistence and authority

The schema persists assessments, per-scenario attempts, findings, append-only remediation submissions, independent verification records, founder-approved risk acceptances and release decisions. Records are bound to organization/workspace and assessment scope. PostgreSQL RLS is forced, append-only records have database-level mutation restrictions, and the API uses authenticated workspace authorization.

Assessment creation consumes the actual founder-approved `security.assessment.execute` approval in the same transaction as assessment creation and audit. The approval reference and user IDs are correlation fields, not proof of authorization.

High-severity findings may be risk-accepted only with founder approval, an exact assessed-commit binding and an expiry of no more than 30 days. Critical findings cannot be risk-accepted. QA handoff creates a workspace-scoped QA issue; owner assignment requires active organization membership and an active workspace grant. QA owner/due-date changes are audited.

## Runner trust and execution

Runner attestations use Ed25519 signatures and bind the organization, workspace, assessment, attempt, scenario, commit, environment, data class, pack version, outcome and evidence references. The API verifies against trusted public keys; the private signing key belongs only in the isolated runner secret context.

The worker claims one scenario attempt at a time using the existing workspace capability/lease model. Assessment scope is read through a worker-only SECURITY DEFINER RPC that validates the live workspace capability, attempt token and lease generation; the worker role has no direct SELECT privilege on assessment tables. Worker startup validates the configured Ed25519 private key against the API trusted public-key registry; attestations are persisted atomically with lease-fenced completion. Shutdown cancellation and the bounded per-attempt deadline are cooperative: adapters must poll `ScenarioContext.raise_if_cancelled()` at safe checkpoints; the default deadline is 120 seconds and is configurable from 5 to 900 seconds. This is not a hard process kill. Cancelled/timed-out attempts are not finalized and are reclaimed through expired-lease recovery. The processor refuses to claim any attempt when `APP_ENV=production` until a separate isolated sandbox broker and reviewed client-target adapters are deployed. The default scenario-runner registry remains empty; opt-in fixture adapters are restricted by a separate `synthetic_only` check to `synthetic://` assets and synthetic data. The worker does not scan real client targets merely because an assessment record exists.

## Evidence lifecycle

Evidence references are indexed from terminal attempts and bound to the exact assessment/attempt/scenario/data-class scope. The optional AWS S3 adapter requires bucket versioning, all four bucket Public Access Block settings and server-side encryption on writes. It reads and deletes exact object versions and assumes short-lived STS credentials tagged for the exact organization/workspace on each operation; static access keys and custom endpoints are rejected. External role trust, bootstrap permissions and bucket-policy enforcement remain unverified. It is disabled by default.

A bounded reconciliation worker uses the existing workspace maintenance capability and SECURITY DEFINER RPCs; it has no direct evidence-table write privilege. It checks exact object version, key, digest, byte size and embedded scope. Missing objects and integrity failures cannot support release clearance; provider outages during indexed-evidence verification are recorded as unverified, not missing.

A separate bounded provider inventory pass lists exact object versions under the current workspace prefix. S3 continuation markers and offsets are persisted in a workspace-scoped cursor; every page is fetched outside the database transaction, then candidate observations and cursor advancement are committed atomically through capability-checked SECURITY DEFINER RPCs. Indexed versions are excluded using the canonical base64url version-token encoding. Unindexed exact versions are recorded as non-destructive candidates; repeated observations are idempotently summarized and audited. A founder-only, workspace-scoped orphan-review API records append-only, idempotent decisions; it does not trigger object deletion. Stale cursors, malformed provider entries and workspace mismatches fail closed. Completed scans are refreshed after 24 hours. A provider-list failure leaves the cursor and candidate state unchanged for retry. This scanner does not read object contents or delete provider versions. The S3 adapter rejects provider version ID `null` because it is not an immutable version identifier; inventory must not be enabled against a prefix containing legacy null-version objects until those objects are separately inventoried and handled under an approved migration plan.

Legacy evidence rows are rebound to the current scenario/data-class scope during migration. Rows whose scope digest changes are marked unverified until the worker re-verifies the exact object version.

**Still partial:** no founder-approved retention schedule is configured, and physical evidence deletion is not exposed as an approval-gated workflow. Legal holds are not bypassed. The adapter now assumes a short-lived IAM role separately for each storage operation, tagging the session with exact OrgId, WorkspaceId and Purpose values; static S3 keys and custom endpoints are rejected. This is an implemented code boundary, not proof of IAM enforcement. The bootstrap identity must be restricted to assuming only the configured role, and the role trust policy must require the session tags while its S3 policy must scope access to the matching tagged workspace prefix. These external IAM policies and cross-account STS behavior remain unverified. Until they are provisioned and independently tested, keep storage disabled or limited to synthetic/public demo data. No live bucket or production storage credentials have been configured or verified.

## Release governance

The release-decision API evaluates completed assessments and blocks on incomplete scenarios, missing persisted findings, unresolved critical/high findings, missing remediation verification, invalid/expired risk acceptance and unverified evidence. A clear decision consumes a founder approval and is bound to the exact assessment, target, commit, environment, data class, pack version and scenario manifest.

This is a Red Team clearance decision only. It is not a deployment action. The repository still lacks a deployment adapter that consumes Red Team clearance and the separate `production.release` approval in one durable release workflow. Do not describe a cleared Red Team decision as a production deployment authorization.

## Signed reporting

The API generates sanitized technical and executive reports on demand. Technical reports include attempts, findings, remediation submissions, independent verification, risk-acceptance records and release-decision history. Only evidence references indexed as verified and eligible under retention/legal-hold filters are included; evidence bytes are never embedded.

Reports are signed with a separate Ed25519 report key, audited by digest and signer identifier, bounded to 500 records per history collection and 256 KiB, and restricted to synthetic/public assessments. Reports are not persisted as separate artifacts. Verifiers must pin the expected key ID and public key independently.

## Repeatable synthetic acceptance

The synthetic engine covers the bounded scenario pack. The worker acceptance test executes each authorized scenario under its own attempt, writes private evidence, verifies each exact reference and ensures every scenario is processed once. Relevant test modules include:

- `tests/test_red_team_engine.py`
- `tests/test_red_team_synthetic.py`
- `tests/test_red_team_worker_processor.py`
- `tests/test_red_team_evidence_reconciliation.py`
- `tests/test_red_team_reporting.py`
- `tests/test_red_team_api.py`
- `tests/test_red_team_evidence_trigger_migration.py`
- `tests/test_red_team_evidence_reconciliation_worker.py`
- `tests/test_red_team_worker_postgres.py`
- `tests/test_artifact_storage_s3.py`

CI is responsible for the full backend suite, disposable-PostgreSQL migrations/RLS integration and frontend build. A passing synthetic test suite does not establish real S3 configuration, sandbox/egress enforcement, penetration-test coverage or production readiness.

## External configuration still required

1. Provision a private, versioned AWS S3 bucket with all four Public Access Block settings enabled and server-side encryption. Configure `RED_TEAM_EVIDENCE_S3_WORKSPACE_ROLE_ARN`; static access keys and custom S3 endpoints are rejected. Keep `RED_TEAM_EVIDENCE_S3_ENABLED=false` until bucket, role trust and IAM policies are reviewed.
2. Restrict the worker bootstrap identity to `sts:AssumeRole` on only that evidence role. Require `OrgId`, `WorkspaceId` and `Purpose=red-team-evidence` session tags in the role trust policy; use `${aws:PrincipalTag/OrgId}/${aws:PrincipalTag/WorkspaceId}` conditions to scope object operations. Verify cross-workspace denial and exact-prefix access with synthetic data before enabling storage.
3. Provision the separate report signing private key and key ID through the API secret manager. Distribute the corresponding public key and key ID through an independent verifier trust configuration.
4. Configure `RED_TEAM_RUNNER_ID`, `RED_TEAM_RUNNER_KEY_ID` and `RED_TEAM_RUNNER_PRIVATE_KEY_B64` only in the worker secret environment. The API and worker both need `RED_TEAM_TRUSTED_RUNNER_KEYS_JSON`; keep the private key out of API environments, source control and prompts. If signer fields are blank, Red Team attempts remain unclaimed; partial or mismatched configuration fails worker startup.
5. Before enabling any scanner, provide a reviewed sandbox, egress allowlist, resource/time limits, trusted runner key distribution, cancellation/recovery and synthetic staging acceptance.
6. Before production release, implement the deployment adapter and atomic approval/clearance consumption with durable outbox execution and artifact-digest binding.
7. Before retention or deletion, define a founder-approved retention policy, legal-hold semantics, approval-gated exact-version deletion and backup/artifact cleanup reconciliation.
