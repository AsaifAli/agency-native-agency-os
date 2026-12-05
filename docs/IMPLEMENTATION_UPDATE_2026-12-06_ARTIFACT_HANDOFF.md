# Implementation update — Managed Agent artifact handoff

- Registered `workspace.artifact.read` as a read-only custom tool with exact tool/action/workspace capability enforcement through the existing Tool Gateway.
- The tool returns bounded, paginated extracted text only. It requires an available, malware-scanned, workspace-scoped artifact whose content inspection is complete, classification matches the active session and is only synthetic/public, and extracted-text retention has not elapsed.
- Raw object bytes, storage credentials and bucket paths are never exposed to the runtime.
- Durable ToolInvocation records retain only artifact IDs, digests and pagination metadata. Extracted text is returned to the active provider call but is not persisted in the invocation result. Idempotent replay re-reads under current authorization and verifies digest metadata; expired or changed content fails closed.
- Added registry, scope, classification, expiry, pagination and ephemeral-result regression tests. Tests have not been executed.
- Provider-side session retention/deletion remains external and unverified; keep this capability limited to eligible public/synthetic data.
