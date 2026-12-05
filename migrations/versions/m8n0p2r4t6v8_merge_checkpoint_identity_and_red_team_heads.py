"""Release boundary after checkpoint worker identity hardening.

The checkpoint identity revision follows the existing Red Team history, which
already includes the checkpoint RPC ancestry. This schema-neutral successor
preserves the published revision ID without a redundant merge parent.
"""

revision = "m8n0p2r4t6v8"
down_revision = "r5c6d7e8f9a0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: checkpoint identity and Red Team "
        "attestation migration histories must remain converged."
    )
