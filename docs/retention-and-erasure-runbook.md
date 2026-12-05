# Retention, erasure and restore runbook

This runbook describes the current application-owned deletion boundary. It is
not a legal opinion or a compliance attestation.

## What a completed deletion means

A `data_deletion_requests` row reaches `completed` only after its registered
application-database adapter has committed the exact target mutation, receipt
digest and audit event in one transaction. The receipt is bound to the request,
organization, workspace, target, policy version and effect. The status API
returns `completion_scope=application_database_target_only` and
`external_stores_verified=false`.

Artifact object bytes use the separate founder-approved, exact-version
artifact deletion flow. Provider Vault credentials use the existing credential
revocation/archive worker. Neither flow is silently represented as part of a
session-metadata or tool-payload deletion receipt.

## Before enabling real deletion

1. Confirm the legal hold and retention policy for the affected workspace.
2. Confirm the founder approval binds the exact target, request key, reason and
   policy version.
3. Confirm a tested backup and a recovery point exist before destructive work.
4. Confirm each configured object store, provider vault, logs/traces sink and
   backup provider has a reviewed deletion/retention adapter and receipt format.
5. Do not mark an external target deleted based only on a successful API
   request; require a provider receipt or a verified follow-up read.

## Backup and restore boundary

The application database cannot erase an older backup or an independently
stored log/trace copy. The current deletion ledger is in the same database and
is not, by itself, sufficient to prevent an older backup from resurrecting
records.

Until an independently retained deletion-tombstone export and restore
reconciliation adapter are configured and tested:

- keep restored environments isolated from users, workers and external
  integrations;
- restore the database and required object-store versions into a quarantine
  environment;
- obtain the authoritative deletion/retention ledger from the independent
  backup/audit system;
- replay approved deletion tombstones and legal holds before reopening access;
- verify object-store exact-version deletions and provider-side revocations;
- record reconciliation evidence and founder sign-off;
- do not reopen the environment if the authoritative ledger or receipts are
  unavailable.

## Backup retention configuration

Set and document retention separately for PostgreSQL backups, WAL archives,
object-store versions, application logs, traces and provider-side audit records.
Use encryption, least-privilege access, immutable retention where required, and
periodic restore tests. Never claim backup deletion until the backup provider
confirms expiry/deletion and the recovery process has been checked for
resurrection.

## Recovery and failure handling

Deletion jobs are idempotent, workspace-scoped and bounded. They retry with
exponential delay up to five attempts, then enter `manual_review`. Never
manually reset a request to queued or clear a legal hold to make a job pass.
Investigate the safe error code, preserve audit evidence, repair the registered
adapter, and use a new founder-approved request only when policy permits.

## Current limitations

The OS does not yet have configured external adapters for offsite backup
tombstone export/replay, generic logs/traces erasure, or provider-wide/client-wide
erasure. Until those adapters are built and tested against the actual providers,
the system reports those stores as unverified and must not claim global erasure.
