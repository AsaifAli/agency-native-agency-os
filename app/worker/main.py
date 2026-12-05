
import logging
import signal
import socket
import threading
import uuid

from app.db import verify_postgres_role, worker_engine
from app.artifact_storage import build_artifact_storage, build_red_team_evidence_storage
from app.clamav_scanner import build_clamav_scanner
from app.config import settings
from app.worker.runner import run_worker
from app.log_sanitization import configure_log_redaction
from app.red_team_attestation import validate_runner_signing_configuration

logger = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    configure_log_redaction()
    if settings.sandbox_runtime_enabled and len(settings.sandbox_hmac_secret or "") < 32:
        raise RuntimeError("Sandbox runtime is enabled but its broker authentication secret is missing or too short")
    if settings.app_env.lower() == "production":
        if settings.process_role != "worker":
            raise RuntimeError("Worker process must use PROCESS_ROLE=worker in production")
        verify_postgres_role(worker_engine, expected_bypassrls=False, require_rls=True, expected_role="agency_os_worker")

    stop_event = threading.Event()

    def request_shutdown(signum, frame) -> None:
        logger.info("Shutdown signal received: signal=%s", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)

    hostname = socket.gethostname()[:100]
    worker_id = f"{hostname}:{uuid.uuid4().hex}"

    logger.info("Starting worker process: worker_id=%s", worker_id)

    try:
        validate_runner_signing_configuration(
            runner_id=settings.red_team_runner_id,
            key_id=settings.red_team_runner_key_id,
            private_key_b64=settings.red_team_runner_private_key_b64,
            trusted_runner_keys_json=settings.red_team_trusted_runner_keys_json,
            runner_image_digest=settings.red_team_runner_image_digest,
            toolchain_digest=settings.red_team_toolchain_digest,
        )
        evidence_storage = build_red_team_evidence_storage(settings)
        artifact_scanner = build_clamav_scanner(settings)
        artifact_storage = build_artifact_storage(settings)
        run_worker(
            stop_event=stop_event,
            worker_id=worker_id,
            red_team_evidence_storage=evidence_storage,
            artifact_storage=artifact_storage,
            artifact_scanner=artifact_scanner,
        )
    except Exception:
        logger.exception("Worker process terminated due to an error")
        raise
    finally:
        logger.info("Disposing worker database engine")
        worker_engine.dispose()


if __name__ == "__main__":
    main()
