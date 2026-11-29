"""Explicit outbox handler registry.

No external side-effect handlers are enabled by default. The n8n adapter is
registered only when explicitly enabled and remains limited to one minimized
website-lead event. n8n receives no direct database or OS mutation authority.
"""
from app.config import settings
from app.outbox_service import OutboxHandler

OUTBOX_HANDLERS: dict[str, OutboxHandler] = {}

if settings.n8n_webhook_enabled:
    from app.integrations.n8n_webhook import create_n8n_webhook_handler

    OUTBOX_HANDLERS["revenue.website_lead_received"] = create_n8n_webhook_handler(
        url=settings.n8n_webhook_url,
        secret=settings.n8n_webhook_secret or "",
        key_id=settings.n8n_webhook_key_id,
        timeout_seconds=settings.n8n_webhook_timeout_seconds,
    )
