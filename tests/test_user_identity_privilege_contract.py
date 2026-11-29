"""Keep the shared identity directory writable only through required columns."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "b2c3d4e5f6a7_restrict_user_identity_mutations.py"
READ_MIGRATION = ROOT / "migrations" / "versions" / "a7d9c2e4f610_restrict_user_identity_reads.py"


def test_api_role_can_only_update_oidc_link_columns_on_users():
    source = MIGRATION.read_text()
    normalized = " ".join(source.split())

    assert "REVOKE ALL ON TABLE public.users FROM PUBLIC, agency_os_app, agency_os_worker" in normalized
    assert "GRANT SELECT ON TABLE public.users TO agency_os_app" in normalized
    assert "GRANT UPDATE (oidc_issuer, oidc_subject) ON TABLE public.users TO agency_os_app" in normalized


def test_user_identity_privilege_downgrade_fails_closed():
    source = MIGRATION.read_text()
    assert "Unsafe downgrade refused" in source


def test_api_identity_reads_are_exact_security_definer_lookups_not_table_selects():
    source = READ_MIGRATION.read_text()
    normalized = " ".join(source.split())

    assert "REVOKE ALL ON TABLE public.users FROM PUBLIC, agency_os_app, agency_os_worker" in normalized
    assert "REVOKE UPDATE (oidc_issuer, oidc_subject) ON TABLE public.users FROM agency_os_app" in normalized
    for name, signature in (
        ("lookup_user_by_email", "text"),
        ("lookup_active_user_by_id", "text"),
        ("lookup_user_by_oidc_subject", "text, text"),
        ("lock_user_by_email", "text"),
        ("bind_user_oidc_identity", "text, text, text"),
    ):
        assert f"CREATE OR REPLACE FUNCTION agency_os_private.{name}" in source
        assert f"agency_os_private.{name}({signature})" in source
        assert "ALTER FUNCTION {signature} OWNER TO agency_os_migrator" in source
        assert "GRANT EXECUTE ON FUNCTION {signature} TO agency_os_app" in source
    assert source.count("SECURITY DEFINER") == 5
    assert source.count("SET search_path = pg_catalog, public") == 5
    assert "RETURNS SETOF public.users" not in source
