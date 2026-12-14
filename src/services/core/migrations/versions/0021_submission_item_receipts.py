"""Persist idempotency receipts for imports that skip job creation."""

import sqlalchemy as sa
from alembic import op

revision = "0021_submission_item_receipts"
down_revision = "0020_knowledge_organization_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "submission_item_receipts" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "submission_item_receipts",
            sa.Column("submission_item_id", sa.String(length=36), nullable=False),
            sa.Column("binding_json", sa.JSON(), nullable=False),
            sa.Column("response_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("submission_item_id"),
        )


def downgrade() -> None:
    if "submission_item_receipts" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("submission_item_receipts")
