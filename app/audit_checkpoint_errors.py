"""Shared failures for the isolated audit-checkpoint runtime."""


class CheckpointLeaseLost(RuntimeError):
    """The database rejected renewal, verification, or completion for a lease."""
