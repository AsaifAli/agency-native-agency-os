# Paperclip and ECC adoption record

**Reviewed repositories**
- Paperclip: https://github.com/paperclipai/paperclip — MIT, reviewed at `4b5000fae01029895a4135fa6c2b29ae7e716802`.
- ECC: https://github.com/affaan-m/ECC — MIT, reviewed at `4adeee6732a12d1540f49a4d50a38ce8c97f9a53`.

This is a selective architecture and engineering-pattern adoption record. It is not a vendoring notice and does not make either upstream project a runtime dependency. Preserve upstream license notices for any future copied code or content; independently review nested assets and dependencies before importing them.

## Adopted and integrated

| Upstream idea | Agency OS implementation/boundary |
|---|---|
| Paperclip task completion watchdog and durable deliverable receipts | Added the `completion_verification` Evaluation Harness pack. It checks terminal task status, non-empty acceptance criteria, required artifact receipt fields, no active executions and no blockers. The opt-in `task_completion_watchdog_enabled` worker maintenance hook can create one idempotent QA child task for a successful source task after live executions stop, provided active Chief of Staff and QA agent members exist. It is bounded to a configurable 1–168 hour task-creation lookback (default 24h) to avoid historical backlog creation. Because Task currently has no completed_at timestamp, this is a conservative creation-time window, not an exact completion-time window. It does not yet traverse bounded task subtrees, independently resolve artifact receipts, or auto-approve parent completion. |
| Paperclip goal and outcome hierarchy | Reuse existing workspace-scoped Projects, ProjectOutcomes, OutcomeMeasurements, ProjectRequirements, RequirementTaskLinks, QA links and Evaluation links. Do not create a parallel goal database. |
| Paperclip artifact registration/receipt semantics | Reuse the OS Artifact metadata, version/digest/scan lifecycle and transactional outbox. The completion pack requires an attached, digest-bearing, workspace-matching receipt when artifact IDs are required. It does not bypass the artifact gateway. |
| ECC verification-loop | Evaluation API now returns a structured `verification_report` projection from persisted score/gates/trust. Failed gates are explicit and release blockers remain visible. |
| ECC TDD, security review, research-first and verification practices | Retain the already curated, pinned, disabled-by-default Agency OS skill catalog. No runtime tool grants are added by skills. |
| Paperclip/ECC adapter and capability patterns | Reuse the existing runtime registry, Managed Agents adapter boundary, immutable AgentVersion snapshots and execution-time capability checks. Provider events and skills do not grant authorization. |
| ECC operational learning | Reuse the existing operational learning candidate/review flow. Lessons remain evidence-backed and founder-reviewed; no automatic promotion to shared instructions. |

## Explicitly not imported

- No Paperclip deployment, second database, org chart, scheduler, task queue, approval engine, budget ledger or secrets store. Agency OS remains the sole source of truth.
- No Paperclip agent private-key injection into runtime environment variables.
- No wholesale ECC skill, agent, command, hook, shell-script or MCP import. Hooks and scripts are executable code and require independent provenance, review and sandboxing.
- No AgentShield/GateGuard or other developer hook as a substitute for backend authorization, tenant RLS, approval transactions, data protection or audit.
- No additional runtime adapter without a concrete workload and an acceptance-tested capability contract.

## Verification and limitations

- The new completion pack is deterministic over the supplied evidence. The current evaluation endpoint still labels user-supplied results `self_reported`.
- Artifact receipt fields are validated structurally by the pack; the pack does not independently resolve the artifact from the database or object store. The OS artifact gateway remains authoritative.
- A passing evaluation is not a production release approval. The initial watchdog is opt-in (default off), workspace-scoped and creates a review task only; it does not automatically accept completion. Signed runner attestation, immutable commit/environment binding, bounded task-tree traversal and a release gate remain separate work items.
- The new verification report is derived from existing persisted evaluation fields; it introduces no new table or duplicate state.
- Unit and API regression tests are added with the implementation. They must be executed locally and against PostgreSQL before the feature is marked runtime-verified.

## Release acceptance still required

1. Run the focused evaluation tests and the full repository test suite.
2. Validate evaluation API serialization for both create and list responses.
3. Exercise workspace-isolation negative tests with PostgreSQL RLS enabled.
4. Resolve required artifact IDs through the real artifact gateway in a future trusted-runner integration; reject missing, quarantined, deleted or foreign-workspace artifacts.
5. Add signed runner identity and immutable commit, migration, environment, dataset and policy-version binding before any release gate can rely on evaluation results.
6. Before enabling the watchdog, activate the intended QA and Chief of Staff agent members, validate their capabilities and budgets, and test the new task creation path with synthetic workspace data. Extend it with bounded subtree traversal, stop fingerprints and independently resolved artifact receipts before relying on it as a release gate. Do not add a second scheduler.
