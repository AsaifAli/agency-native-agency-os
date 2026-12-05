from pydantic import ValidationError
import pytest

from app.config import Settings


def test_outbox_retry_configuration_rejects_max_below_base():
    with pytest.raises(ValidationError, match="OUTBOX_MAX_RETRY_SECONDS"):
        Settings(
            _env_file=None,
            outbox_base_retry_seconds=120,
            outbox_max_retry_seconds=30,
        )


def test_outbox_retry_configuration_accepts_equal_bounds():
    settings = Settings(
        _env_file=None,
        outbox_base_retry_seconds=30,
        outbox_max_retry_seconds=30,
    )
    assert settings.outbox_base_retry_seconds == 30
    assert settings.outbox_max_retry_seconds == 30


def _production_worker_settings(database_url: str) -> Settings:
    return Settings(
        _env_file=None,
        app_env="production",
        process_role="worker",
        database_url=database_url,
        redis_url="rediss://redis.example.test:6380/0",
        jwt_secret="j" * 80,
        jwt_key_id="worker-test-key",
        dev_auth_enabled=False,
        mock_runtime_enabled=False,
        rate_limit_enabled=True,
        cors_origins="https://agency.example.com",
        oidc_issuer="https://identity.example.com",
        oidc_client_id="agency-os",
        oidc_client_secret="c" * 40,
        oidc_state_secret="s" * 80,
        oidc_redirect_uri="https://agency.example.com/v1/auth/callback",
        oidc_frontend_url="https://agency.example.com",
        oidc_required_acr="urn:example:mfa",
    )


def test_production_worker_accepts_dedicated_nobypassrls_database_role():
    settings = _production_worker_settings(
        "postgresql+psycopg://agency_os_worker:" + "p" * 40 + "@db.example.com/agency"
    )
    assert settings.process_role == "worker"


def test_production_worker_rejects_api_database_role_with_correct_security_contract():
    with pytest.raises(ValidationError, match="NOBYPASSRLS"):
        _production_worker_settings(
            "postgresql+psycopg://agency_os_app:" + "p" * 40 + "@db.example.com/agency"
        )


def test_production_worker_rejects_non_dedicated_database_role():
    with pytest.raises(ValidationError, match="agency_os_worker"):
        _production_worker_settings(
            "postgresql+psycopg://postgres:" + "p" * 40 + "@db.example.com/agency"
        )


def test_production_api_rejects_worker_database_role():
    values = _production_worker_settings(
        "postgresql+psycopg://agency_os_worker:" + "p" * 40 + "@db.example.com/agency"
    ).model_dump()
    values.update(process_role="api")
    with pytest.raises(ValidationError, match="NOBYPASSRLS"):
        Settings(_env_file=None, **values)


def test_generic_agency_mcp_does_not_require_managed_agents_or_anthropic_vault():
    settings = Settings(
        _env_file=None,
        agency_mcp_enabled=True,
        agency_mcp_public_base_url="https://agency.example.com",
        agency_mcp_enabled_tool_keys="workspace.knowledge.search",
    )
    assert settings.agency_mcp_enabled is True
    assert settings.claude_managed_agents_enabled is False
    assert settings.claude_managed_mcp_vault_id == ""


def test_generic_agency_mcp_rejects_local_or_non_https_origins():
    with pytest.raises(ValidationError, match="public HTTPS origin"):
        Settings(
            _env_file=None,
            agency_mcp_enabled=True,
            agency_mcp_public_base_url="http://localhost:8000",
            agency_mcp_enabled_tool_keys="workspace.knowledge.search",
        )

def test_production_generic_agency_mcp_does_not_require_anthropic_vault():
    base = _production_worker_settings(
        "postgresql+psycopg://agency_os_worker:" + "p" * 40 + "@db.example.com/agency"
    ).model_dump()
    base.update(
        agency_mcp_enabled=True,
        agency_mcp_public_base_url="https://agency.example.com",
        agency_mcp_enabled_tool_keys="workspace.knowledge.search",
    )
    settings = Settings(_env_file=None, **base)
    assert settings.agency_mcp_enabled is True
    assert settings.claude_managed_mcp_vault_id == ""


def test_agency_and_managed_agents_mcp_must_share_origin_and_allowlist_when_both_enabled():
    with pytest.raises(ValidationError, match="share one public base URL"):
        Settings(
            _env_file=None,
            agency_mcp_enabled=True,
            agency_mcp_public_base_url="https://agency.example.com",
            agency_mcp_enabled_tool_keys="workspace.knowledge.search",
            claude_managed_agents_enabled=True,
            claude_managed_mcp_enabled=True,
            claude_managed_mcp_public_base_url="https://other.example.com",
            claude_managed_mcp_vault_id="vlt_test",
            claude_managed_mcp_enabled_tool_keys="workspace.knowledge.search",
        )



