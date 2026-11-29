"""Lifecycle boundary for the isolated audit-checkpoint process.

Provider construction belongs to the deployment-specific entrypoint. This
module owns dependency validation, signal-driven shutdown and consumer cleanup
once dependencies have been explicitly constructed by that entrypoint.
"""

from __future__ import annotations

import logging
import signal
import sys
from contextlib import contextmanager
from threading import Event
from typing import Any, Iterator

from app.audit_checkpoint_worker import run_audit_checkpoint_worker

logger = logging.getLogger(__name__)


@contextmanager
def checkpoint_signal_handlers(
    stop_event: Event, *, signal_module: Any = signal
) -> Iterator[None]:
    """Translate SIGINT/SIGTERM into a cooperative stop request.

    Previous handlers are restored even when registration is only partially
    successful or the worker exits with an exception. Registration must happen
    on the process main thread, as required by Python's signal module.
    """
    set_stop = getattr(stop_event, "set", None)
    if not callable(set_stop):
        raise TypeError("checkpoint stop_event must provide set()")

    def request_stop(_signum: int, _frame: Any) -> None:
        set_stop()

    installed: list[tuple[int, Any]] = []
    try:
        for signum in (signal_module.SIGINT, signal_module.SIGTERM):
            previous = signal_module.signal(signum, request_stop)
            installed.append((signum, previous))
        yield
    finally:
        active_exception = sys.exc_info()[1]
        restore_errors: list[BaseException] = []
        for signum, previous in reversed(installed):
            try:
                signal_module.signal(signum, previous)
            except BaseException as exc:
                # Attempt every restoration even if one signal registration
                # cannot be restored. Preserve an active worker exception.
                restore_errors.append(exc)

        if restore_errors:
            if active_exception is None:
                raise restore_errors[0]
            for error in restore_errors:
                add_note = getattr(active_exception, "add_note", None)
                if callable(add_note):
                    add_note(
                        "Checkpoint signal-handler restoration also failed "
                        f"({type(error).__name__})."
                    )
                logger.error(
                    "Could not restore checkpoint signal handler; error_type=%s",
                    type(error).__name__,
                )


def _require_callable(value: Any, *, dependency: str, method: str) -> None:
    if not callable(getattr(value, method, None)):
        raise TypeError(
            f"checkpoint {dependency} adapter must provide {method}()"
        )


def validate_checkpoint_process_dependencies(
    *,
    stop_event: Any,
    worker_id: str,
    database: Any,
    signer: Any,
    verifier: Any,
    key_registry: Any,
    store: Any,
    signing_key_id: str,
    signature_algorithm: str,
) -> None:
    """Fail closed before worker startup if an injected adapter is incomplete."""
    for method in ("is_set", "set", "wait"):
        _require_callable(stop_event, dependency="stop_event", method=method)

    if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 160:
        raise ValueError("checkpoint worker_id must contain 1 to 160 characters")
    if not isinstance(signing_key_id, str) or not signing_key_id.strip():
        raise ValueError("checkpoint signing_key_id is required")
    if (
        not isinstance(signature_algorithm, str)
        or not signature_algorithm.strip()
    ):
        raise ValueError("checkpoint signature_algorithm is required")

    for method in ("claim", "renew", "verify_snapshot", "complete", "fail"):
        _require_callable(database, dependency="database", method=method)
    _require_callable(signer, dependency="signer", method="sign")
    _require_callable(verifier, dependency="verifier", method="verify")
    _require_callable(key_registry, dependency="key_registry", method="resolve")
    for method in ("put_if_absent_monotonic", "get", "list_for_org"):
        _require_callable(store, dependency="store", method=method)

    signer_algorithm = getattr(signer, "algorithm", None)
    if signer_algorithm != signature_algorithm:
        raise ValueError(
            "checkpoint signer algorithm does not match configured signature_algorithm"
        )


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

    Provider dependencies must be explicitly injected; this module does not
    select a provider or create credentials. Startup validation and worker
    execution share one cleanup boundary so an invalid adapter cannot leak the
    dedicated checkpoint-role pool.
    """
    close_database = getattr(database, "close", None)
    if not callable(close_database):
        raise TypeError("checkpoint database adapter must provide close()")

    try:
        validate_checkpoint_process_dependencies(
            stop_event=stop_event,
            worker_id=worker_id,
            database=database,
            signer=signer,
            verifier=verifier,
            key_registry=key_registry,
            store=store,
            signing_key_id=signing_key_id,
            signature_algorithm=signature_algorithm,
        )
        with checkpoint_signal_handlers(stop_event):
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
