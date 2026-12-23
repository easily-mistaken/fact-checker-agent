"""The event log: `articles.event_seq` and the `article_events` table (spec 0014, AC-3).

Existing articles keep `event_seq = 0` and have no events; their streams start from a snapshot.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A column with a constant default is instant on Postgres 17 (no table rewrite).
    op.add_column("articles", sa.Column("event_seq", sa.Integer(), server_default=sa.text("0"), nullable=False))
    op.create_check_constraint(op.f("ck_articles_event_seq"), "articles", "event_seq >= 0")
    op.create_table(
        "article_events",
        sa.Column("article_id", sa.Text(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("seq >= 1", name=op.f("ck_article_events_seq")),
        sa.CheckConstraint("kind IN ('status','extraction','claim','report')", name=op.f("ck_article_events_kind")),
        sa.CheckConstraint("data->>'kind' = kind", name=op.f("ck_article_events_data_kind")),
        sa.ForeignKeyConstraint(
            ["article_id"],
            ["articles.id"],
            name=op.f("fk_article_events_article_id_articles"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("article_id", "seq", name=op.f("pk_article_events")),
    )


def downgrade() -> None:
    # Loses the event history.
    op.drop_table("article_events")
    op.drop_constraint(op.f("ck_articles_event_seq"), "articles", type_="check")
    op.drop_column("articles", "event_seq")
