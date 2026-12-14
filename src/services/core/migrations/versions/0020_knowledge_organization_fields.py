"""Add knowledge organization fields to content_items."""

import sqlalchemy as sa
from alembic import op

revision = "0020_knowledge_organization_fields"
down_revision = "0019_perf_sort_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("content_items")
    }
    additions = (
        sa.Column("starred", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("purposes", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column(
            "domain_override_state",
            sa.String(length=16),
            nullable=False,
            server_default="auto",
        ),
        sa.Column(
            "manual_domain_ids",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )
    for column in additions:
        if column.name not in columns:
            op.add_column("content_items", column)
            columns.add(column.name)


def downgrade() -> None:
    # Preserve these forward-compatible fields and their user data on rollback.
    pass
