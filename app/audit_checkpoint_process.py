"""Lifecycle boundary for the isolated audit-checkpoint process.

Signal registration and provider construction belong to the deployment-specific
entrypoint. This module owns the consumer lifecycle: it delegates to the bounded
coordinator and always disposes the dedicated database pool before process exit.
"""

from __future__ import annotations

from threading import Event
from typing import Any

from app.audit_checkpoint_worker import run_audit_checkpoint_worker


def run_checkpoint_process(
    *,
    stop_event: Event,
    worker_id: str,
    database: Any,
    signer: Any,
    verifier: Any,
    key_registry: Any,
    store: Any,
    signing_key_id: str,
    signature_algorithm: str,
    **worker_options: Any,
) -> None:
    """Run the isolated consumer and dispose its DB pool on every exit path.

    The database adapter must expose an explicit close() method. Requiring
    disposal here prevents a standalone entrypoint from leaving checkpoint-role
    connections alive after shutdown or failure.
    """
    close_database = getattr(database, "close", None)
    if not callable(close_database):
        raise TypeError("checkpoint database adapter must provide close()")

    try:
        run_audit_checkpoint_worker(
            stop_event=stop_event,
            worker_id=worker_id,
            database=database,
            signer=signer,
            verifier=verifier,
            key_registry=key_registry,
            store=store,
            signing_key_id=signing_key_id,
            signature_algorithm=signature_algorithm,
            **worker_options,
        )
    finally:
        close_database()
