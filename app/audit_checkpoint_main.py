"""Executable composition root for the isolated audit-checkpoint worker.

Concrete signer, verifier, trusted-key registry and immutable-store adapters are
provided by an explicitly reviewed deployment module. No local or in-memory
provider is selected as a production fallback.
"""
from __future__ import annotations

import importlib
import logging
import os
from collections.abc import Mapping
from threading import Event
from typing import Any

from app.audit_checkpoint_database import PostgresCheckpointDatabase
from app.audit_checkpoint_process import run_checkpoint_process
from app.log_sanitization import configure_log_redaction

logger = logging.getLogger(__name__)

_REQUIRED_ADAPTERS = {
    "signer",
    "verifier",
    "key_registry",
    "store",
    "signing_key_id",
    "signature_algorithm",
}
_ALLOWED_FACTORY_KEYS = _REQUIRED_ADAPTERS | {"worker_options"}


def _load_adapter_factory():
    """Load only an explicitly configured, trusted deployment factory."""
    target = os.getenv("AGENCY_OS_CHECKPOINT_ADAPTER_FACTORY", "").strip()
    if not target or ":" not in target:
        raise RuntimeError(
            "AGENCY_OS_CHECKPOINT_ADAPTER_FACTORY must name a trusted "
            "module:callable provider factory"
        )
    module_name, attribute_name = target.split(":", 1)
    if (
        not module_name
        or not attribute_name
        or any(not part.isidentifier() for part in module_name.split("."))
        or not attribute_name.isidentifier()
    ):
        raise ValueError("checkpoint adapter factory path is invalid")

    module = importlib.import_module(module_name)
    factory = getattr(module, attribute_name, None)
    if not callable(factory):
        raise TypeError("checkpoint adapter factory must be callable")
    return factory


def _build_provider_dependencies() -> dict[str, Any]:
    factory = _load_adapter_factory()
    dependencies = factory()
    if not isinstance(dependencies, Mapping):
        raise TypeError("checkpoint adapter factory must return a mapping")
    keys = set(dependencies)
    missing = _REQUIRED_ADAPTERS - keys
    unexpected = keys - _ALLOWED_FACTORY_KEYS
    if missing:
        raise ValueError(
            "checkpoint adapter factory is missing required dependencies: "
            + ", ".join(sorted(missing))
        )
    if unexpected:
        raise ValueError(
            "checkpoint adapter factory returned unsupported fields: "
            + ", ".join(sorted(unexpected))
        )

    worker_options = dependencies.get("worker_options", {})
    if not isinstance(worker_options, Mapping):
        raise TypeError("checkpoint worker_options must be a mapping")
    allowed_worker_options = {
        "poll_interval_seconds",
        "lease_seconds",
        "heartbeat_interval_seconds",
        "batch_size",
    }
    unsupported_worker_options = set(worker_options) - allowed_worker_options
    if unsupported_worker_options:
        raise ValueError(
            "checkpoint worker_options contain unsupported fields: "
            + ", ".join(sorted(unsupported_worker_options))
        )

    result = {key: dependencies[key] for key in _REQUIRED_ADAPTERS}
    result["worker_options"] = dict(worker_options)
    return result


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    configure_log_redaction()

    # Construct and validate the external adapters before opening a database
    # pool. Missing provider configuration therefore fails without DB access.
    # Provider exceptions can contain credentials or request URLs; never emit
    # their messages or chained tracebacks to process logs.
    try:
        provider = _build_provider_dependencies()
    except Exception as exc:
        logger.error(
            "Checkpoint provider initialization failed; error_type=%s",
            type(exc).__name__,
        )
        raise RuntimeError(
            "checkpoint provider initialization failed; verify "
            "AGENCY_OS_CHECKPOINT_ADAPTER_FACTORY"
        ) from None

    try:
        database = PostgresCheckpointDatabase.from_environment()
    except Exception as exc:
        logger.error(
            "Checkpoint database initialization failed; error_type=%s",
            type(exc).__name__,
        )
        raise RuntimeError(
            "checkpoint database initialization failed; verify "
            "AGENCY_OS_CHECKPOINT_DATABASE_URL"
        ) from None

    worker_id = database.worker_id
    logger.info("Starting isolated audit-checkpoint worker: worker_id=%s", worker_id)

    run_checkpoint_process(
        stop_event=Event(),
        worker_id=worker_id,
        database=database,
        signer=provider["signer"],
        verifier=provider["verifier"],
        key_registry=provider["key_registry"],
        store=provider["store"],
        signing_key_id=provider["signing_key_id"],
        signature_algorithm=provider["signature_algorithm"],
        **provider["worker_options"],
    )


if __name__ == "__main__":
    main()
