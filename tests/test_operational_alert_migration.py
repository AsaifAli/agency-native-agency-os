import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


ROOT = Path(__file__).parents[1] / "migrations/versions"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIGRATION = _load(
    "operational_alerts_migration",
    ROOT / "a1b2c3d4e5f6_operational_alerts.py",
)
FOLLOWUP = _load(
    "operational_alert_privileges_migration",
    ROOT / "a2b3c4d5e6f7_operational_alert_worker_privileges.py",
)


def test_operational_alert_migrations_create_scoped_deduplicated_table_and_guards():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("PRAGMA foreign_keys=ON"))
        connection.execute(sa.text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)"))
        connection.execute(sa.text(
            "CREATE TABLE workspaces (id VARCHAR(36) PRIMARY KEY, "
            "org_id VARCHAR(36) NOT NULL, UNIQUE(org_id, id))"
        ))
        connection.execute(sa.text("INSERT INTO users (id) VALUES ('u1')"))
        connection.execute(sa.text(
            "INSERT INTO workspaces (id, org_id) VALUES ('w1', 'o1'), ('w2', 'o1')"
        ))

        operations = Operations(MigrationContext.configure(connection))
        original_op = MIGRATION.op
        try:
            MIGRATION.op = operations
            MIGRATION.upgrade()
        finally:
            MIGRATION.op = original_op

        columns = {
            column["name"]
            for column in sa.inspect(connection).get_columns("operational_alerts")
        }
        assert {
            "org_id", "workspace_id", "source", "alert_key", "status",
            "occurrence_count", "first_observed_at", "last_observed_at",
        } <= columns

        insert = sa.text(
            "INSERT INTO operational_alerts "
            "(id, org_id, workspace_id, source, alert_key, first_observed_at, last_observed_at) "
            "VALUES (:id, :org, :workspace, 'outbox', 'dead_letter_threshold_exceeded', "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        connection.execute(insert, {"id": "a1", "org": "o1", "workspace": "w1"})
        try:
            connection.execute(insert, {"id": "a2", "org": "o1", "workspace": "w1"})
            raise AssertionError("duplicate workspace alert identity was accepted")
        except sa.exc.IntegrityError:
            pass
        connection.execute(insert, {"id": "a3", "org": "o1", "workspace": "w2"})
        assert connection.execute(
            sa.text("SELECT count(*) FROM operational_alerts")
        ).scalar_one() == 2

        operations = Operations(MigrationContext.configure(connection))
        original_op = FOLLOWUP.op
        try:
            FOLLOWUP.op = operations
            FOLLOWUP.upgrade()
        finally:
            FOLLOWUP.op = original_op

        invalid_ack = sa.text(
            "INSERT INTO operational_alerts "
            "(id, org_id, workspace_id, source, alert_key, status, first_observed_at, last_observed_at) "
            "VALUES ('a4', 'o1', 'w1', 'outbox', 'pending_age_exceeded', 'acknowledged', "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        try:
            connection.execute(invalid_ack)
            raise AssertionError("acknowledged alert without actor evidence was accepted")
        except sa.exc.IntegrityError:
            pass
    engine.dispose()


def test_alert_outbox_writer_is_capability_scoped_and_idempotent():
    source = (
        ROOT / "a3c4d5e6f7a8_alert_outbox_writer.py"
    ).read_text()

    assert 'revision = "a3c4d5e6f7a8"' in source
    assert 'down_revision = "a2b3c4d5e6f7"' in source
    assert "SECURITY DEFINER" in source
    assert "SET search_path = pg_catalog" in source
    assert "worker_has_workspace_context" in source
    assert "user_has_workspace_access" in source
    assert "ON CONFLICT (idempotency_key) DO NOTHING" in source
    assert "OWNER TO agency_os_migrator" in source
    assert "REVOKE ALL ON FUNCTION" in source
    assert "FROM PUBLIC" in source


def test_worker_alert_permissions_cannot_rewrite_acknowledgement_evidence():
    source = (
        ROOT / "a2b3c4d5e6f7_operational_alert_worker_privileges.py"
    ).read_text()

    assert "ck_operational_alert_acknowledgement_evidence" in source
    assert "ck_operational_alert_resolution_timestamp" in source
    assert "REVOKE INSERT, UPDATE ON TABLE public.operational_alerts FROM agency_os_worker" in source
    assert "acknowledged_by_user_id" not in source.split("GRANT UPDATE", 1)[1]
    assert "acknowledged_at" not in source.split("GRANT UPDATE", 1)[1]
