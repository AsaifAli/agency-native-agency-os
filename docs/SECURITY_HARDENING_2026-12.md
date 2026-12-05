# Security hardening implementation notes

Updated: 2026-12-05

## Implemented in this change

- All newly provisioned Claude Managed Agents receive the mandatory trust boundary in the provider Agent system instructions. All Claude task prompts, including Chief of Staff plan-draft prompts, also append the same boundary after task and retrieved content.
- The prompt boundary explicitly treats user/task/file/retrieval/web/tool/provider/delegated-agent content as untrusted data; prohibits prompt/credential disclosure and self-approval; and directs protected actions through OS authorization and approval gates.
- The existing backend tool gateway, workspace authorization, data-class checks and approval consumption remain authoritative. The prompt boundary is defense-in-depth, not a security control by itself.
- Deterministic text redaction now additionally recognizes structurally valid US SSNs and checksum-valid IBANs. Invalid IBAN-like strings are not automatically redacted.

## Existing controls retained

The implementation retains the existing organization/workspace authorization, PostgreSQL FORCE RLS role checks, machine identity scope and expiry checks, workforce capability checks, approval consumption, idempotency, audit chain/checkpoint facilities, exact-version artifact processing, legal-hold checks, and fail-closed scanner contract.

## Important limitations and deployment gates

- Pattern-based PII detection is not semantic classification and cannot guarantee detection in every language, file format, image, audio stream, or obfuscated value.
- Prompt injection cannot be solved by prompt text alone. Every tool and side effect must continue to enforce OS authorization independently.
- Artifact processing is not automatically enabled by this change. A real private object-storage adapter and a reviewed malware-scanner adapter must be explicitly configured; absent scanner evidence must leave an artifact quarantined.
- Object-storage lifecycle, operational logs/traces, provider-side records and backups require environment-specific retention and deletion policies. The current session/tool-payload retention worker does not prove those external retention controls.
- Network egress allowlists, DNS rebinding defenses, identity-provider MFA enforcement, secret-manager integration, backup encryption and restore drills remain deployment verification tasks.
- No compliance certification, ZDR/BAA eligibility, penetration-test result or production security approval is implied.

## Verification added

- Unit tests cover prompt-boundary ordering for task and plan prompts and mandatory inclusion in provisioned provider Agent system instructions.
- Unit tests cover SSN redaction and IBAN checksum validation.
- Consolidated backend and PostgreSQL integration tests are still required before declaring the changes validated.
