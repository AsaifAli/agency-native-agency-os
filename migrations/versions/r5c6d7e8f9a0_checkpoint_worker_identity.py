"""Bind checkpoint lease identities to independently authenticated logins."""
from alembic import op

revision = "r5c6d7e8f9a0"
down_revision = ("q4b2c3d4e5f6", "f2a4c6e8b0d1")
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Role DDL is intentionally excluded: the schema migrator must never
    # receive CREATEROLE or ADMIN OPTION. The legacy login is denied by the
    # new membership/session guard and is disabled by a database administrator.
    op.execute("""
        DO $migration$
        DECLARE
            target record;
            definition text;
            old_guard text :=
                'IF session_user <> ''agency_os_checkpoint_worker'' THEN';
            new_guard text :=
                'IF session_user <> p_worker_id OR session_user = '
                || '''agency_os_checkpoint_worker'' OR '
                || 'pg_catalog.left(session_user, pg_catalog.length('
                || '''agency_os_checkpoint_worker_'')) <> '
                || '''agency_os_checkpoint_worker_'' OR NOT '
                || 'pg_catalog.pg_has_role(session_user, '
                || '''agency_os_checkpoint_worker'', ''MEMBER'') THEN';
            updated_count integer := 0;
        BEGIN
            FOR target IN
                SELECT procedure.oid, procedure.proname
                  FROM pg_catalog.pg_proc AS procedure
                  JOIN pg_catalog.pg_namespace AS namespace
                    ON namespace.oid = procedure.pronamespace
                 WHERE namespace.nspname = 'agency_os_checkpoint'
                   AND procedure.proname IN (
                       'claim_audit_checkpoint',
                       'renew_audit_checkpoint',
                       'read_audit_checkpoint_material',
                       'complete_audit_checkpoint',
                       'fail_audit_checkpoint',
                       'verify_audit_checkpoint_snapshot',
                       'read_audit_checkpoint_created_at'
                   )
                 ORDER BY procedure.proname
            LOOP
                definition := pg_catalog.pg_get_functiondef(target.oid);
                IF pg_catalog.strpos(definition, old_guard) = 0 THEN
                    RAISE EXCEPTION
                        'checkpoint RPC % does not contain the expected legacy identity guard',
                        target.proname;
                END IF;
                definition := pg_catalog.replace(definition, old_guard, new_guard);
                EXECUTE definition;
                updated_count := updated_count + 1;
            END LOOP;
            IF updated_count <> 7 THEN
                RAISE EXCEPTION
                    'expected to harden seven checkpoint RPCs, updated %',
                    updated_count;
            END IF;
        END
        $migration$
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        raise RuntimeError(
            "Unsafe downgrade refused: it would restore the shared checkpoint "
            "login identity and permit worker-label spoofing."
        )
