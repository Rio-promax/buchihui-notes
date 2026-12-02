"""Add independent tags, nested folders and the persistent content introduction."""

from collections.abc import Sequence
from datetime import datetime, timezone
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision: str = "0010_knowledge_library_taxonomy"
down_revision: str | Sequence[str] | None = "0009_job_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("content_items") as batch:
        batch.add_column(sa.Column("introduction", sa.Text(), nullable=False, server_default=""))

    with op.batch_alter_table("favorite_folders") as batch:
        batch.add_column(sa.Column("parent_id", sa.String(length=80), nullable=True))
        batch.create_index("ix_favorite_folders_parent_id", ["parent_id"])
        batch.create_foreign_key(
            "fk_favorite_folders_parent_id",
            "favorite_folders",
            ["parent_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "tags",
        sa.Column("id", sa.String(length=80), nullable=False),
        sa.Column("user_id", sa.String(length=80), nullable=False, server_default="local"),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "name", name="uq_tags_user_name"),
    )
    op.create_index("ix_tags_user_id", "tags", ["user_id"])
    op.create_table(
        "content_tags",
        sa.Column("content_id", sa.String(length=80), nullable=False),
        sa.Column("tag_id", sa.String(length=80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["content_id"], ["content_items.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tag_id"], ["tags.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("content_id", "tag_id"),
    )
    op.create_index("ix_content_tags_tag_id", "content_tags", ["tag_id"])

    bind = op.get_bind()
    content_items = sa.table(
        "content_items",
        sa.column("id", sa.String(length=80)),
        sa.column("category", sa.String(length=120)),
    )
    tags = sa.table(
        "tags",
        sa.column("id", sa.String(length=80)),
        sa.column("user_id", sa.String(length=80)),
        sa.column("name", sa.String(length=120)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    content_tags = sa.table(
        "content_tags",
        sa.column("content_id", sa.String(length=80)),
        sa.column("tag_id", sa.String(length=80)),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    category_tag_ids: dict[str, str] = {}
    now = datetime.now(timezone.utc)
    legacy_rows = bind.execute(
        sa.select(content_items.c.id, content_items.c.category).where(
            content_items.c.category.is_not(None),
            content_items.c.category != "",
        )
    )
    for content_id, category in legacy_rows:
        name = str(category).strip()
        if not name or name == "未分类":
            continue
        tag_id = category_tag_ids.get(name)
        if tag_id is None:
            tag_id = f"tag_{uuid4().hex}"
            category_tag_ids[name] = tag_id
            bind.execute(
                sa.insert(tags).values(
                    id=tag_id,
                    user_id="local",
                    name=name,
                    created_at=now,
                    updated_at=now,
                )
            )
        bind.execute(
            sa.insert(content_tags).values(
                content_id=content_id,
                tag_id=tag_id,
                created_at=now,
            )
        )


def downgrade() -> None:
    op.drop_index("ix_content_tags_tag_id", table_name="content_tags")
    op.drop_table("content_tags")
    op.drop_index("ix_tags_user_id", table_name="tags")
    op.drop_table("tags")
    with op.batch_alter_table("favorite_folders") as batch:
        batch.drop_constraint("fk_favorite_folders_parent_id", type_="foreignkey")
        batch.drop_index("ix_favorite_folders_parent_id")
        batch.drop_column("parent_id")
    with op.batch_alter_table("content_items") as batch:
        batch.drop_column("introduction")
