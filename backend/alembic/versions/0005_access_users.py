"""Access rules for single AD users, and the AD object behind a rule picked in the directory finder.

A user and a group may share a name, so a rule is unique per (kind, name) instead of per name.

Revision ID: 0005
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # IF EXISTS: a database older than 0003 gets the table, already in its new shape, from init_db() afterwards
    op.execute("ALTER TABLE IF EXISTS accessrule ADD COLUMN IF NOT EXISTS kind VARCHAR NOT NULL DEFAULT 'group'")
    op.execute("ALTER TABLE IF EXISTS accessrule ADD COLUMN IF NOT EXISTS label VARCHAR NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE IF EXISTS accessrule ADD COLUMN IF NOT EXISTS object_id VARCHAR NOT NULL DEFAULT ''")
    op.execute("DROP INDEX IF EXISTS ix_accessrule_group")
    op.execute("""
        DO $$ BEGIN
          IF to_regclass('accessrule') IS NOT NULL THEN
            CREATE INDEX IF NOT EXISTS ix_accessrule_group ON accessrule ("group");
            CREATE UNIQUE INDEX IF NOT EXISTS uq_accessrule_kind_group ON accessrule (kind, "group");
          END IF;
        END $$""")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DELETE FROM accessrule WHERE kind <> 'group'")
    op.execute("ALTER TABLE accessrule DROP CONSTRAINT IF EXISTS uq_accessrule_kind_group")
    op.execute("DROP INDEX IF EXISTS uq_accessrule_kind_group")
    op.execute("ALTER TABLE accessrule DROP COLUMN IF EXISTS kind")
    op.execute("ALTER TABLE accessrule DROP COLUMN IF EXISTS label")
    op.execute("ALTER TABLE accessrule DROP COLUMN IF EXISTS object_id")
