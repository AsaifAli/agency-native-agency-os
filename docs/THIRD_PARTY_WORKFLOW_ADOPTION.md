# Third-party workflow and agent catalogue adoption

This record maps the reviewed external projects to the existing Agency OS control plane. It is deliberately not a deployment or vendoring plan.

## Adoption map

| Source | Useful pattern | Agency OS destination | Current status |
|---|---|---|---|
| gstack | Planning, review precision, CI cost audit, safe command guardrails | Engineering skills and Evaluation Harness | CI Cost and Reliability Governance skill admitted; no gstack scripts/hooks installed |
| agency-agents | Role definitions and specialist responsibilities | Workforce Catalog and Agent Registry | Reference-only crosswalk; existing departments/positions remain authoritative |
| AINativeOS | AI-native operating model, loops, evaluation and connector governance | OS architecture and skills | Reviewed; existing independently authored skills retained |
| FounderOS | Founder decision cadence, stage-aware operations and review loops | Founder dashboard and operating workflows | Reviewed; no parallel founder database or workflow engine |
| skills.sh | Agent Skill discovery and installation CLI | Skill admission research | Discovery only; no auto-install |
| claudeskills.info | Claude skill discovery index | Skill admission research | Discovery only; ownership/license of individual entries must be verified |
| Claude Code | Local, diff-aware engineering review | `.claude/commands/review.md` and independent-code-review skill | Local review procedure; no hosted review provider required |
| HexStrike AI | Security tooling orchestration | Future isolated Red Team runner | Not installed or invoked; requires isolated broker and egress controls |
| Strix | Autonomous penetration testing | Future isolated Red Team runner | Not installed or invoked; current Red Team runner remains synthetic-only |

## Governance invariants

1. External role definitions do not become Agent Registry identities until explicitly provisioned and approved.
2. Skills are pinned by source revision and local content digest. Every skill remains disabled by default, tool allowlist empty, and restricted to public/synthetic data unless a separate approval changes the AgentVersion.
3. A discovery index or install count is not a trust signal. Verify the publisher, source repository, exact commit, license, scripts, hooks, referenced files, network behavior and permission requests.
4. Claude review output is advisory and untrusted. Reproduce and verify findings with tests and source evidence; Claude cannot merge, approve a release, change permissions or deploy.
5. Security scanners run only against immutable, founder-authorized assets and exact scope. They cannot access OS databases, secrets, shared filesystems or arbitrary egress.
6. No external service becomes the system of record for tasks, approvals, budgets, clients, workspaces, artifacts or audit.

## Code and licensing

- gstack, agency-agents, skills CLI and HexStrike repositories identify MIT licenses at the reviewed revisions. Preserve the corresponding notice if code or substantial text is ever copied.
- AINativeOS and FounderOS distinguish CC-BY-4.0 content from Apache-2.0 code; assess the license of the exact reused material.
- Strix is Apache-2.0 and has a separate NOTICE obligation. Its dependencies require individual license and SBOM review.
- No source code, executable hooks, scanners, packages, containers or skills from these projects were installed by this adoption record.

## Unfinished integration gates

- Claude Code review: use the local `/review` command only where the configured Claude runtime is eligible for the source data; preserve founder approval and deterministic CI gates.
- Strix/HexStrike: separate broker deployment, immutable runner image, network-level default-deny egress, target authorization resolver, signed runner identity, artifact-gateway integration, hard kill/cancellation, orphan cleanup and cross-workspace negative tests.
- Paperclip-style watchdog: the opt-in worker hook creates one QA child task per successful source-task snapshot when active QA and Chief of Staff agents exist. Completion windows use a persisted completion timestamp (backfilled only from matching successful execution records), rather than task creation time. Bounded subtree traversal, independent artifact receipt resolution, stop fingerprints across task graphs and release-gate integration remain unfinished.
