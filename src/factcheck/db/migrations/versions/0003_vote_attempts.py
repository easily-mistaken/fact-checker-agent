"""Widen the votes `attempts` CHECK to `attempts >= 1`: a vote now stores every request its call sent (spec 0011).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_votes_attempts"), "votes", type_="check")
    op.create_check_constraint(op.f("ck_votes_attempts"), "votes", "attempts >= 1")


def downgrade() -> None:
    # The old CHECK allows only 1 or 2, so larger counts are capped first (the true count is lost).
    op.execute("UPDATE votes SET attempts = 2 WHERE attempts > 2")
    op.drop_constraint(op.f("ck_votes_attempts"), "votes", type_="check")
    op.create_check_constraint(op.f("ck_votes_attempts"), "votes", "attempts IN (1, 2)")
