# Shared user identity directory — privacy and access review

**Review date:** 2026-11-29  
**Scope:** PostgreSQL `public.users`, API and worker database roles, OIDC account linking, authenticated identity response, and founder-controlled workspace grants.  
**Status:** Reviewed; defense-in-depth improvement remains open. This is not a compliance assessment.

## Data and access boundary

The shared `users` table contains the internal identity fields `id`, `email`, `display_name`, `active`, `oidc_issuer`, and `oidc_subject`. It is intentionally not a client/workspace-owned business table: a single provisioned user may hold memberships in more than one organization.

The migration `b2c3d4e5f6a7_restrict_user_identity_mutations` establishes the following PostgreSQL privileges:

| Principal | SELECT | INSERT | UPDATE | DELETE |
|---|---:|---:|---:|---:|
| `agency_os_app` | Yes, table-wide | No | Only `oidc_issuer`, `oidc_subject` | No |
| `agency_os_worker` | No | No | No | No |
| `PUBLIC` | No | No | No | No |

PostgreSQL CI tests verify these grants and verify that the API cannot change email, display name, activation state, or identity primary key. The downgrade deliberately refuses to restore broader mutation privileges.

## Application access paths reviewed

- OIDC linking resolves a pre-provisioned identity by exact issuer/subject or exact verified email. It does not create users or memberships automatically. It establishes the human RLS context before querying memberships.
- `GET /v1/auth/me` returns only the authenticated user's own identity fields and their organization membership IDs/roles. It does not return a global user directory.
- The development token endpoint is disabled when `APP_ENV=production` or development auth is disabled.
- Workspace-grant creation requires explicit Founder Authority, a single-use approved permission-change action, an active target user, and an active membership in the same organization. A non-member target receives a uniform not-found response.
- The worker database role cannot read the shared identity directory.

## Residual risk

The API role still has table-wide `SELECT` on `public.users`. The reviewed application routes use exact identity lookups and do not expose a user-list endpoint, but the database privilege itself does not prevent a compromised API credential, SQL injection, or a future unsafe query from enumerating the shared identity directory. The table is not protected by tenant RLS because authentication must resolve a user before a human RLS identity exists.

This is a defense-in-depth gap, not evidence of a currently observed unauthenticated user-enumeration route.

## Recommended hardening

1. Replace API table-wide `SELECT` with narrowly scoped, audited identity lookup functions (for example, exact OIDC subject lookup, exact verified-email linking lookup, current-user lookup, and active same-org member existence check).
2. Implement each function as a carefully reviewed `SECURITY DEFINER` routine with `pg_catalog` first in a pinned `search_path`, strict input validation, narrow returned columns, and no wildcard/list operation.
3. Revoke table-wide API `SELECT`; grant only `EXECUTE` on the required functions. Keep user creation, deactivation, and primary identity changes on the trusted provisioning path.
4. Add PostgreSQL integration tests proving each lookup returns only the exact requested identity, cross-org/non-member checks disclose no identity details, the API cannot run arbitrary `SELECT` on `users`, and the worker remains unable to access the table.
5. Verify SQLAlchemy identity loading and OIDC concurrency behavior against PostgreSQL before release.

Do not apply this privilege cutover until all call sites have been migrated and the complete PostgreSQL test suite passes. No database privileges or production data were changed as part of this review.
