"""Provider adapters for governed outbound communications.

Live providers are intentionally not selected or enabled by default.
"""
from .base import (
    EmailProvider,
    EmailProviderNotConfigured,
    EmailSendRequest,
    EmailSendResult,
    UnconfiguredEmailProvider,
    validate_email_send_result,
)

__all__ = [
    "EmailProvider",
    "EmailProviderNotConfigured",
    "EmailSendRequest",
    "EmailSendResult",
    "UnconfiguredEmailProvider",
    "validate_email_send_result",
]
