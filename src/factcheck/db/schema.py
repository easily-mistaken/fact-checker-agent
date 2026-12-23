"""The six tables, as SQLAlchemy Core (spec 0007, Data model sketch; queue lease columns from spec 0008;
the event log, `article_events` and `articles.event_seq`, from spec 0014).

No ORM classes, no native ENUMs.

Every CHECK is declared with its short name; the naming convention adds `ck_<table>_`. Every
relation between nullable columns uses explicit `IS NULL` tests, because a CHECK that evaluates
to NULL passes.
"""

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

NAMING_CONVENTION = {
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "ix": "ix_%(table_name)s_%(column_0_name)s",
}

metadata = MetaData(naming_convention=NAMING_CONVENTION)

VERDICTS = "('supported','refuted','unverifiable')"


def _timestamp(name: str) -> Column[object]:
    return Column(name, DateTime(timezone=True), nullable=False, server_default=func.now())


def _usage() -> list[Column[object]]:
    return [
        Column("tokens_in", Integer, nullable=False),
        Column("tokens_out", Integer, nullable=False),
        Column("latency_ms", Integer, nullable=False),
    ]


USAGE_CHECK = "tokens_in >= 0 AND tokens_out >= 0 AND latency_ms >= 0"

articles = Table(
    "articles",
    metadata,
    Column("id", Text, nullable=False),
    Column("body", Text, nullable=False),
    Column("status", Text, nullable=False, server_default=text("'queued'")),
    Column("k", SmallInteger, nullable=False),
    Column("attempts", Integer, nullable=False, server_default=text("0")),
    Column("last_error_type", Text, nullable=True),
    Column("last_error", Text, nullable=True),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    Column("lease_token", Uuid(as_uuid=True), nullable=True),
    Column("lease_owner", Text, nullable=True),
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),
    _timestamp("available_at"),
    Column("event_seq", Integer, nullable=False, server_default=text("0")),
    PrimaryKeyConstraint("id"),
    CheckConstraint("id ~ '^[0-9a-f]{64}$'", name="id_hex"),
    CheckConstraint("id = encode(sha256(convert_to(body, 'UTF8')), 'hex')", name="id_hash"),
    CheckConstraint("length(body) > 0", name="body_nonempty"),
    CheckConstraint(
        "status IN ('queued','extracting','verifying','synthesising','done','failed')",
        name="status",
    ),
    CheckConstraint("k BETWEEN 1 AND 99 AND k % 2 = 1", name="k_odd"),
    CheckConstraint("attempts >= 0", name="attempts"),
    CheckConstraint("status <> 'failed' OR last_error_type IS NOT NULL", name="failed_has_error"),
    CheckConstraint(
        "(lease_token IS NULL AND lease_owner IS NULL AND lease_expires_at IS NULL)"
        " OR (lease_token IS NOT NULL AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)",
        name="lease_all_or_none",
    ),
    CheckConstraint(
        "status NOT IN ('extracting','verifying','synthesising') OR lease_token IS NOT NULL", name="lease_running"
    ),
    CheckConstraint("status NOT IN ('done','failed') OR lease_token IS NULL", name="lease_terminal"),
    CheckConstraint("lease_owner IS NULL OR length(lease_owner) BETWEEN 1 AND 200", name="lease_owner"),
    CheckConstraint("event_seq >= 0", name="event_seq"),
    Index(
        "ix_articles_claimable",
        "available_at",
        "created_at",
        postgresql_where=text("status = 'queued' AND lease_token IS NULL"),
    ),
    Index(
        "ix_articles_lease_expires_at",
        "lease_expires_at",
        postgresql_where=text("lease_expires_at IS NOT NULL"),
    ),
)

