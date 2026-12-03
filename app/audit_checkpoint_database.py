"""SQLAlchemy adapter for the isolated audit-checkpoint PostgreSQL RPCs.

The supplied Engine must authenticate as a unique checkpoint worker login
that inherits only the checkpoint capability role. The session identity is
bound to every database RPC; runtime and migrator credentials are never used.
"""

from __future__ import annotations

import os
import re
from typing import Mapping

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from app.audit_checkpoint_errors import CheckpointLeaseLost


class PostgresCheckpointDatabase:
    """Short-transaction client for the six event-capability RPCs."""

    def __init__(self, engine: Engine) -> None:
        if engine is None:
            raise ValueError("a dedicated checkpoint-worker Engine is required")
        if getattr(getattr(engine, "dialect", None), "name", None) != "postgresql":
            raise RuntimeError("audit checkpoint worker requires PostgreSQL")
        self.worker_id = verify_checkpoint_worker_database_role(engine)
        self._engine = engine

    @classmethod
    def from_environment(cls) -> "PostgresCheckpointDatabase":
        """Create the adapter only from the dedicated checkpoint login URL."""
        database_url = os.getenv("AGENCY_OS_CHECKPOINT_DATABASE_URL")
        if not database_url:
            raise RuntimeError("AGENCY_OS_CHECKPOINT_DATABASE_URL is required")
        parsed = make_url(database_url)
        if parsed.get_backend_name() != "postgresql":
            raise ValueError("checkpoint database URL must use PostgreSQL")
        if not parsed.username or re.fullmatch(r"agency_os_checkpoint_worker_[a-z0-9][a-z0-9_]{0,34}", parsed.username) is None:
            raise ValueError(
                "checkpoint database URL must use a unique agency_os_checkpoint_worker_<instance> login"
            )
        engine = create_engine(
            database_url,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=0,
            pool_recycle=1800,
            echo=False,
        )
        try:
            return cls(engine)
        except Exception:
            engine.dispose()
            raise

    def close(self) -> None:
        """Dispose the small dedicated connection pool during worker shutdown."""
        self._engine.dispose()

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
        if self.worker_id is not None and worker_id != self.worker_id:
            raise ValueError("checkpoint worker_id must match the authenticated database login")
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
            raise CheckpointLeaseLost(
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
        if status is None:
            raise CheckpointLeaseLost(
                "checkpoint failure transition was rejected by its lease fence"
            )
        return status


def verify_checkpoint_worker_database_role(engine: Engine) -> str:
    """Fail closed unless session_user is a unique, least-privilege checkpoint login."""
    if engine.dialect.name != "postgresql":
        raise RuntimeError("checkpoint role verification requires PostgreSQL")
    with engine.connect() as connection:
        role = connection.execute(text("""
            SELECT session_user, current_user, role.rolcanlogin,
                   role.rolsuper, role.rolcreatedb, role.rolcreaterole,
                   role.rolinherit, role.rolbypassrls,
                   pg_catalog.pg_has_role(session_user, 'agency_os_app', 'MEMBER') AS app_member,
                   pg_catalog.pg_has_role(session_user, 'agency_os_worker', 'MEMBER') AS worker_member,
                   pg_catalog.pg_has_role(session_user, 'agency_os_migrator', 'MEMBER') AS migrator_member,
                   pg_catalog.pg_has_role(session_user, 'agency_os_checkpoint_worker', 'MEMBER') AS checkpoint_member
              FROM pg_catalog.pg_roles AS role
             WHERE role.rolname = session_user
        """)).mappings().one_or_none()
        if (
            role is None
            or re.fullmatch(
                r"agency_os_checkpoint_worker_[a-z0-9][a-z0-9_]{0,34}",
                str(role["session_user"]),
            ) is None
            or role["current_user"] != role["session_user"]
            or role["rolcanlogin"] is not True
            or role["rolinherit"] is not True
            or role["checkpoint_member"] is not True
            or any(role[key] for key in (
                "rolsuper", "rolcreatedb", "rolcreaterole",
                "rolbypassrls", "app_member", "worker_member", "migrator_member",
            ))
        ):
            raise RuntimeError("database connection is not the isolated checkpoint worker role")

        schemas = connection.execute(text("""
            SELECT
                pg_catalog.has_schema_privilege(session_user, 'public', 'USAGE') AS public_usage,
                pg_catalog.has_schema_privilege(session_user, 'public', 'CREATE') AS public_create,
                pg_catalog.has_schema_privilege(session_user, 'agency_os_private', 'USAGE') AS private_usage,
                pg_catalog.has_schema_privilege(session_user, 'agency_os_private', 'CREATE') AS private_create,
                pg_catalog.has_schema_privilege(session_user, 'agency_os_checkpoint', 'USAGE') AS checkpoint_usage,
                pg_catalog.has_schema_privilege(session_user, 'agency_os_checkpoint', 'CREATE') AS checkpoint_create
        """)).mappings().one()
        if (
            schemas["public_usage"]
            or schemas["public_create"]
            or schemas["private_usage"]
            or schemas["private_create"]
            or not schemas["checkpoint_usage"]
            or schemas["checkpoint_create"]
        ):
            raise RuntimeError("checkpoint worker schema privileges differ from the reviewed policy")

        direct_table_access = connection.execute(text("""
            SELECT COALESCE(bool_or(
                pg_catalog.has_table_privilege(
                    session_user, relation.oid, privilege.privilege_name
                )
            ), false)
              FROM pg_catalog.pg_class AS relation
              JOIN pg_catalog.pg_namespace AS namespace
                ON namespace.oid = relation.relnamespace
              CROSS JOIN (
                  VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                         ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
              ) AS privilege(privilege_name)
             WHERE namespace.nspname = 'agency_os_checkpoint'
               AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
        """)).scalar_one()
        direct_sequence_access = connection.execute(text("""
            SELECT COALESCE(bool_or(
                pg_catalog.has_sequence_privilege(
                    session_user, relation.oid, privilege.privilege_name
                )
            ), false)
              FROM pg_catalog.pg_class AS relation
              JOIN pg_catalog.pg_namespace AS namespace
                ON namespace.oid = relation.relnamespace
              CROSS JOIN (
                  VALUES ('USAGE'), ('SELECT'), ('UPDATE')
              ) AS privilege(privilege_name)
             WHERE namespace.nspname = 'agency_os_checkpoint'
               AND relation.relkind = 'S'
        """)).scalar_one()
        if direct_table_access or direct_sequence_access:
            raise RuntimeError("checkpoint worker must use RPCs without direct table or sequence access")

        functions = set(connection.execute(text("""
            SELECT procedure.proname
              FROM pg_catalog.pg_proc AS procedure
              JOIN pg_catalog.pg_namespace AS namespace
                ON namespace.oid = procedure.pronamespace
             WHERE namespace.nspname = 'agency_os_checkpoint'
               AND pg_catalog.has_function_privilege(
                   session_user, procedure.oid, 'EXECUTE'
               )
        """)).scalars().all())
        expected = {
            "claim_audit_checkpoint",
            "renew_audit_checkpoint",
            "read_audit_checkpoint_material",
            "complete_audit_checkpoint",
            "fail_audit_checkpoint",
            "verify_audit_checkpoint_snapshot",
            "read_audit_checkpoint_created_at",
        }
        if functions != expected:
            raise RuntimeError("checkpoint worker RPC grants differ from the reviewed allowlist")

        function_security = connection.execute(text("""
            SELECT procedure.proname, procedure.prosecdef,
                   pg_catalog.pg_get_userbyid(procedure.proowner) AS owner,
                   procedure.proconfig
              FROM pg_catalog.pg_proc AS procedure
              JOIN pg_catalog.pg_namespace AS namespace
                ON namespace.oid = procedure.pronamespace
             WHERE namespace.nspname = 'agency_os_checkpoint'
        """)).mappings().all()
        if (
            len(function_security) != len(expected)
            or any(row["prosecdef"] is not True for row in function_security)
            or any(row["owner"] != "agency_os_migrator" for row in function_security)
            or any(
                "search_path=pg_catalog, public, agency_os_private"
                not in (row["proconfig"] or [])
                for row in function_security
            )
        ):
            raise RuntimeError("checkpoint worker RPC security properties differ from policy")
        return str(role["session_user"])
