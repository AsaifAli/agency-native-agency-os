# Red Team persistence foundation

## What is present

The schema introduces three tenant-scoped tables:

- `red_team_assessments`: the approved assessment boundary, project/asset reference, target commit, restricted environment/data class, pack version, exact scenario IDs, expiry and lifecycle.
- `red_team_scenario_attempts`: one durable row per numbered attempt, scoped to its parent assessment. A uniqueness constraint prevents duplicate attempt numbers for a scenario in one assessment.
- `red_team_findings`: finding evidence and remediation guidance, linked to the exact scenario attempt. Its optional `qa_issue_id` uses a composite org/workspace foreign key, so a finding cannot link to a QA issue in another workspace.

All three tables are included in the complete PostgreSQL RLS inventory, have FORCE RLS and the same authenticated human workspace predicate as the existing QA tables. The API role receives only the columns needed for lifecycle changes. Attempt result and evidence columns are insert-only at the database privilege layer; rows are retained as attempt history rather than rewritten.

## Important boundary

This is a persistence foundation, not a live campaign API or worker integration. There is deliberately no direct worker-role grant yet: the current Red Team executor accepts trusted in-process runners and has no durable worker adapter. A future worker integration must use the existing execution lease/capability model and a narrowly scoped database policy before it is allowed to claim or update attempts.

Assessment creation must be implemented in one transaction that verifies the actual founder-approved `security.assessment.execute` authorization, consumes the approval, inserts the assessment and audit event, and commits. The string `authorization_ref` and user IDs are correlation fields, not proof of authorization. Never accept client-supplied approval claims as trusted.

The schema currently limits assessments to local/development/staging and public/synthetic data. No production or commercial client-data assessment is authorized by this foundation.

## Verification still required

- Run Alembic upgrade against a disposable PostgreSQL database and confirm one head.
- Run SQLite model/inventory tests and PostgreSQL RLS isolation tests.
- Add API/service tests for approval consumption, expiry, exact scenario allowlists, cross-workspace rejection, idempotency and audit.
- Add worker capability integration tests before enabling durable scenario execution.
- Add artifact-reference validation and scanning before accepting evidence references from a runner.
