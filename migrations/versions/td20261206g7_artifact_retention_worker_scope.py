"""Grant workspace-capability-scoped access for artifact-derived content retention."""
from alembic import op

revision = "td20261206g7"
down_revision = "td20261206f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Workers do not receive broad tenant access or artifact deletion rights.
    # These policies require the live, transaction-bound workspace capability.
    policy = """(
        session_user = 'agency_os_worker'
        AND agency_os_private.worker_has_workspace_context(org_id, workspace_id)
    )"""
    op.execute(f"""
        CREATE POLICY worker_artifact_retention_select
        ON public.artifacts
        FOR SELECT TO agency_os_worker
        USING {policy}
    """)
    op.execute(f"""
        CREATE POLICY worker_artifact_retention_update
        ON public.artifacts
        FOR UPDATE TO agency_os_worker
        USING {policy}
        WITH CHECK {policy}
    """)
    op.execute("""
        GRANT SELECT ON TABLE public.artifacts TO agency_os_worker
    """)
    op.execute("""
        GRANT UPDATE (
            content_inspection_status,
            extracted_text,
            extracted_text_sha256,
            content_redaction_counts,
            content_parser,
            content_parser_version,
            updated_at
        ) ON TABLE public.artifacts TO agency_os_worker
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS worker_artifact_retention_update ON public.artifacts")
        op.execute("DROP POLICY IF EXISTS worker_artifact_retention_select ON public.artifacts")
        op.execute("REVOKE UPDATE ON TABLE public.artifacts FROM agency_os_worker")
        op.execute("REVOKE SELECT ON TABLE public.artifacts FROM agency_os_worker")
