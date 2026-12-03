# Integration reconciliation — 2026-11-29

## Decision

The branch `integration/agency-os-consolidated-2026-11` is reconciled into the current `main` tree by preserving the newer `main` snapshot and recording the integration branch as a merge parent. No integration snapshot is copied over `main`.

This is an ancestry reconciliation, not a claim that the integration branch's older file contents are newer or should replace current `main`.

## Verified source snapshot

- Destination before reconciliation: `main` at `4406a04294fc685173606a23a3666d8e7a93e8ba`
- Source: `integration/agency-os-consolidated-2026-11` at `2f645f8448c7a3e972ce535f915c502071d29e0d`
- Merge base: `f07a8b7b8a864cbc08da35bf4b4c422cd4baf25e`
- Integration-only commits relative to `main`: 217
- Main-only commits relative to integration: 305
- Tree comparison: 362 identical shared files, 77 shared paths with differing contents, 30 main-only paths, and 11 integration-only paths.

The previous consolidated PR #71 is already merged at the merge base. Current `main` also contains subsequent security, operations, QA, support, and reliability work. The current integration branch is therefore not a newer superset of `main`.

## Feature reconciliation evidence

The integration-only paths were reviewed as follows:

| Integration-only path | Disposition in current main |
|---|---|
| `app/evaluation_routes.py` | Evaluation pack, create, and list endpoints already exist in `app/main.py`; `tests/test_evaluation_api.py` exercises the mounted API. Do not mount a duplicate router. |
| `ac3e7d9c1f52_artifact_scan_evidence.py` | Superseded by `z9d4f6a8b0c2_artifact_scan_evidence.py`, which binds availability to exact object-version, scanner hash, and byte-size evidence. |
| `b6c8d0e2f4a6_require_nonnull_artifact_scan_evidence.py` | The current artifact migration already requires non-null exact scan evidence for available artifacts. |
| `ae5b7c9d1f23_lead_attribution_touchpoints.py` | Lead attribution table, idempotency, workspace-scoped RLS, grants, and append-only protection are included in `z7a1c9e3f5b2_revenue_qualification_attribution.py`. |
| `d8e0f2a4c6b8_scope_lead_attribution_rls_to_workspace.py` | The current `z7a1c9e3f5b2` migration creates the attribution and qualification tables with exact workspace-access RLS from the outset. |
| `e2f4a6c8d0b2_lead_qualification_assessments.py` | Assessment schema and founder-decision constraints are included in `z7a1c9e3f5b2`. |
| `f6a9c2d4e8b1_lead_qualification_relational_evidence.py` | Same-lead relational evidence, scoped foreign keys, ordered evidence, and append-only enforcement are included in `z7a1c9e3f5b2`. |
| `g8b1c3d5e7f9_fix_qualification_json_trigger_comparison.py` | The current decision trigger compares `score_components::jsonb`, avoiding PostgreSQL JSON equality errors. |
| `ad4f8b2c6e10_merge_artifact_invoice_heads.py` | Historical no-op merge revision is not imported; current main migration graph already reconciles the deployed application/security heads. |
| `c7d9e1f3a5b7_merge_artifact_and_revenue_heads.py` | Historical no-op merge revision is superseded by the current consolidated revenue/artifact migration history. |
| `e1a2b3c4d5f6_merge_qa_artifact_heads.py` | Historical no-op merge revision is superseded by the current QA/security and artifact migration history. |

The main tree also contains the integration's important application-level capabilities: lead attribution and qualification endpoints/models, QA issue lifecycle, support case lifecycle, milestone/task traceability, outbox lease heartbeat, duplicate-safe research promotion, artifact evidence controls, and the evaluation API. These were checked in the current main source tree rather than copied from older integration files.

## Why the integration snapshot was not copied

Copying the integration branch wholesale would roll back newer `main` changes in authentication, data protection, worker capabilities, operations, outbox delivery, support/QA, and security regression coverage. Importing the integration-only migration files would duplicate schema objects or reintroduce an alternate Alembic history. The separate evaluation router would duplicate routes already mounted by the main application.

## Verification boundary

- The current `main` tree was not replaced or reset.
- The security fix at `4406a04294fc685173606a23a3666d8e7a93e8ba` remains in the tree.
- GitHub Actions run `46262222039` for that exact main commit completed successfully.
- This reconciliation adds no application-code or migration changes; it changes Git ancestry and adds this record only.
- CI for the resulting merge commit must complete before the reconciliation is considered fully verified.
- No production database migration or deployment was performed.

## Follow-on

Continue the security audit from the reconciled main head. Keep any further integration work on short-lived feature branches based on current `main`; do not resume development on the stale consolidated branch.