extractions = Table(
    "extractions",
    metadata,
    Column("article_id", Text, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False),
    Column("prompt_id", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("flags", ARRAY(Text), nullable=False, server_default=text("'{}'")),
    Column("duplicates_dropped", Integer, nullable=False),
    Column("invalid_dropped", Integer, nullable=False),
    *_usage(),
    Column("raw_response", Text, nullable=False),
    _timestamp("created_at"),
    PrimaryKeyConstraint("article_id"),
    CheckConstraint("flags <@ ARRAY['no_claims','many_claims']::text[]", name="flags"),
    CheckConstraint("duplicates_dropped >= 0 AND invalid_dropped >= 0", name="counts"),
    CheckConstraint(USAGE_CHECK, name="usage"),
)

claims = Table(
    "claims",
    metadata,
    Column("id", Uuid(as_uuid=True), nullable=False),
    Column("article_id", Text, ForeignKey("extractions.article_id", ondelete="CASCADE"), nullable=False),
    Column("idx", Integer, nullable=False),
    Column("text", Text, nullable=False),
    Column("quote", Text, nullable=False),
    Column("span_start", Integer, nullable=True),
    Column("span_end", Integer, nullable=True),
    Column("span_match", Text, nullable=False),
    Column("span_score", Double, nullable=True),
    Column("status", Text, nullable=False, server_default=text("'pending'")),
    Column("verdict", Text, nullable=True),
    Column("agreement", Double, nullable=True),
    Column("confidence", Text, nullable=True),
    Column("justification", Text, nullable=True),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    PrimaryKeyConstraint("id"),
    UniqueConstraint("article_id", "idx"),
    CheckConstraint("idx >= 0", name="idx"),
    CheckConstraint("length(text) > 0 AND length(quote) > 0", name="text_nonempty"),
    CheckConstraint(
        "(span_start IS NULL AND span_end IS NULL)"
        " OR (span_start IS NOT NULL AND span_end IS NOT NULL AND span_start >= 0 AND span_start < span_end)",
        name="span",
    ),
    CheckConstraint(
        "span_match IN ('exact','normalized','fuzzy','none') AND (span_match = 'none') = (span_start IS NULL)",
        name="span_match",
    ),
    CheckConstraint("(span_score IS NULL) = (span_start IS NULL)", name="span_score"),
    CheckConstraint("status IN ('pending','verified','failed')", name="status"),
    CheckConstraint(f"verdict IS NULL OR verdict IN {VERDICTS}", name="verdict"),
    CheckConstraint("agreement IS NULL OR (agreement >= 0 AND agreement <= 1)", name="agreement"),
    CheckConstraint("confidence IS NULL OR confidence IN ('high','medium','low')", name="confidence"),
    CheckConstraint(
        "(status = 'verified' AND verdict IS NOT NULL AND agreement IS NOT NULL"
        " AND confidence IS NOT NULL AND justification IS NOT NULL)"
        " OR (status <> 'verified' AND verdict IS NULL AND agreement IS NULL"
        " AND confidence IS NULL AND justification IS NULL)",
        name="tally",
    ),
)

votes = Table(
    "votes",
    metadata,
    Column("claim_id", Uuid(as_uuid=True), ForeignKey("claims.id", ondelete="CASCADE"), nullable=False),
    Column("sample_idx", SmallInteger, nullable=False),
    Column("status", Text, nullable=False),
    Column("verdict", Text, nullable=True),
    Column("self_confidence", Double, nullable=True),
    Column("reasoning", Text, nullable=True),
    Column("attempts", SmallInteger, nullable=False),
    Column("error_type", Text, nullable=True),
    Column("error", Text, nullable=True),
    Column("prompt_id", Text, nullable=False),
    Column("model", Text, nullable=False),
    *_usage(),
    Column("raw_response", Text, nullable=True),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    PrimaryKeyConstraint("claim_id", "sample_idx"),
    CheckConstraint("sample_idx >= 0", name="sample_idx"),
    CheckConstraint("status IN ('ok','failed')", name="status"),
    CheckConstraint(f"verdict IS NULL OR verdict IN {VERDICTS}", name="verdict"),
    CheckConstraint(
        "self_confidence IS NULL OR (self_confidence >= 0 AND self_confidence <= 1)", name="self_confidence"
    ),
    CheckConstraint("attempts >= 1", name="attempts"),
    CheckConstraint(USAGE_CHECK, name="usage"),
    CheckConstraint(
        "(status = 'ok' AND verdict IS NOT NULL AND self_confidence IS NOT NULL AND reasoning IS NOT NULL"
        " AND raw_response IS NOT NULL AND error_type IS NULL AND error IS NULL)"
        " OR (status = 'failed' AND verdict IS NULL AND self_confidence IS NULL AND reasoning IS NULL"
        " AND error_type IS NOT NULL AND error IS NOT NULL AND tokens_in = 0 AND tokens_out = 0)",
        name="outcome",
    ),
)

reports = Table(
    "reports",
    metadata,
    Column("article_id", Text, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False),
    Column("summary", Text, nullable=False),
    Column("commentary", Text, nullable=True),
    Column("source", Text, nullable=False),
    Column("supported", Integer, nullable=False),
    Column("refuted", Integer, nullable=False),
    Column("unverifiable", Integer, nullable=False),
    Column("prompt_id", Text, nullable=True),
    Column("model", Text, nullable=True),
    Column("raw_response", Text, nullable=True),
    Column("attempts", SmallInteger, nullable=False),
    *_usage(),
    _timestamp("created_at"),
    PrimaryKeyConstraint("article_id"),
    CheckConstraint("length(summary) > 0", name="summary_nonempty"),
    CheckConstraint("supported >= 0 AND refuted >= 0 AND unverifiable >= 0", name="counts"),
    CheckConstraint("attempts BETWEEN 0 AND 2", name="attempts"),
    CheckConstraint(USAGE_CHECK, name="usage"),
    CheckConstraint(
        "(source = 'llm' AND commentary IS NOT NULL AND prompt_id IS NOT NULL AND model IS NOT NULL"
        " AND raw_response IS NOT NULL AND attempts IN (1, 2) AND supported + refuted + unverifiable > 0)"
        " OR (source = 'template' AND commentary IS NULL AND prompt_id IS NULL AND model IS NULL"
        " AND raw_response IS NULL AND attempts = 0 AND tokens_in = 0 AND tokens_out = 0 AND latency_ms = 0"
        " AND supported + refuted + unverifiable = 0)",
        name="source",
    ),
)

article_events = Table(
    "article_events",
    metadata,
    Column("article_id", Text, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("kind", Text, nullable=False),
    Column("data", JSONB, nullable=False),
    _timestamp("created_at"),
    PrimaryKeyConstraint("article_id", "seq"),
    CheckConstraint("seq >= 1", name="seq"),
    CheckConstraint("kind IN ('status','extraction','claim','report')", name="kind"),
    CheckConstraint("data->>'kind' = kind", name="data_kind"),
)
