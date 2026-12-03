"""Unit tests for the isolated PostgreSQL checkpoint RPC adapter."""

from unittest.mock import MagicMock, Mock

import pytest

from app.audit_checkpoint_database import PostgresCheckpointDatabase


@pytest.fixture(autouse=True)
def mock_role_verification_for_unit_engines(monkeypatch):
    from app import audit_checkpoint_database

    monkeypatch.setattr(
        audit_checkpoint_database,
        "verify_checkpoint_worker_database_role",
        lambda engine: "agency_os_checkpoint_worker_local",
    )


def _connection_with_result(result):
    connection = MagicMock()
    execution = Mock()
    execution.mappings.return_value.one_or_none.return_value = result
    execution.scalar_one.return_value = result
    connection.execute.return_value = execution
    connection.begin.return_value.__enter__.return_value = connection
    return connection


def test_claim_commits_short_rpc_and_returns_only_database_capability_fields():
    row = {
        "event_id": "event-1",
        "org_id": "org-1",
        "chain_sequence": 100,
        "lease_generation": 2,
        "lease_expires_at": "2026-11-30T12:00:00Z",
    }
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    connection = _connection_with_result(row)
    engine.begin.return_value.__enter__.return_value = connection
    database = PostgresCheckpointDatabase(engine)

    result = database.claim(
        worker_id="agency_os_checkpoint_worker_local",
        token_hash=b"t" * 32,
        lease_seconds=120,
    )

    assert result == row
    sql = connection.execute.call_args.args[0].text
    assert "agency_os_checkpoint.claim_audit_checkpoint" in sql
    assert connection.execute.call_args.args[1] == {
        "worker_id": "agency_os_checkpoint_worker_local",
        "token_hash": b"t" * 32,
        "lease_seconds": 120,
    }
    engine.begin.return_value.__exit__.assert_called_once()


def test_snapshot_uses_repeatable_read_and_closes_transaction_before_return():
    row = {
        "org_id": "org-1",
        "event_created_at": "2026-11-30T11:00:00Z",
        "checkpoint_sequence": 105,
        "checkpoint_hash": b"h" * 32,
        "head_sequence": 105,
        "head_hash": b"h" * 32,
        "serialization_version": 1,
        "chain_valid": True,
    }
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    connection = _connection_with_result(row)
    connect_context = engine.connect.return_value
    configured_connection = connect_context.execution_options.return_value
    configured_connection.__enter__.return_value = connection
    database = PostgresCheckpointDatabase(engine)
    claim = {
        "event_id": "event-1",
        "org_id": "org-1",
        "worker_id": "agency_os_checkpoint_worker_local",
        "token_hash": b"t" * 32,
        "lease_generation": 2,
    }

    result = database.verify_snapshot(claim)

    assert result == row
    connect_context.execution_options.assert_called_once_with(
        isolation_level="REPEATABLE READ"
    )
    sql = connection.execute.call_args.args[0].text
    assert "agency_os_checkpoint.verify_audit_checkpoint_snapshot" in sql
    configured_connection.__exit__.assert_called_once()


def test_expired_or_revoked_snapshot_capability_is_reported_as_lease_loss():
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    connection = _connection_with_result(None)
    connect_context = engine.connect.return_value
    configured_connection = connect_context.execution_options.return_value
    configured_connection.__enter__.return_value = connection
    database = PostgresCheckpointDatabase(engine)
    claim = {
        "event_id": "event-1",
        "org_id": "org-1",
        "worker_id": "agency_os_checkpoint_worker_local",
        "token_hash": b"t" * 32,
        "lease_generation": 2,
    }

    try:
        database.verify_snapshot(claim)
    except RuntimeError as exc:
        assert "lease" in str(exc).lower()
    else:
        raise AssertionError("expired capability must fail closed")


