"""Recoverable, tenant-scoped cleanup for revoked Anthropic Vault credentials."""
from __future__ import annotations

import logging

from sqlalchemy import text

logger = logging.getLogger(__name__)


def cleanup_pending_mcp_vault_credentials(
    session_factory,
    *,
    runtime,
    worker_id: str,
    limit: int = 10,
) -> int:
    """Archive exact persisted provider IDs and commit OS state only after verification.

    Provider calls run outside database transactions. Claims are durable and leased;
    an interrupted worker is recovered when the lease expires.
    """
    if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 160:
        raise ValueError("worker_id must contain 1 to 160 characters")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
        raise ValueError("limit must be an integer between 1 and 10")

    completed = 0
    for _ in range(limit):
        with session_factory() as db:
            get_bind = getattr(db, "get_bind", None)
            if get_bind is None or get_bind().dialect.name != "postgresql":
                return completed
            row = db.execute(
                text("""
                    SELECT credential_id, vault_id, provider_credential_id
                    FROM agency_os_private.claim_mcp_vault_cleanup(
                        :worker_id, 1, 300
                    )
                """),
                {"worker_id": worker_id},
            ).mappings().first()
            claim = dict(row) if row is not None else None
            db.commit()
        if claim is None:
            break

        credential_id = claim["credential_id"]
        vault_id = claim["vault_id"]
        provider_id = claim["provider_credential_id"]
        try:
            # Fresh provider read -> archive exact ID if needed -> fresh read.
            runtime.archive_vault_credential(vault_id, provider_id)
        except Exception:
            logger.warning(
                "Anthropic Vault cleanup failed; credential_id=%s", credential_id,
            )
            with session_factory() as db:
                recorded = db.execute(
                    text("""
                        SELECT agency_os_private.fail_mcp_vault_cleanup(
                            :credential_id, :provider_id, :worker_id, 'PROVIDER_ARCHIVE_FAILED'
                        )
                    """),
                    {
                        "credential_id": credential_id,
                        "provider_id": provider_id,
                        "worker_id": worker_id,
                    },
                ).scalar_one()
                if recorded is not True:
                    db.rollback()
                    raise RuntimeError("OS rejected the Vault cleanup retry transition")
                db.commit()
            continue

        with session_factory() as db:
            recorded = db.execute(
                text("""
                    SELECT agency_os_private.complete_mcp_vault_cleanup(
                        :credential_id, :provider_id, :worker_id
                    )
                """),
                {
                    "credential_id": credential_id,
                    "provider_id": provider_id,
                    "worker_id": worker_id,
                },
            ).scalar_one()
            if recorded is not True:
                db.rollback()
                raise RuntimeError(
                    "Provider archival was verified but OS cleanup state could not be committed"
                )
            db.commit()
            completed += 1
    return completed
