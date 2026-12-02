# Red Team persistence foundation

## What is present

The schema introduces five tenant-scoped tables:

- `red_team_assessments`: the approved assessment boundary, project/asset reference, target commit, restricted environment/data class, pack version, exact scenario IDs, expiry and lifecycle.
- `red_team_scenario_attempts`: one durable row per numbered attempt, scoped to its parent assessment. A uniqueness constraint prevents duplicate attempt numbers for a scenario in one assessment.
- `red_team_findings`: finding evidence and remediation guidance, linked to the exact scenario attempt. Its optional `qa_issue_id` uses a composite org/workspace foreign key, so a finding cannot link to a QA issue in another workspace.
- `red_team_finding_remediations`: append-only remediation submissions bound to one finding and immutable 40/64-character fix commit, including sanitized summary and submitting user.
- `red_team_finding_verifications`: append-only independent retest records bound by composite foreign keys to the finding, remediation, assessment and exact scenario attempt. It records the reviewer, passed/failed outcome and evidence references.

All five tables are included in the complete PostgreSQL RLS inventory and have FORCE RLS. The lifecycle tables use the authenticated human workspace predicate and additionally require the actor column on INSERT to match the transaction's authenticated user ID. The API role receives SELECT/INSERT only on remediation and verification records; UPDATE/DELETE are revoked. Attempt result and evidence columns are insert-only at the database privilege layer; rows are retained as attempt history rather than rewritten.

## Important boundary

The assessment and finding lifecycle APIs are present, but this is not a live client-scanning service or production worker integration. There is deliberately no direct worker-role grant yet: the current Red Team executor accepts trusted in-process runners and has no durable worker adapter. A future worker integration must use the existing execution lease/capability model and a narrowly scoped database policy before it is allowed to claim or update attempts.

Assessment creation must be implemented in one transaction that verifies the actual founder-approved `security.assessment.execute` authorization, consumes the approval, inserts the assessment and audit event, and commits. The string `authorization_ref` and user IDs are correlation fields, not proof of authorization. Never accept client-supplied approval claims as trusted.

The schema currently limits assessments to local/development/staging and public/synthetic data. No production or commercial client-data assessment is authorized by this foundation.

## Verification still required

- Run Alembic upgrade against a disposable PostgreSQL database and confirm one head.
- Run SQLite model/inventory tests and PostgreSQL RLS isolation tests.
- Run the new lifecycle migration and append-only privilege/RLS checks against disposable PostgreSQL in CI. The local full backend suite passed (1,298 passed, 125 skipped); PostgreSQL-specific tests were skipped because dedicated database URLs are not configured in the local workspace.
- Add worker capability integration tests before enabling durable scenario execution.
- Integrate remediation records with QA issue ownership and enforce the critical/high finding release gate before any production use.
- Add artifact-reference validation and scanning before accepting evidence references from a runner.
