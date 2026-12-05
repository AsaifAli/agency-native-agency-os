# Implementation update — 2026-12-06

## Artifact classification

- The artifact upload API no longer accepts a caller-controlled classification query parameter.
- The API assigns `synthetic` only in development/test. Staging and production fail closed pending trusted workspace/client classification policy.
- The persistence service independently rejects caller-supplied classes other than `synthetic`.

## Derived-content retention

- Workspace-scoped retention scrubs extracted text after the configured age from `content_inspected_at` (default 90 days; `ARTIFACT_EXTRACTED_TEXT_RETENTION_DAYS`).
- Legal holds are excluded. The scrub clears extracted text, its digest, parser identifiers and redaction counts.
- Source object bytes, artifact identity, scan evidence and lifecycle state remain intact. Physical deletion remains a separate founder-approved exact-version flow.
- The operation is bounded, uses row locks with `SKIP LOCKED`, and records a minimized audit event.

## Regression coverage added

- Upload classification is restricted by process environment.
- Persistence rejects non-synthetic caller-selected classifications before writing an object.
- Expired extracted text is scrubbed.
- Legal-hold extracted text is preserved.

## Verification and remaining work

These changes are committed to `main`. Test execution and consolidated CI have not been run; CI repair is deferred until implementation is complete, as requested.

Still incomplete: trusted workspace/client classification policy, full PDF/image/OCR extraction, physical object retention/deletion reconciliation, live storage/scanner activation, and target-environment isolation proof. Synthetic is an environment assertion, not automatic content classification.


## Managed Agents child-execution lifecycle

- Provider child-thread snapshots remain tenant/workspace/parent-execution scoped and are idempotently persisted from canonical provider event history.
- The child projection now rejects stale `created` events after a child has advanced to `running`, `idle` or `rescheduled`; terminal `terminated` state remains monotonic and cannot be resurrected.
- The workspace-scoped `GET /v1/orgs/{org_id}/executions/{execution_id}/provider-children` read model exposes bounded lifecycle metadata only, with role checks and no provider message content.
- After an OS cancellation is acknowledged, all workflow runs have drained, and the provider session is idle, the adapter archives idle non-workflow child threads before reporting cancellation. Running or otherwise unreconciled child threads fail closed for manual review.
- Provider thread-level usage attribution remains intentionally unavailable: the current provider usage evidence is session-level, so the OS does not invent child costs or allocate parent totals heuristically.

## Remaining integration boundaries

- Anthropic live session, Vault, Skills and provider-side archival behavior still require authorized credentials and external configuration; synthetic adapter coverage is not live-provider verification.
- MCP Tasks/Elicitation are not enabled. They require explicit OS-owned task/approval semantics and must not be exposed as provider-owned state.
- Cowork is not a runtime integration in this OS. It remains an optional human-operated workflow, not a privileged service.
- PDF/image/OCR parsing and malware scanning remain constrained to existing safe adapters; no unisolated parser or scanner was added.
- Physical object deletion/reconciliation remains distinct from extracted-text retention and requires the existing founder-approved exact-version deletion flow.

- Dead-letter diagnostics now expose only an explicit allowlist of known exception categories; arbitrary legacy prefixes and secret-like text collapse to `DeliveryError`.
- MCP session credentials are revoked and queued for provider cleanup when a Managed Agents execution enters manual-review state, as well as on cancellation and terminal provider failure. Transient failures retain credentials for the authorized retry/resume path.

## Council state-machine hardening

- Unknown execution states now fail closed and trigger the Council wave's existing cancellation path. This prevents unsupported provider/OS states from leaving a Council permanently waiting for a successful wave.
- A regression test was added; it has not been executed. Founder-triggered wave advancement remains unchanged.


## Council result-integrity hardening — 2026-12-06

- Successful provider status without a usable persisted result now fails the Council wave closed and triggers the existing cancellation path for remaining active participants.
- Peer-review and chairman prompts now use actual newline separators for readable model context.
- Added a regression test; it has not been executed. Founder-triggered wave advancement remains intentional because each new wave creates billable executions. Workspace-wide spend controls apply; a Council-specific aggregate cap is not yet implemented.
