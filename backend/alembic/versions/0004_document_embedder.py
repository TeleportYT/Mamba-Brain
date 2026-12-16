"""Which embedder made a document's vectors.

Before 0.3.2 this was not recorded: a bge-m3 load failure indexed documents with the hash embedder and they
stayed that way. Existing rows get "" (unknown) and are re-embedded once from their stored chunk text.

Revision ID: 0004
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("ALTER TABLE document ADD COLUMN IF NOT EXISTS embedder VARCHAR NOT NULL DEFAULT ''")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("ALTER TABLE document DROP COLUMN IF EXISTS embedder")
