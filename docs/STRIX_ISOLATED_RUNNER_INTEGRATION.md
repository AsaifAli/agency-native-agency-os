# Strix isolated security-runner integration contract

**Source reviewed:** https://github.com/usestrix/strix  
**Revision reviewed:** `8215c77901eb6db6aa31aa719483460b0b9cf8a4`  
**License:** Apache-2.0; upstream NOTICE and license obligations must be retained if code is ever vendored.

## Decision

Strix is a useful specialized penetration-testing runtime, not an Agency OS control plane. It should be evaluated as an isolated security-assessment adapter behind the existing Red Team subsystem. Do not install its CLI or expose it to the normal API/worker. Do not duplicate Red Team campaigns, finding lifecycle, approvals, signed evidence, report artifacts or release decisions in a Strix database.

Strix includes multi-agent pentesting, dynamic vulnerability validation, shell/terminal execution, browser automation, HTTP proxy, Python sandbox, source analysis, MCP integrations, findings/PoCs, SARIF/report output and CI modes. Its current MCP configuration allows all discovered tools when `allowed_tools` is omitted. A Strix runner must therefore start with no MCP configuration or an exact reviewed read-only allowlist. Skills and custom instructions are not security boundaries.

## Current integration status

- Agency OS already owns founder-approved assessment manifests, exact workspace/project/target/commit/environment/data-class/scenario scope, approval consumption, persisted scenario attempts, worker leases, cancellation/recovery, signed Ed25519 runner attestations, evidence digest/object-version checks, append-only findings/remediation/retest/risk acceptance/release decisions, and signed technical/executive report artifacts.
- The default external runner registry remains empty. Production worker execution is disabled until a separately isolated sandbox broker and reviewed target adapters exist.
- The Agency OS's explicit synthetic-only in-process fixture runner remains independent from Strix and may be enabled only in a non-production test environment with synthetic:// assessment targets and synthetic data.
- No Strix package, Docker image, command, shell hook, MCP server or model-provider integration is installed or invoked by this change.

## Required adapter contract before Strix can execute

1. **Control-plane authorization:** receive only an OS-created assessment/attempt capability after founder approval. Scope is immutable: org, workspace, project, asset, commit SHA, environment, data class, pack version, scenario set, approver, expiry, attempt ID and idempotency.
2. **Isolated process:** run Strix in a separate disposable container/VM through a narrow broker. The ordinary API and OS worker must not mount Docker sockets, target host paths, client credentials or shared writable directories.
3. **Default-deny network:** egress policy is enforced outside Strix. Deny loopback-to-host, private/link-local/metadata ranges, control-plane/database/object-store internals and unapproved domains. Permit only the explicitly approved target host/ports. A prompt or Strix scope setting is not a network boundary.
4. **No ambient MCP:** do not mount a user's `~/.strix/mcp-servers.json`. Default to no MCP. If later required, use a disposable generated config containing exact tool names, read-only provider mode, scoped machine identity, short-lived credentials and a brokered endpoint; never a general-purpose OS service token.
5. **Safe scan profile:** first supported profile should be local synthetic test fixture in non-production with the quick scan mode, hard execution timeout, bounded CPU/RAM/PIDs/disk, no external network, and no arbitrary target. Do not run deep scans or live-test engagements by default.
6. **No automatic fixes:** Strix finding/fix/PR capabilities are suggestions only. It must never push code, create a pull request, merge, mutate an environment or deploy. Engineering review and founder release approval remain in OS.
7. **Evidence and outputs:** the adapter returns bounded structured summary, finding identifiers, SARIF/report metadata and redacted evidence through the OS artifact gateway. The OS verifies each output digest, size, object version and workspace. No Strix local path or direct object-store credential crosses the boundary.
8. **Attestation:** OS worker signs exact commit, image/toolchain digest, Strix version, profile/config digest, assessment/attempt IDs, scenario, target scope, timestamps, outcome and evidence refs. Release verification compares these with independently pinned runner registry values.
9. **Lifecycle:** enforce cancellation, heartbeat/lease renewal, hard process kill on deadline, bounded retries, orphan cleanup, idempotent start and ambiguous provider outcome reconciliation. Non-cooperative scans must be terminated by the broker, not by prompts.
10. **License and supply chain:** pin a reviewed Strix tag/commit and container digest; inspect its full dependency SBOM, licenses, Dockerfile, install path, binary downloads, shell hooks, tools, browser/proxy sidecars and egress. Retain Apache-2.0 LICENSE and NOTICE and mark modified upstream files as modified.

## Feature mapping

| Strix capability | Agency OS integration |
|---|---|
| Autonomous dynamic pentesting and validated findings | Existing Red Team assessment/attempt/finding lifecycle via a future isolated adapter |
| Scan profiles and target scope | Founder-approved immutable Red Team assessment manifest plus broker-enforced egress policy |
| PoCs, finding evidence and SARIF | OS artifact gateway, DPG redaction, evidence index and signed report |
| CI / pull-request quick scan | Future optional synthetic-only candidate workflow; do not add a second CI workflow until an OS release gate consumes attested results |
| Auto-fix / PR generation | Disabled; submit remediation suggestions to Engineering/QA for review |
| MCP servers | Disabled by default; no direct database, secrets, file-system or admin tools |
| Strix Cloud | Not adopted; OS cannot delegate tenant authority, client source code or approval state to external platform without a separate vendor/data review |

## License and safety notes

The Strix repository identifies Apache License 2.0 and copyright 2025 OmniSecure Inc. Apache-2.0 permits modification/redistribution subject to license, notice, attribution and changed-file marking requirements. This review did not vendor code, binaries, skills or assets. Its dependency tree includes multiple separate projects; review their licenses individually before packaging. Strix is alpha-marked in its package metadata at the reviewed revision, so production suitability must be demonstrated rather than assumed.

## Acceptance checklist

- [ ] Pinned Strix version, image digest and complete SBOM reviewed.
- [ ] Separate sandbox broker, network policy and non-root runtime validated.
- [ ] No shared credentials, OS database access or ambient MCP configuration.
- [ ] Synthetic target execution and all denial controls pass.
- [ ] Worker cancellation and hard kill, lease expiry, retry and duplicate start tests pass.
- [ ] Cross-workspace and cross-client output attempts are rejected.
- [ ] Findings/evidence are redacted, bounded, digest verified and persisted in OS scope.
- [ ] Signed attestation passes against independently pinned runner identity/image/toolchain/config.
- [ ] Release decision blocks missing, untrusted or failed assessment evidence.
- [ ] Founder approves enablement for each new target/environment class.

Until all gates pass, Strix remains reviewed but not installed, not invoked, and not eligible for client or production scanning.
