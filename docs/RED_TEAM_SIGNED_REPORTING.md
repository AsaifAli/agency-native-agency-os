# Red Team signed reporting

The API can generate a sanitized technical or executive report for a terminal
Red Team assessment:

`GET /v1/orgs/{org_id}/red-team/assessments/{assessment_id}/report?workspace_id={workspace_id}&report_type=technical`

Use `report_type=executive` for an aggregate-only report. Both variants are
restricted to workspace review roles that can read assessment artifacts.
Only `synthetic` and `public` assessment data are eligible.

## Signing configuration

Configure these API-process secrets through the approved secret manager:

- `RED_TEAM_REPORT_SIGNING_KEY_ID`: stable key identifier, maximum 64 chars.
- `RED_TEAM_REPORT_SIGNING_PRIVATE_KEY_B64`: base64-encoded 32-byte Ed25519
  private seed. This key is separate from every runner-attestation key.

The private key is never returned. The response contains the report, SHA-256
digest, key ID and detached Ed25519 signature. Verifiers MUST pin both the
expected key ID and corresponding public key from an independently trusted
configuration; never trust a public key supplied by the report itself.

A verifier reconstructs canonical bytes using UTF-8 JSON with sorted keys,
compact separators and no NaN/Infinity values, then verifies the SHA-256 digest
and Ed25519 signature. The verification helper requires both the pinned key ID
and pinned public key explicitly.

## Evidence and privacy

Technical reports include only evidence references whose exact object versions
are currently indexed as verified and are not past retention, unless a legal
hold applies. They do not embed evidence bytes. PII is redacted by the Data
Protection Gateway; text that trips secret detection is omitted. Executive
reports contain aggregate counts and do not include technical findings,
attempt details or evidence references.

Each generation writes an append-only audit event containing report type,
digest, signing key ID and schema version. The report body is generated on
demand and is not itself retained as a database artifact. If an immutable
archive is required, store the signed response through a separately approved
private artifact workflow; do not write directly to object storage from the API.

## Operational boundary

Missing or invalid signing configuration fails closed with HTTP 503. This
endpoint does not grant release clearance, approve deployment, or enable
production scanning. A signature proves integrity and possession of the
configured signing key; verifiers must separately trust the pinned public key
and key-rotation policy.
