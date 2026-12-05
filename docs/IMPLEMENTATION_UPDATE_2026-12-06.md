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
