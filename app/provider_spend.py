"""Claude provider spend reservation service.

The worker-facing API is intentionally introduced before implementation so
contract tests can collect and fail at the behavior boundary.
"""


class ProviderSpendReservationError(RuntimeError):
    """Reservation could not be safely authorized or persisted."""


class ProviderSpendLimitExceeded(ProviderSpendReservationError):
    """The configured USD calendar-month cap would be exceeded."""


def reserve_claude_provider_session(
    db,
    *,
    execution_id: str,
    attempt_id: str,
    worker_id: str,
    amount_minor: int,
    now=None,
):
    """Reserve one Claude session's configured maximum before provider dispatch."""
    raise NotImplementedError("Claude provider spend reservation is not implemented")
