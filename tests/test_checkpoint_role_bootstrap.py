from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_checkpoint_worker_role_is_separate_and_narrowly_bootstrapped():
    bootstrap = (ROOT / "docker/postgres/01-roles.sh").read_text()
    compose = (ROOT / "docker-compose.yml").read_text()
    env_example = (ROOT / ".env.example").read_text()

    assert 'POSTGRES_CHECKPOINT_PASSWORD' in bootstrap
    assert "agency_os_checkpoint_worker" in bootstrap
    assert "NOBYPASSRLS" in bootstrap
    assert "NOINHERIT" in bootstrap
    assert "NOSUPERUSER NOCREATEDB NOCREATEROLE" in bootstrap
    assert "REVOKE ALL ON SCHEMA public FROM agency_os_checkpoint_worker" in bootstrap
    assert "GRANT CONNECT ON DATABASE agency_os TO agency_os_checkpoint_worker" in bootstrap

    assert "POSTGRES_CHECKPOINT_PASSWORD" in compose
    assert "POSTGRES_CHECKPOINT_PASSWORD=" in env_example

    # The identity is provisioned independently, but no existing process may
    # silently start using it before the dedicated worker and grants exist.
    assert "agency_os_checkpoint_worker" not in compose
    assert "DATABASE_URL: postgresql+psycopg://agency_os_checkpoint_worker" not in compose
