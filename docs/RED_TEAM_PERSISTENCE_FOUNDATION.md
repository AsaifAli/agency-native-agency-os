# Red Team persistence foundation

## What is present

The schema introduces seven tenant-scoped tables:

- `red_team_assessments`: the approved assessment boundary, project/asset reference, target commit, restricted environment/data class, pack version, exact scenario IDs, expiry and lifecycle.
- `red_team_scenario_attempts`: one durable row per numbered attempt, scoped to its parent assessment. A uniqueness constraint prevents duplicate attempt numbers for a scenario in one assessment.
- `red_team_findings`: finding evidence and remediation guidance, linked to the exact scenario attempt. Its optional `qa_issue_id` uses a composite org/workspace foreign key, so a finding cannot link to a QA issue in another workspace.
- `red_team_finding_remediations`: append-only remediation submissions bound to one finding and immutable 40/64-character fix commit, including sanitized summary and submitting user.
- `red_team_finding_verifications`: append-only independent retest records bound by composite foreign keys to the finding, remediation, assessment and exact scenario attempt. It records the reviewer, passed/failed outcome and evidence references.
- `red_team_finding_risk_acceptances`: append-only, founder-approved acceptance for high-severity findings only, bound to the exact assessed commit, rationale, approval and maximum 30-day expiry. Critical findings cannot be accepted.
- `red_team_release_decisions`: append-only release clearance/block decisions bound to the completed assessment, project, target asset, environment, pack version and exact commit. Clearance requires a consumed founder approval; blocked decisions persist the finding-level blockers.

All seven tables are included in the complete PostgreSQL RLS inventory and have FORCE RLS. The lifecycle and governance tables use the authenticated human workspace predicate and additionally require the actor column on INSERT to match the transaction's authenticated user ID. The API role receives SELECT/INSERT only on append-only records; UPDATE/DELETE/TRUNCATE are explicitly revoked. Attempt result and evidence columns are insert-only at the database privilege layer; rows are retained as attempt history rather than rewritten.

## Important boundary

The assessment and finding lifecycle APIs are present, but this is not a live client-scanning service or production worker integration. There is deliberately no direct worker-role grant yet: the current Red Team executor accepts trusted in-process runners and has no durable worker adapter. A future worker integration must use the existing execution lease/capability model and a narrowly scoped database policy before it is allowed to claim or update attempts.

Assessment creation must be implemented in one transaction that verifies the actual founder-approved `security.assessment.execute` authorization, consumes the approval, inserts the assessment and audit event, and commits. The string `authorization_ref` and user IDs are correlation fields, not proof of authorization. Never accept client-supplied approval claims as trusted.

The schema currently limits assessments to local/development/staging and public/synthetic data. No production or commercial client-data assessment is authorized by this foundation.

## Verification still required

- Run Alembic upgrade against a disposable PostgreSQL database and confirm one head.
- Run SQLite model/inventory tests and PostgreSQL RLS isolation tests.
- Run the new release-governance migration and append-only privilege/RLS actor checks against disposable PostgreSQL in CI. The previous committed `main` baseline (`d4d2120`) passed both backend/PostgreSQL integration and frontend jobs in GitHub Actions run `46895998583`. The current local full suite passed 1,333 tests with 129 environment-gated skips before the final added regression test; live PostgreSQL/RLS tests are not available in this local workspace.
- Add worker capability integration tests before enabling durable scenario execution.
- Connect the release decision to the actual deployment/release action. The current decision API is not yet wired into a deployment adapter or production-release endpoint, and production assessments remain disallowed.
- Add trusted runner attestation and enforce the gate against the exact deployed artifact digest, not only the Git commit.
- Add artifact-reference validation and scanning before accepting evidence references from a runner.


## Evidence index reconciliation boundary

The exact-version evidence index is reconciled through a bounded worker operation using the existing transaction-scoped workspace maintenance capability. The worker receives only evidence metadata for its active workspace and reports verification outcomes through narrowly scoped SECURITY DEFINER RPCs; it receives no direct table privileges. Verification checks the exact object version, object key, SHA-256, byte size, and embedded assessment/attempt/scenario/data-class scope. Missing objects and unverifiable or integrity-failed objects cease to qualify for release clearance. Provider outages are recorded as unverified rather than misreported as missing.

This operation does not assign a retention period, enumerate provider-side objects, or delete evidence. Retention remains unset until a founder-approved workspace/classification policy exists. Physical deletion remains a separate approval-gated workflow, and legal holds are not bypassed. Provider-side orphan discovery requires a reviewed provider listing/inventory capability and is not claimed by this reconciliation pass.


## S3-compatible private evidence adapter

The worker now has an opt-in S3-compatible evidence adapter. When enabled it requires:
- Bucket versioning to be explicitly `Enabled`; unversioned or null-version objects are rejected.
- Bucket Public Access Block to explicitly enable all four protections.
- Server-side encryption on every write (AES256); reads reject versions without recognized server-side encryption.
- Exact VersionId on read, metadata inspection and deletion; the adapter never deletes a key without a version ID.
- SHA-256 and byte-size metadata checked against the durable evidence index.

The worker constructs this adapter only when `RED_TEAM_EVIDENCE_S3_ENABLED=true`. It remains disabled by default. External bucket policy, account-level IAM, key management, backup/restore, provider availability and real bucket acceptance still require founder-environment configuration and verification. No bucket credentials or provider account are provisioned by this code change.
