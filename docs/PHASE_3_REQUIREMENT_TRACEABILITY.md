# Phase 3.1 — Requirement Traceability Design

**Status:** complete on `main`; implementation and Phase 3 acceptance suite verified by GitHub Actions run [47106356721](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/47106356721)  
**Scope:** internal Delivery Engine only  
**Authority:** workspace-scoped project records; founder retains release authority

## Existing foundations (confirmed on main)
- `Project` and `Milestone` are organization/workspace scoped.
- `Task` is workspace scoped and may reference a milestone.
- `QAIssue` is workspace scoped and references a project and task.
- `EvaluationRun` is workspace scoped and may reference a task.
- QA transitions and project/milestone changes emit audit events.
- Existing route helpers enforce membership, workspace access, and writer roles.
- PostgreSQL RLS and composite-scope constraints are established patterns.

The requirement registry, append-only revision history and three workspace-scoped traceability edge models are present in `app/domain_models.py`.

## Design decision

Add a small requirement registry to the existing Delivery domain. Do not create a second project-management subsystem and do not treat free-form evidence references as trusted attestations.

### Records

1. **ProjectRequirement**
   - UUID/string ID, org_id, workspace_id, project_id
   - requirement_key (human-readable stable key, unique within project)
   - title, description, priority, category
   - acceptance_criteria (ordered JSON list of sanitized non-empty strings)
   - status (draft, approved, implemented, verified, waived)
   - current_revision, created_by_user_id, created_at, updated_at
   - Composite FK to project scope; unique (org_id, workspace_id, project_id, requirement_key)
   - No hard deletion route. Changes to normative fields create a revision.

2. **ProjectRequirementRevision**
   - ID, org_id, workspace_id, project_id, requirement_id
   - revision_number, title, description, priority, category, acceptance_criteria
   - change_reason, created_by_user_id, created_at
   - Unique (org_id, workspace_id, requirement_id, revision_number)
   - Composite FK to the same scoped requirement.
   - Append-only history; do not mutate or delete prior revisions.

3. **RequirementTaskLink**
   - ID, org_id, workspace_id, project_id, requirement_id, task_id
   - created_by_user_id, created_at
   - Unique (org_id, workspace_id, requirement_id, task_id)
   - Composite FKs enforce same workspace and same project/task scope.
   - Links are managed through explicit attach/detach operations; every change is audited.

4. **RequirementQAIssueLink**
   - ID, org_id, workspace_id, project_id, requirement_id, qa_issue_id
   - created_by_user_id, created_at
   - Unique (org_id, workspace_id, requirement_id, qa_issue_id)
   - Composite FKs enforce same workspace and project.
   - QA issue remains the defect lifecycle source of truth.

5. **RequirementEvaluationLink**
   - ID, org_id, workspace_id, project_id, requirement_id, evaluation_run_id
   - task_id may be retained as an explicit traceability edge only when it matches the linked evaluation's task.
   - Unique (org_id, workspace_id, requirement_id, evaluation_run_id)
   - Composite FKs enforce workspace scope. Route/service validation must ensure the evaluation task is linked to this requirement.
   - Linkage alone is not trusted evidence and must not change evaluation trust or release eligibility.

## API shape

Under the existing `/v1/orgs/{org_id}` Revenue/Delivery router:

- `POST /projects/{project_id}/requirements`
- `GET /projects/{project_id}/requirements?workspace_id=...`
- `GET /requirements/{requirement_id}`
- `POST /requirements/{requirement_id}/revisions`
- `POST /requirements/{requirement_id}/tasks`
- `DELETE /requirements/{requirement_id}/tasks/{task_id}`
- `POST /requirements/{requirement_id}/qa-issues`
- `POST /requirements/{requirement_id}/evaluations`
- `GET /requirements/{requirement_id}/traceability`

Every route must require authenticated membership and workspace authorization. Mutations require existing Delivery writer access. The project, task, QA issue and evaluation must each be loaded by org_id + workspace_id + ID. Task and QA issue must belong to the requirement's project. Evaluation must be in the same workspace and reference a task already linked to the requirement. Do not accept caller-supplied org/workspace scope independently of the authorized project context.

## Traceability semantics

- **Uncovered:** no linked implementation task.
- **Implemented:** at least one linked task exists; this is not a verification claim.
- **Defect-open:** one or more linked QA issues are not closed.
- **Evaluation-linked:** one or more evaluation records are linked; this is not a trusted attestation.
- **Verified:** reserved until P3.2 provides trusted runner attestation and a policy-approved mapping from immutable evaluation evidence to the exact requirement revision and acceptance criteria.
- **Waived:** explicit founder-authorized decision with reason and audit; never silently inferred from absence of tests.

A requirement revision invalidates any verification claim associated with an earlier revision. Do not rewrite historical evaluation records to point at a new revision.

## Security and integrity requirements

- Use composite foreign keys, not application checks alone, to prevent cross-workspace relationships.
- Add each tenant table to the startup RLS inventory and test it with actual human and worker PostgreSQL roles.
- Enforce append-only requirement revisions with database permissions/triggers consistent with existing audit patterns.
- Sanitize all user-authored requirement text through the existing Data Protection Gateway.
- Never place client secrets, credentials, or raw PII in acceptance criteria, revision reasons, audit payloads, or evidence metadata.
- Audit creation, revision, status changes, link/unlink operations and waiver decisions.
- A client-visible export must be explicitly scoped to one project and omit internal notes, secrets and non-shareable audit metadata.
- No automatic release approval is introduced in P3.1.

