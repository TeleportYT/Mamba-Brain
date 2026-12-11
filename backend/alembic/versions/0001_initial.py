"""Initial schema: pgvector + all tables as of v0.1.

Later revisions should be generated with `alembic revision --autogenerate`.

Revision ID: 0001
"""

from alembic import op
from sqlmodel import SQLModel

from app import models  # noqa: F401

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    SQLModel.metadata.create_all(bind)
    if bind.dialect.name == "postgresql":
        op.execute("CREATE INDEX IF NOT EXISTS docchunk_embedding_hnsw ON docchunk USING hnsw (embedding vector_cosine_ops)")


def downgrade() -> None:
    SQLModel.metadata.drop_all(op.get_bind())
