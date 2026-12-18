"""Queue leases on articles: lease and availability columns, lease CHECKs, claim indexes (spec 0008).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECKS: dict[str, str] = {
    "ck_articles_lease_all_or_none": (
        "(lease_token IS NULL AND lease_owner IS NULL AND lease_expires_at IS NULL)"
        " OR (lease_token IS NOT NULL AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)"
    ),
    "ck_articles_lease_running": ("status NOT IN ('extracting','verifying','synthesising') OR lease_token IS NOT NULL"),
    "ck_articles_lease_terminal": "status NOT IN ('done','failed') OR lease_token IS NULL",
    "ck_articles_lease_owner": "lease_owner IS NULL OR length(lease_owner) BETWEEN 1 AND 200",
}


def upgrade() -> None:
    # Rows left running by code without leases would break `ck_articles_lease_running`.
    op.execute(
        "UPDATE articles SET status = 'queued', updated_at = now()"
        " WHERE status IN ('extracting','verifying','synthesising')"
    )
    op.add_column("articles", sa.Column("lease_token", sa.Uuid(), nullable=True))
    op.add_column("articles", sa.Column("lease_owner", sa.Text(), nullable=True))
    op.add_column("articles", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "articles",
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    for name, sqltext in CHECKS.items():
        op.create_check_constraint(op.f(name), "articles", sqltext)
    op.create_index(
        "ix_articles_claimable",
        "articles",
        ["available_at", "created_at"],
        unique=False,
        postgresql_where=sa.text("status = 'queued' AND lease_token IS NULL"),
    )
    op.create_index(
        "ix_articles_lease_expires_at",
        "articles",
        ["lease_expires_at"],
        unique=False,
        postgresql_where=sa.text("lease_expires_at IS NOT NULL"),
    )


def downgrade() -> None:
    # Loses lease and availability state; rows the upgrade moved to `queued` stay `queued`.
    op.drop_index("ix_articles_lease_expires_at", table_name="articles")
    op.drop_index("ix_articles_claimable", table_name="articles")
    for name in CHECKS:
        op.drop_constraint(op.f(name), "articles", type_="check")
    op.drop_column("articles", "available_at")
    op.drop_column("articles", "lease_expires_at")
    op.drop_column("articles", "lease_owner")
    op.drop_column("articles", "lease_token")