## Required tests before implementation is accepted

1. Create/list/get requirements in the authorized workspace.
2. Reject a project outside the requested workspace.
3. Reject duplicate requirement keys within a project; allow same key in a different project.
4. Reject linking a task from another workspace or project.
5. Reject linking a QA issue from another workspace or project.
6. Reject linking an evaluation from another workspace.
7. Reject linking an evaluation whose task is not linked to the requirement.
8. Verify membership and writer-role enforcement for every mutation.
9. Verify reader access cannot mutate.
10. Verify requirement revisions are append-only and monotonically numbered under concurrent updates.
11. Verify normative changes create a revision and invalidate current verification status.
12. Verify audit events are written in the same transaction as each mutation.
13. Verify actual PostgreSQL RLS for human and worker roles, including direct SQL attempts.
14. Verify migration upgrade from the current single Alembic head and downgrade behavior in a disposable test database.

## Delivery order

1. Add failing model/API/security tests.
2. Confirm the exact Alembic head and migration naming/branch conventions.
3. Implement models and additive migration with composite scope constraints and RLS registration.
4. Implement schemas and routes using existing auth, sanitization and audit helpers.
5. Run focused tests, full host suite, PostgreSQL 16 RLS/migration suite, and frontend checks if UI changes are added.
6. Update implementation status only with exact commit and CI evidence.

## Explicit non-goals for P3.1

- No release gate based on caller-provided booleans.
- No client sign-off or e-signature.
- No production deployment or production migration.
- No external provider, email, telephony or automation activation.
- No changes to existing project, task, QA or evaluation lifecycle semantics.


## Repository integration notes verified against main (2026-11-29)

- The schema migration `p3a1b2c3d4e5` descends from the verified prior head `f6a8c0e2b4d6`; the expected new single head is `p3a1b2c3d4e5`.
- `migrations/env.py` imports `app.domain_models` and `app.models` before exposing `Base.metadata`; adding a model in a new module requires explicitly importing that module there.
- `app.db.REQUIRED_RLS_TABLES` is a closed inventory. Any new tenant table must be added there and covered by the model-inventory test.
- Existing QA route pattern is in `app/qa_routes.py`: `_authorize` enforces membership, role and workspace grant; project/task references are independently loaded with org/workspace filters; user-authored text passes through `sanitize_text`; audit events are written before commit.
- Existing migration graph regression is `tests/test_migration_graph.py`; model inventory regression is `tests/test_rls_model_inventory.py`; QA API fixture pattern is `tests/test_qa_api.py`; PostgreSQL RLS fixture pattern is `tests/test_outcome_rls_postgres.py`.
- `EvaluationRun.evidence_trust` currently defaults to `self_reported`; the migration `x4c8d1e6f902` explicitly documents that ordinary API runs are not trusted runner attestations. P3.1 must preserve that boundary.
- The current main branch has a dedicated artifact-evidence migration whose downgrade intentionally refuses to discard integrity metadata. Requirement revision history should follow the same fail-safe posture rather than silently discarding history.

Schema/model implementation now exists on main in `app/models.py`, `app/domain_models.py`, `app/db.py`, and migration `p3a1b2c3d4e5`. The migration adds composite project/task/evaluation keys, FORCE RLS policies, and an append-only revision trigger. The implementation and acceptance suite are verified by GitHub Actions run [47106356721](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/47106356721): PostgreSQL 16 migrations, role bootstrap, RLS integration tests, append-only revision checks and the full backend suite passed. The API routes now support requirement create/list/detail, append-only revisions, task and QA issue links, evaluation reference links, and a traceability summary. Evaluation links remain references only and never set verification status.


## API implementation notes

- Route module: `app/requirement_routes.py`, mounted by `app/main.py`.
- All reads require membership and exact workspace access; all mutations additionally require an existing Delivery writer role.
- Requirement content and acceptance criteria pass through `sanitize_text`; rejected secret-bearing content returns 422.
- Revision allocation locks the parent requirement row, increments `current_revision`, resets status to `draft`, and writes the revision plus audit event in one transaction. Waived requirements cannot be revised.
- Task links require a task milestone in the same project. QA issue links require the same project. Evaluation links require an already-linked task and are explicitly reference-only.
- Task unlink is blocked by the database foreign key when an evaluation link still depends on that task edge.


## Verification record

- GitHub Actions run [47106356721](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/47106356721) passed on tested code commit `06cde0eafb28dcb4d8afaaed6eb26758a0fd2d31`.
- Backend: disposable PostgreSQL 16 role bootstrap and full Alembic upgrade passed; Python compilation passed; full backend and PostgreSQL integration suite: **1,637 passed in 125.28 seconds**.
- Frontend: TypeScript type check and production build passed.
- Added acceptance coverage includes reader write denial; exact workspace grant denial; cross-project QA reference rejection; evaluation link requiring an existing requirement-task edge; FK-protected task unlink and transactional audit rollback; duplicate-create audit rollback; migration downgrade protections; live PostgreSQL workspace RLS, denied cross-workspace reads/writes, append-only revision update/delete rejection, and concurrent revision allocation producing revision numbers 2 and 3.
- Evaluation links remain references only. Trusted runner attestation and release-gate integration are outside Phase 3.1.
