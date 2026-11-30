"""Schema contract tests for Claude provider spend accounting.

The accounting schema is separate from provider usage observations and uses
integer USD minor units with tenant-scoped execution references.
"""
from app.db import REQUIRED_RLS_TABLES
from app.models import Base


def test_spend_accounting_tables_are_registered_and_rls_classified():
    expected = {
        "provider_spend_policies",
        "provider_spend_accounts",
        "provider_spend_reservations",
        "provider_spend_ledger_entries",
    }
    assert expected <= set(Base.metadata.tables)
    assert expected <= REQUIRED_RLS_TABLES


def test_spend_policy_has_explicit_currency_period_and_nullable_cap():
    table = Base.metadata.tables["provider_spend_policies"]
    assert {
        "org_id", "workspace_id", "provider", "currency", "period_kind",
        "limit_minor", "enabled", "created_by", "updated_by",
    } <= set(table.columns.keys())
    assert table.c.limit_minor.nullable


def test_spend_account_uses_integer_buckets_and_persisted_period_bounds():
    table = Base.metadata.tables["provider_spend_accounts"]
    assert {
        "org_id", "workspace_id", "provider", "currency", "period_start",
        "period_end", "reserved_minor", "settled_minor", "unknown_minor",
        "version",
    } <= set(table.columns.keys())
    for name in ("reserved_minor", "settled_minor", "unknown_minor", "version"):
        assert table.c[name].type.python_type is int


def test_spend_reservation_is_bound_to_exact_execution_attempt():
    table = Base.metadata.tables["provider_spend_reservations"]
    assert {
        "org_id", "workspace_id", "execution_id", "attempt_id", "provider",
        "provider_session_id", "amount_minor", "status", "idempotency_key",
        "period_start",
    } <= set(table.columns.keys())
    assert table.c.amount_minor.type.python_type is int


def test_spend_ledger_is_append_only_evidence_with_idempotency_identity():
    table = Base.metadata.tables["provider_spend_ledger_entries"]
    assert {
        "org_id", "workspace_id", "reservation_id", "event_type",
        "amount_minor", "idempotency_key", "observation_id", "reason",
        "source", "actor_user_id", "created_at",
    } <= set(table.columns.keys())
    assert table.c.amount_minor.type.python_type is int
