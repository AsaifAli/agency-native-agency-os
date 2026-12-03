#!/bin/sh
set -eu
: "${POSTGRES_MIGRATOR_PASSWORD:?POSTGRES_MIGRATOR_PASSWORD is required}"
: "${POSTGRES_APP_PASSWORD:?POSTGRES_APP_PASSWORD is required}"
: "${POSTGRES_WORKER_PASSWORD:?POSTGRES_WORKER_PASSWORD is required}"
: "${POSTGRES_CHECKPOINT_PASSWORD:?POSTGRES_CHECKPOINT_PASSWORD is required}"
psql --set=ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=migrator_password="$POSTGRES_MIGRATOR_PASSWORD" \
  --set=app_password="$POSTGRES_APP_PASSWORD" \
  --set=worker_password="$POSTGRES_WORKER_PASSWORD" \
  --set=checkpoint_password="$POSTGRES_CHECKPOINT_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE agency_os_migrator LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT BYPASSRLS', :'migrator_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='agency_os_migrator') \gexec
ALTER ROLE agency_os_migrator LOGIN PASSWORD :'migrator_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT BYPASSRLS;

-- This bootstrap database is created empty by the official Postgres image.
-- Transfer only its database and default schema ownership. REASSIGN OWNED is
-- intentionally avoided: it also processes shared/system-owned objects and
-- can abort initialization on a fresh cluster.
ALTER DATABASE agency_os OWNER TO agency_os_migrator;
ALTER SCHEMA public OWNER TO agency_os_migrator;
GRANT USAGE, CREATE ON SCHEMA public TO agency_os_migrator;

SELECT format('CREATE ROLE agency_os_app LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='agency_os_app') \gexec
ALTER ROLE agency_os_app LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;

SELECT format('CREATE ROLE agency_os_worker LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', :'worker_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='agency_os_worker') \gexec
ALTER ROLE agency_os_worker LOGIN PASSWORD :'worker_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;

-- The capability role is non-login. Each process authenticates with its own login.
SELECT 'CREATE ROLE agency_os_checkpoint_worker NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='agency_os_checkpoint_worker') \gexec
ALTER ROLE agency_os_checkpoint_worker NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;

-- Local single-instance identity. Additional instances need unique login roles
-- with the same prefix, provisioned by the database administrator.
SELECT format('CREATE ROLE agency_os_checkpoint_worker_local LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS', :'checkpoint_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='agency_os_checkpoint_worker_local') \gexec
ALTER ROLE agency_os_checkpoint_worker_local LOGIN PASSWORD :'checkpoint_password' NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS;
GRANT agency_os_checkpoint_worker TO agency_os_checkpoint_worker_local;

REVOKE CREATE ON SCHEMA public FROM PUBLIC, agency_os_app, agency_os_worker, agency_os_checkpoint_worker;
REVOKE USAGE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM agency_os_checkpoint_worker, agency_os_checkpoint_worker_local;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM agency_os_checkpoint_worker, agency_os_checkpoint_worker_local;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM agency_os_checkpoint_worker, agency_os_checkpoint_worker_local;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM agency_os_checkpoint_worker, agency_os_checkpoint_worker_local;
GRANT USAGE ON SCHEMA public TO agency_os_app, agency_os_worker;

GRANT CONNECT ON DATABASE agency_os TO agency_os, agency_os_app, agency_os_worker, agency_os_migrator, agency_os_checkpoint_worker, agency_os_checkpoint_worker_local;
SQL
