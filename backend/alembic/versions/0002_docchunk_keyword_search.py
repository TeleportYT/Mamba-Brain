"""Keyword search next to vector search: a generated tsvector column on docchunk with a GIN index.

'simple' text search config: no stemming and no stop words, so fault codes (F0532), CLI words and Hebrew are kept
as written. Postgres fills the column itself, also for rows indexed before this revision.

Revision ID: 0002
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("ALTER TABLE docchunk ADD COLUMN IF NOT EXISTS tsv tsvector "
               "GENERATED ALWAYS AS (to_tsvector('simple', coalesce(text, ''))) STORED")
    op.execute("CREATE INDEX IF NOT EXISTS docchunk_tsv_gin ON docchunk USING gin (tsv)")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP INDEX IF EXISTS docchunk_tsv_gin")
    op.execute("ALTER TABLE docchunk DROP COLUMN IF EXISTS tsv")
