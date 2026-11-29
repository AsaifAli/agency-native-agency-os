# Shared user identity directory — privacy and access review

**Review date:** 2026-11-29  
**Status:** Implemented and CI-verified on `main`; residual targeted-probing risk remains. This is not a compliance assessment.

## Scope and data classification

The shared PostgreSQL `public.users` table contains internal identity fields: `id`, `email`, `display_name`, `active`, `oidc_issuer`, and `oidc_subject`. It is intentionally not a client/workspace-owned business table because one provisioned person may hold memberships in more than one organization. Authentication must resolve the human identity before human RLS context can be established.

## Database privilege boundary

The migration `b2c3d4e5f6a7_restrict_user_identity_mutations` originally allowed API SELECT and column-level OIDC binding updates. The follow-up migration `a7d9c2e4f610_restrict_user_identity_reads` removes those broad privileges and exposes only narrow database functions.

| Principal | Direct SELECT | INSERT | UPDATE | DELETE | Identity functions |
|---|---:|---:|---:|---:|---|
| `agency_os_app` | No | No | No | No | EXECUTE on five exact functions |
| `agency_os_worker` | No | No | No | No | No EXECUTE |
| `PUBLIC` | No | No | No | No | No EXECUTE |

The five API functions are:

1. `lookup_user_by_email(text)` — exact normalized email match, one row maximum.
2. `lookup_active_user_by_id(text)` — exact active-user ID match, one row maximum.
3. `lookup_user_by_oidc_subject(text, text)` — exact issuer/subject match, one row maximum.
4. `lock_user_by_email(text)` — exact email match with a row lock for safe OIDC linking.
5. `bind_user_oidc_identity(text, text, text)` — atomic update of an active, currently unbound identity; returns a boolean and cannot change email, display name, activation state or primary key.

All five are `SECURITY DEFINER`, owned by `agency_os_migrator`, pin `pg_catalog` first in `search_path`, and schema-qualify the `public.users` relation. The migration revokes table privileges from the API, worker and PUBLIC, and revokes the historical OIDC column-update grants. The downgrade refuses to restore broad identity reads.

## Application access paths

- API authentication resolves the caller through the exact email or active-ID functions. Browser-session and development-token paths preserve active-user checks.
- OIDC linking resolves by exact issuer/subject or locks the exact pre-provisioned email match. Binding is performed by the database function; the API role has no direct UPDATE privilege.
- Workspace-grant creation resolves the active target by exact ID and still relies on the protected grant operation's authorization checks.
- `GET /v1/auth/me` returns only the authenticated user's own identity fields and membership IDs/roles. There is no global user-list endpoint.
- The development token endpoint remains disabled in production.
- The worker database role cannot read `public.users` or execute any of the identity functions.

## Verification evidence

GitHub Actions run [46250384521](https://github.com/AsaifAli/agency-native-agency-os/actions/runs/46250384521) completed successfully on commit `10891a0ace6ac664e14a98f2ed99e30da07718f6`:

- 740 backend and PostgreSQL integration tests passed.
- PostgreSQL 16 disposable-database migration graph validation and full upgrade passed.
- PostgreSQL privilege tests verify direct API SELECT/UPDATE denial, exact lookup function execution, worker denial, successful OIDC binding, refusal to rebind, and preservation of primary identity fields.
- OIDC integration tests exercise the function-backed lookup and binding path with human RLS context.
- Frontend type-check/production build, Python compilation and hardened API/worker image verification passed.

This evidence is CI-only. No production database privileges or user records were changed.

## Residual risk and next controls

The API role can call the exact email lookup function with a candidate address. This is substantially narrower than table-wide SELECT and does not permit bulk directory queries, but a compromised API process could still probe candidate email addresses. The function is not a per-human tenant boundary; it is a pre-authentication identity resolver.

Further defense-in-depth work may include stronger per-source rate limiting and audit for identity resolution, generic external error behavior, and review of every future pre-auth identity path. Do not add a global user-list function or grant table-wide SELECT to simplify application queries.

The shared identity table remains outside tenant RLS by design. This review does not establish compliance, live identity-provider security, or production readiness.
