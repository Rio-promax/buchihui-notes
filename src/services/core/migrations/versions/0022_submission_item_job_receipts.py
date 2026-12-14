"""Associate durable submission keys with their created jobs."""

import sqlalchemy as sa
from alembic import op

revision = "0022_submission_item_job_receipts"
down_revision = "0021_submission_item_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "submission_item_receipts" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("submission_item_receipts")}
    if "job_id" not in columns:
        op.add_column(
            "submission_item_receipts",
            sa.Column("job_id", sa.String(length=80), nullable=True),
        )
    op.get_bind().execute(
        sa.text(
            """
            INSERT INTO submission_item_receipts
                (submission_item_id, binding_json, response_json, job_id, created_at)
            SELECT
                json_extract(j.metadata_json, '$.submission_item_id'),
                json_extract(j.metadata_json, '$.submission_binding'),
                '{}',
                j.id,
                j.created_at
            FROM jobs AS j
            WHERE json_extract(j.metadata_json, '$.submission_item_id') IS NOT NULL
              AND json_extract(j.metadata_json, '$.submission_binding') IS NOT NULL
            ON CONFLICT(submission_item_id) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "submission_item_receipts" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("submission_item_receipts")}
    if "job_id" in columns:
        with op.batch_alter_table("submission_item_receipts") as batch_op:
            batch_op.drop_column("job_id")