def test_red_team_s3_requires_workspace_role_and_rejects_static_credentials():
    base = dict(
        _env_file=None,
        red_team_evidence_s3_enabled=True,
        red_team_evidence_s3_bucket="agency-evidence",
    )
    with pytest.raises(ValidationError, match="WORKSPACE_ROLE_ARN"):
        Settings(**base)

    with pytest.raises(ValidationError, match="static S3 credentials"):
        Settings(
            **base,
            red_team_evidence_s3_workspace_role_arn=(
                "arn:aws:iam::123456789012:role/agency-os-red-team-evidence"
            ),
            red_team_evidence_s3_access_key_id="static-access",
            red_team_evidence_s3_secret_access_key="static-secret",
        )


def test_red_team_s3_accepts_workspace_role_and_optional_external_id():
    settings = Settings(
        _env_file=None,
        red_team_evidence_s3_enabled=True,
        red_team_evidence_s3_bucket="agency-evidence",
        red_team_evidence_s3_workspace_role_arn=(
            "arn:aws:iam::123456789012:role/agency-os-red-team-evidence"
        ),
        red_team_evidence_s3_workspace_external_id="agency-os-external-id",
    )
    assert settings.red_team_evidence_s3_workspace_role_arn.endswith(
        "agency-os-red-team-evidence"
    )
    assert settings.red_team_evidence_s3_workspace_external_id == "agency-os-external-id"


def test_worker_execution_timeout_has_bounded_default_and_rejects_unbounded_values():
    assert Settings(_env_file=None).worker_execution_timeout_seconds == 3600
    with pytest.raises(ValidationError):
        Settings(_env_file=None, worker_execution_timeout_seconds=86401)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, worker_execution_timeout_seconds=29)


def test_red_team_attempt_timeout_has_bounded_default_and_rejects_unbounded_values():
    assert Settings(_env_file=None).red_team_attempt_timeout_seconds == 120
    with pytest.raises(ValidationError):
        Settings(_env_file=None, red_team_attempt_timeout_seconds=901)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, red_team_attempt_timeout_seconds=4)


def test_outreach_webhook_keyring_accepts_multiple_fixed_workspace_bindings():
    import json
    keyring = {
        "client-a": {
            "secret": "a" * 40, "org_id": "org-a",
            "workspace_id": "workspace-a", "provider": "mail_a",
        },
        "client-b": {
            "secret": "b" * 40, "org_id": "org-b",
            "workspace_id": "workspace-b", "provider": "mail_b",
        },
    }
    settings = Settings(
        _env_file=None,
        outreach_email_webhooks_enabled=True,
        outreach_email_webhook_keyring_json=json.dumps(keyring),
    )
    assert settings.outreach_email_webhook_keyring_json


def test_outreach_webhook_keyring_rejects_invalid_or_oversized_entries():
    import json
    with pytest.raises(ValidationError, match="invalid key entry"):
        Settings(
            _env_file=None,
            outreach_email_webhook_keyring_json=json.dumps({
                "client-a": {
                    "secret": "short", "org_id": "org-a",
                    "workspace_id": "workspace-a", "provider": "mail_a",
                }
            }),
        )
    with pytest.raises(ValidationError, match="64 KiB"):
        Settings(
            _env_file=None,
            outreach_email_webhook_keyring_json=" " * 65537,
        )


def test_outbound_email_dispatch_is_disabled_by_default_and_requires_resend_credentials():
    assert Settings(_env_file=None).outreach_email_dispatch_enabled is False
    assert Settings(_env_file=None).outreach_email_provider == "unconfigured"
    with pytest.raises(ValidationError, match="RESEND_API_KEY"):
        Settings(_env_file=None, outreach_email_dispatch_enabled=True, outreach_email_provider="resend")
    with pytest.raises(ValidationError, match="OUTREACH_EMAIL_PROVIDER=resend"):
        Settings(_env_file=None, outreach_email_dispatch_enabled=True, outreach_email_provider="unconfigured")
    configured = Settings(
        _env_file=None, outreach_email_dispatch_enabled=True,
        outreach_email_provider="resend", resend_api_key="re_" + "x" * 32,
    )
    assert configured.outreach_email_dispatch_enabled is True
