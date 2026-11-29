"""Unit tests for the isolated PostgreSQL checkpoint RPC adapter."""

from unittest.mock import Mock, call

from app.audit_checkpoint_database import PostgresCheckpointDatabase


def _connection_with_result(result):
    connection = Mock()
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
    engine = Mock()
    connection = _connection_with_result(row)
    engine.begin.return_value.__enter__.return_value = connection
    database = PostgresCheckpointDatabase(engine)

    result = database.claim(
        worker_id="checkpoint-worker-1",
        token_hash=b"t" * 32,
        lease_seconds=120,
    )

    assert result == row
    sql = connection.execute.call_args.args[0].text
    assert "agency_os_checkpoint.claim_audit_checkpoint" in sql
    assert connection.execute.call_args.args[1] == {
        "worker_id": "checkpoint-worker-1",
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
    engine = Mock()
    connection = _connection_with_result(row)
    connect_context = engine.connect.return_value
    configured_connection = connect_context.execution_options.return_value
    configured_connection.__enter__.return_value = connection
    database = PostgresCheckpointDatabase(engine)
    claim = {
        "event_id": "event-1",
        "org_id": "org-1",
        "worker_id": "checkpoint-worker-1",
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
    engine = Mock()
    connection = _connection_with_result(None)
    connect_context = engine.connect.return_value
    configured_connection = connect_context.execution_options.return_value
    configured_connection.__enter__.return_value = connection
    database = PostgresCheckpointDatabase(engine)
    claim = {
        "event_id": "event-1",
        "org_id": "org-1",
        "worker_id": "checkpoint-worker-1",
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
    engine = Mock()
    connection = _connection_with_result(True)
    engine.begin.return_value.__enter__.return_value = connection
    database = PostgresCheckpointDatabase(engine)
    claim = {
        "event_id": "event-1",
        "org_id": "org-1",
        "worker_id": "checkpoint-worker-1",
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
