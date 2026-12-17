"""Initial schema: articles, extractions, claims, votes, reports (spec 0007).

Revision ID: 0001
Revises: none
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# `double precision`, typed as float for Pyright (sa.Double() alone is generic).
DOUBLE: sa.Double[float] = sa.Double()


def upgrade() -> None:
    op.create_table(
        "articles",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'queued'"), nullable=False),
        sa.Column("k", sa.SmallInteger(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error_type", sa.Text(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("id = encode(sha256(convert_to(body, 'UTF8')), 'hex')", name=op.f("ck_articles_id_hash")),
        sa.CheckConstraint("id ~ '^[0-9a-f]{64}$'", name=op.f("ck_articles_id_hex")),
        sa.CheckConstraint(
            "status <> 'failed' OR last_error_type IS NOT NULL", name=op.f("ck_articles_failed_has_error")
        ),
        sa.CheckConstraint(
            "status IN ('queued','extracting','verifying','synthesising','done','failed')",
            name=op.f("ck_articles_status"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_articles_attempts")),
        sa.CheckConstraint("k BETWEEN 1 AND 99 AND k % 2 = 1", name=op.f("ck_articles_k_odd")),
        sa.CheckConstraint("length(body) > 0", name=op.f("ck_articles_body_nonempty")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_articles")),
    )
    op.create_table(
        "extractions",
        sa.Column("article_id", sa.Text(), nullable=False),
        sa.Column("prompt_id", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("flags", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("duplicates_dropped", sa.Integer(), nullable=False),
        sa.Column("invalid_dropped", sa.Integer(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("raw_response", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("flags <@ ARRAY['no_claims','many_claims']::text[]", name=op.f("ck_extractions_flags")),
        sa.CheckConstraint("duplicates_dropped >= 0 AND invalid_dropped >= 0", name=op.f("ck_extractions_counts")),
        sa.CheckConstraint("tokens_in >= 0 AND tokens_out >= 0 AND latency_ms >= 0", name=op.f("ck_extractions_usage")),
        sa.ForeignKeyConstraint(
            ["article_id"], ["articles.id"], name=op.f("fk_extractions_article_id_articles"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("article_id", name=op.f("pk_extractions")),
    )
    op.create_table(
        "reports",
        sa.Column("article_id", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("commentary", sa.Text(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("supported", sa.Integer(), nullable=False),
        sa.Column("refuted", sa.Integer(), nullable=False),
        sa.Column("unverifiable", sa.Integer(), nullable=False),
        sa.Column("prompt_id", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("raw_response", sa.Text(), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(source = 'llm' AND commentary IS NOT NULL AND prompt_id IS NOT NULL AND model IS NOT NULL"
            " AND raw_response IS NOT NULL AND attempts IN (1, 2) AND supported + refuted + unverifiable > 0)"
            " OR (source = 'template' AND commentary IS NULL AND prompt_id IS NULL AND model IS NULL"
            " AND raw_response IS NULL AND attempts = 0 AND tokens_in = 0 AND tokens_out = 0 AND latency_ms = 0"
            " AND supported + refuted + unverifiable = 0)",
            name=op.f("ck_reports_source"),
        ),
        sa.CheckConstraint("attempts BETWEEN 0 AND 2", name=op.f("ck_reports_attempts")),
        sa.CheckConstraint("length(summary) > 0", name=op.f("ck_reports_summary_nonempty")),
        sa.CheckConstraint("supported >= 0 AND refuted >= 0 AND unverifiable >= 0", name=op.f("ck_reports_counts")),
        sa.CheckConstraint("tokens_in >= 0 AND tokens_out >= 0 AND latency_ms >= 0", name=op.f("ck_reports_usage")),
        sa.ForeignKeyConstraint(
            ["article_id"], ["articles.id"], name=op.f("fk_reports_article_id_articles"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("article_id", name=op.f("pk_reports")),
    )
    op.create_table(
        "claims",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("article_id", sa.Text(), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("span_start", sa.Integer(), nullable=True),
        sa.Column("span_end", sa.Integer(), nullable=True),
        sa.Column("span_match", sa.Text(), nullable=False),
        sa.Column("span_score", DOUBLE, nullable=True),
        sa.Column("status", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=True),
        sa.Column("agreement", DOUBLE, nullable=True),
        sa.Column("confidence", sa.Text(), nullable=True),
        sa.Column("justification", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(status = 'verified' AND verdict IS NOT NULL AND agreement IS NOT NULL AND confidence IS NOT NULL"
            " AND justification IS NOT NULL) OR (status <> 'verified' AND verdict IS NULL AND agreement IS NULL"
            " AND confidence IS NULL AND justification IS NULL)",
            name=op.f("ck_claims_tally"),
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR confidence IN ('high','medium','low')", name=op.f("ck_claims_confidence")
        ),
        sa.CheckConstraint(
            "span_match IN ('exact','normalized','fuzzy','none') AND (span_match = 'none') = (span_start IS NULL)",
            name=op.f("ck_claims_span_match"),
        ),
        sa.CheckConstraint("status IN ('pending','verified','failed')", name=op.f("ck_claims_status")),
        sa.CheckConstraint(
            "verdict IS NULL OR verdict IN ('supported','refuted','unverifiable')", name=op.f("ck_claims_verdict")
        ),
        sa.CheckConstraint("(span_score IS NULL) = (span_start IS NULL)", name=op.f("ck_claims_span_score")),
        sa.CheckConstraint(
            "(span_start IS NULL AND span_end IS NULL) OR (span_start IS NOT NULL AND span_end IS NOT NULL"
            " AND span_start >= 0 AND span_start < span_end)",
            name=op.f("ck_claims_span"),
        ),
        sa.CheckConstraint(
            "agreement IS NULL OR (agreement >= 0 AND agreement <= 1)", name=op.f("ck_claims_agreement")
        ),
        sa.CheckConstraint("idx >= 0", name=op.f("ck_claims_idx")),
        sa.CheckConstraint("length(text) > 0 AND length(quote) > 0", name=op.f("ck_claims_text_nonempty")),
        sa.ForeignKeyConstraint(
            ["article_id"],
            ["extractions.article_id"],
            name=op.f("fk_claims_article_id_extractions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_claims")),
        sa.UniqueConstraint("article_id", "idx", name=op.f("uq_claims_article_id")),
    )
    op.create_table(
        "votes",
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.Column("sample_idx", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=True),
        sa.Column("self_confidence", DOUBLE, nullable=True),
        sa.Column("reasoning", sa.Text(), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), nullable=False),
        sa.Column("error_type", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("prompt_id", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("raw_response", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(status = 'ok' AND verdict IS NOT NULL AND self_confidence IS NOT NULL AND reasoning IS NOT NULL"
            " AND raw_response IS NOT NULL AND error_type IS NULL AND error IS NULL) OR (status = 'failed'"
            " AND verdict IS NULL AND self_confidence IS NULL AND reasoning IS NULL AND error_type IS NOT NULL"
            " AND error IS NOT NULL AND tokens_in = 0 AND tokens_out = 0)",
            name=op.f("ck_votes_outcome"),
        ),
        sa.CheckConstraint("status IN ('ok','failed')", name=op.f("ck_votes_status")),
        sa.CheckConstraint(
            "verdict IS NULL OR verdict IN ('supported','refuted','unverifiable')", name=op.f("ck_votes_verdict")
        ),
        sa.CheckConstraint("attempts IN (1, 2)", name=op.f("ck_votes_attempts")),
        sa.CheckConstraint("sample_idx >= 0", name=op.f("ck_votes_sample_idx")),
        sa.CheckConstraint(
            "self_confidence IS NULL OR (self_confidence >= 0 AND self_confidence <= 1)",
            name=op.f("ck_votes_self_confidence"),
        ),
        sa.CheckConstraint("tokens_in >= 0 AND tokens_out >= 0 AND latency_ms >= 0", name=op.f("ck_votes_usage")),
        sa.ForeignKeyConstraint(["claim_id"], ["claims.id"], name=op.f("fk_votes_claim_id_claims"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("claim_id", "sample_idx", name=op.f("pk_votes")),
    )


def downgrade() -> None:
    op.drop_table("votes")
    op.drop_table("claims")
    op.drop_table("reports")
    op.drop_table("extractions")
    op.drop_table("articles")
