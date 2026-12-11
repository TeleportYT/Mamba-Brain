# Schema migrations

The backend runs `alembic upgrade head` on every start (`app.db.migrate`), so installing a new bundle
upgrades the database by itself. A database from before that change is stamped at `0001` first.

`0001` creates the tables from the models as they were when it ran, so **every later schema change must be
an explicit migration that is safe on both a new and an old database**. For example:

```python
op.execute("ALTER TABLE alert ADD COLUMN IF NOT EXISTS site VARCHAR DEFAULT ''")
```

New tables need no migration (`init_db()` creates missing tables after `upgrade head`), but adding one
anyway is fine. Test an upgrade with `ci/e2e.sh` before tagging a release.
