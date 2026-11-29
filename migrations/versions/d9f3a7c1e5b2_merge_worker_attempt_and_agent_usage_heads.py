"""Merge the worker-attempt and agent-usage migration histories.

The two heads contain independent changes:
- worker claim attempt-history reconciliation
- immutable agent versions and provider usage evidence

This merge is intentionally schema-neutral. It gives fresh installations one
unambiguous Alembic upgrade target without rewriting either migration history.
"""
from typing import Sequence, Union

revision: str = "d9f3a7c1e5b2"
down_revision: Union[str, Sequence[str], None] = (
    "a7c2e4f6b8d0",
    "c2e4a6b8d0f1",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