def test_completion_and_failure_are_separate_short_transactions():
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    connection = _connection_with_result(True)
    engine.begin.return_value.__enter__.return_value = connection
    database = PostgresCheckpointDatabase(engine)
    claim = {
        "event_id": "event-1",
        "org_id": "org-1",
        "worker_id": "agency_os_checkpoint_worker_local",
        "token_hash": b"t" * 32,
        "lease_generation": 2,
    }

    assert database.complete(claim) is True
    assert connection.execute.call_args.args[0].text.find(
        "agency_os_checkpoint.complete_audit_checkpoint"
    ) >= 0

    connection.execute.return_value.scalar_one.return_value = "pending"
    assert database.fail(
        claim,
        error_code="ProviderTimeout",
        base_retry_seconds=15,
        max_retry_seconds=3600,
    ) == "pending"
    assert "agency_os_checkpoint.fail_audit_checkpoint" in connection.execute.call_args.args[0].text
    assert engine.begin.call_count == 2



def test_environment_factory_requires_checkpoint_login(monkeypatch):
    monkeypatch.setenv(
        "AGENCY_OS_CHECKPOINT_DATABASE_URL",
        "postgresql://agency_os_app:secret@localhost/agency_os",
    )
    with pytest.raises(ValueError, match="agency_os_checkpoint_worker"):
        PostgresCheckpointDatabase.from_environment()


def test_environment_factory_rejects_missing_or_non_postgresql_url(monkeypatch):
    monkeypatch.delenv("AGENCY_OS_CHECKPOINT_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="AGENCY_OS_CHECKPOINT_DATABASE_URL"):
        PostgresCheckpointDatabase.from_environment()

    monkeypatch.setenv(
        "AGENCY_OS_CHECKPOINT_DATABASE_URL",
        "sqlite:///not-allowed.db",
    )
    with pytest.raises(ValueError, match="PostgreSQL"):
        PostgresCheckpointDatabase.from_environment()


def test_environment_factory_builds_only_a_small_checkpoint_role_pool(monkeypatch):
    from app import audit_checkpoint_database

    monkeypatch.setenv(
        "AGENCY_OS_CHECKPOINT_DATABASE_URL",
        "postgresql://agency_os_checkpoint_worker_local:secret@localhost/agency_os",
    )
    engine = Mock()
    engine.dialect.name = "postgresql"
    create_engine = Mock(return_value=engine)
    monkeypatch.setattr(audit_checkpoint_database, "create_engine", create_engine)
    verify_role = Mock()
    monkeypatch.setattr(
        audit_checkpoint_database, "verify_checkpoint_worker_database_role", verify_role
    )

    database = PostgresCheckpointDatabase.from_environment()
    verify_role.assert_called_once_with(engine)

    create_engine.assert_called_once_with(
        "postgresql://agency_os_checkpoint_worker_local:secret@localhost/agency_os",
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=0,
        pool_recycle=1800,
        echo=False,
    )
    database.close()
    engine.dispose.assert_called_once()



def test_checkpoint_database_rejects_non_postgresql_engine():
    engine = Mock()
    engine.dialect.name = "sqlite"

    try:
        PostgresCheckpointDatabase(engine)
    except RuntimeError as exc:
        assert "PostgreSQL" in str(exc)
    else:
        raise AssertionError("non-PostgreSQL engines must be rejected")


@pytest.mark.parametrize(
    "username",
    [
        "agency_os_checkpoint_worker_",
        "agency_os_checkpoint_worker_BAD",
        "agency_os_checkpoint_worker_bad-name",
        "agency_os_checkpoint_worker_" + "x" * 36,
    ],
)
def test_environment_factory_rejects_invalid_checkpoint_instance_login(monkeypatch, username):
    from app import audit_checkpoint_database

    monkeypatch.setenv(
        "AGENCY_OS_CHECKPOINT_DATABASE_URL",
        f"postgresql://{username}:secret@localhost/agency_os",
    )
    create_engine = Mock()
    monkeypatch.setattr(audit_checkpoint_database, "create_engine", create_engine)

    with pytest.raises(ValueError, match="unique agency_os_checkpoint_worker"):
        PostgresCheckpointDatabase.from_environment()

    create_engine.assert_not_called()


def test_claim_rejects_worker_label_that_differs_from_authenticated_login():
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    database = PostgresCheckpointDatabase(engine)

    with pytest.raises(ValueError, match="authenticated database login"):
        database.claim(
            worker_id="agency_os_checkpoint_worker_other",
            token_hash=b"t" * 32,
            lease_seconds=30,
        )

    engine.begin.assert_not_called()
