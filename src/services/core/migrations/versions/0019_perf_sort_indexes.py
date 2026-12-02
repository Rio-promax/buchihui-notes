"""Add performance sort indexes for jobs, rag_sessions, and content_items."""

import sqlalchemy as sa
from alembic import op

revision = "0019_perf_sort_indexes"
down_revision = "0018_schema_parity_and_folder_parents"
branch_labels = None
depends_on = None


def _table_names(inspector) -> set[str]:
    return set(inspector.get_table_names())


def _index_names(inspector, table: str) -> set[str]:
    return {idx["name"] for idx in inspector.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = _table_names(inspector)

    if "jobs" in tables and "ix_jobs_created_at" not in _index_names(inspector, "jobs"):
        op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_jobs_created_at ON jobs (created_at DESC)"))

    if "rag_sessions" in tables and "ix_rag_sessions_list" not in _index_names(inspector, "rag_sessions"):
        op.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_rag_sessions_list "
                "ON rag_sessions (deleted_at, archived_at, updated_at DESC)"
            )
        )

    if "content_items" in tables and "ix_content_items_deleted_created" not in _index_names(inspector, "content_items"):
        op.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_content_items_deleted_created "
                "ON content_items (deleted_at, created_at DESC)"
            )
        )


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS ix_content_items_deleted_created"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_rag_sessions_list"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_jobs_created_at"))
