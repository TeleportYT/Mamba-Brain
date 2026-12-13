"""Access levels: the AD groups that granted a user access, and a login counter.

New tables (accessrule, accesstoken) are created by init_db(); this revision only adds columns to "user".

Revision ID: 0003
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""ALTER TABLE "user" ADD COLUMN IF NOT EXISTS groups JSON DEFAULT '[]'""")
    op.execute("""ALTER TABLE "user" ADD COLUMN IF NOT EXISTS login_count INTEGER NOT NULL DEFAULT 0""")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute('ALTER TABLE "user" DROP COLUMN IF EXISTS login_count')
    op.execute('ALTER TABLE "user" DROP COLUMN IF EXISTS groups')
