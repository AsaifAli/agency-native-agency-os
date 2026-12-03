from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_checkpoint_worker_role_is_separate_and_has_no_runtime_grants():
    bootstrap = (ROOT / "docker/postgres/01-roles.sh").read_text()
    compose = (ROOT / "docker-compose.yml").read_text()
    env_example = (ROOT / ".env.example").read_text()
    test_init = (ROOT / "docker/postgres/test-init.sql").read_text()

    assert "POSTGRES_CHECKPOINT_PASSWORD" in bootstrap
    assert "agency_os_checkpoint_worker" in bootstrap
    assert "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS" in bootstrap
    assert "REVOKE USAGE ON SCHEMA public FROM PUBLIC" in bootstrap
    assert "REVOKE ALL ON SCHEMA public FROM agency_os_checkpoint_worker" in bootstrap
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM agency_os_checkpoint_worker" in bootstrap
    assert re.search(r"GRANT\s+CONNECT\s+ON\s+DATABASE\s+agency_os\s+TO\s+[^;]*\bagency_os_checkpoint_worker\b", bootstrap)

    assert "POSTGRES_CHECKPOINT_PASSWORD: ${POSTGRES_CHECKPOINT_PASSWORD:?Set POSTGRES_CHECKPOINT_PASSWORD in .env before starting Agency OS}" in compose
    assert ': "${POSTGRES_CHECKPOINT_PASSWORD:?POSTGRES_CHECKPOINT_PASSWORD is required}"' in bootstrap
    assert "POSTGRES_CHECKPOINT_PASSWORD=" in env_example
    assert "POSTGRES_CHECKPOINT_PASSWORD=replace-with" not in env_example
    assert "agency_os_checkpoint_worker" in test_init
    assert "NOBYPASSRLS" in test_init
    assert "NOINHERIT" in test_init

    ordinary_worker = compose.split("  worker:\\n", 1)[1].split("  checkpoint-worker:", 1)[0]
    checkpoint_worker = compose.split("  checkpoint-worker:", 1)[1].split("\\nvolumes:", 1)[0]
    assert "agency_os_checkpoint_worker" not in ordinary_worker
    assert "agency_os_checkpoint_worker" in checkpoint_worker
    assert 'profiles: ["checkpoint"]' in checkpoint_worker
    assert 'command: ["python", "-m", "app.audit_checkpoint_main"]' in checkpoint_worker
    assert "restart: on-failure:5" in checkpoint_worker


def test_checkpoint_role_has_no_membership_in_existing_runtime_roles():
    bootstrap = (ROOT / "docker/postgres/01-roles.sh").read_text()
    assert "GRANT agency_os_app TO agency_os_checkpoint_worker" not in bootstrap
    assert "GRANT agency_os_worker TO agency_os_checkpoint_worker" not in bootstrap
    assert "GRANT agency_os_migrator TO agency_os_checkpoint_worker" not in bootstrap
