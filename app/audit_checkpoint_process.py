"""Lifecycle boundary for the isolated audit-checkpoint process.

Provider construction belongs to the deployment-specific entrypoint. This
module owns signal-driven shutdown and consumer cleanup once dependencies have
been explicitly constructed and validated by that entrypoint.
"""

from __future__ import annotations

import signal
from contextlib import contextmanager
from threading import Event
from typing import Any, Iterator

from app.audit_checkpoint_worker import run_audit_checkpoint_worker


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
        for signum, previous in reversed(installed):
            signal_module.signal(signum, previous)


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
    select a provider or create credentials. The database adapter must expose
    close() so the dedicated checkpoint-role pool is always disposed.
    """
    close_database = getattr(database, "close", None)
    if not callable(close_database):
        raise TypeError("checkpoint database adapter must provide close()")

    try:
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
