"""Hide completed jobs without removing their history records."""

import sqlalchemy as sa
from alembic import op

revision = "0017_hidden_jobs"
down_revision = "0016_summary_style"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("jobs")}
    if "hidden_at" not in columns:
        op.add_column("jobs", sa.Column("hidden_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    # Keep hidden markers if the migration revision is rolled back.
    pass
