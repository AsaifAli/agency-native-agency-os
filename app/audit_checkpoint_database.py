"""SQLAlchemy adapter for the isolated audit-checkpoint PostgreSQL RPCs.

The supplied Engine must authenticate as agency_os_checkpoint_worker. This
adapter never falls back to application, worker, or migrator credentials.
"""

from __future__ import annotations

from typing import Mapping

from sqlalchemy import text
from sqlalchemy.engine import Engine


class PostgresCheckpointDatabase:
    """Short-transaction client for the six event-capability RPCs."""

    def __init__(self, engine: Engine) -> None:
        if engine is None:
            raise ValueError("a dedicated checkpoint-worker Engine is required")
        self._engine = engine

    @staticmethod
    def _capability_parameters(claim: Mapping) -> dict:
        required = ("event_id", "worker_id", "token_hash", "lease_generation")
        missing = [key for key in required if key not in claim]
        if missing:
            raise ValueError("checkpoint capability is missing required fields")
        token_hash = claim["token_hash"]
        if not isinstance(token_hash, bytes) or len(token_hash) != 32:
            raise ValueError("checkpoint token hash must be exactly 32 bytes")
        generation = claim["lease_generation"]
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
            raise ValueError("checkpoint lease generation must be a positive integer")
        return {
            "event_id": claim["event_id"],
            "token_hash": token_hash,
            "worker_id": claim["worker_id"],
            "generation": generation,
        }

    def claim(
        self, *, worker_id: str, token_hash: bytes, lease_seconds: int
    ) -> Mapping | None:
        with self._engine.begin() as connection:
            row = connection.execute(
                text("""
                    SELECT *
                      FROM agency_os_checkpoint.claim_audit_checkpoint(
                          :worker_id, :token_hash, :lease_seconds
                      )
                """),
                {
                    "worker_id": worker_id,
                    "token_hash": token_hash,
                    "lease_seconds": lease_seconds,
                },
            ).mappings().one_or_none()
        return dict(row) if row is not None else None

    def renew(self, claim: Mapping, *, lease_seconds: int) -> bool:
        parameters = self._capability_parameters(claim)
        parameters["lease_seconds"] = lease_seconds
        with self._engine.begin() as connection:
            renewed = connection.execute(
                text("""
                    SELECT agency_os_checkpoint.renew_audit_checkpoint(
                        :event_id, :token_hash, :worker_id, :generation,
                        :lease_seconds
                    )
                """),
                parameters,
            ).scalar_one()
        return renewed is True

    def verify_snapshot(self, claim: Mapping) -> Mapping:
        parameters = self._capability_parameters(claim)
        # The RPC itself requires REPEATABLE READ or SERIALIZABLE and recomputes
        # the full audit chain in this one stable database snapshot.
        with self._engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            with connection.begin():
                row = connection.execute(
                    text("""
                        SELECT *
                          FROM agency_os_checkpoint.verify_audit_checkpoint_snapshot(
                              :event_id, :token_hash, :worker_id, :generation
                          )
                    """),
                    parameters,
                ).mappings().one_or_none()
                result = dict(row) if row is not None else None
        if result is None:
            raise RuntimeError(
                "checkpoint lease is expired, revoked, or no longer current"
            )
        return result

    def complete(self, claim: Mapping) -> bool:
        parameters = self._capability_parameters(claim)
        with self._engine.begin() as connection:
            completed = connection.execute(
                text("""
                    SELECT agency_os_checkpoint.complete_audit_checkpoint(
                        :event_id, :token_hash, :worker_id, :generation
                    )
                """),
                parameters,
            ).scalar_one()
        return completed is True

    def fail(
        self,
        claim: Mapping,
        *,
        error_code: str,
        base_retry_seconds: int,
        max_retry_seconds: int,
    ) -> str | None:
        parameters = self._capability_parameters(claim)
        parameters.update({
            "error_code": error_code,
            "base_retry_seconds": base_retry_seconds,
            "max_retry_seconds": max_retry_seconds,
        })
        with self._engine.begin() as connection:
            status = connection.execute(
                text("""
                    SELECT agency_os_checkpoint.fail_audit_checkpoint(
                        :event_id, :token_hash, :worker_id, :generation,
                        :error_code, :base_retry_seconds, :max_retry_seconds
                    )
                """),
                parameters,
            ).scalar_one()
        return status
