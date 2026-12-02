"""Align Alembic schema parity with runtime ORM models and clean dangling folder parents."""

import sqlalchemy as sa
from alembic import op

revision = "0018_schema_parity_and_folder_parents"
down_revision = "0017_hidden_jobs"
branch_labels = None
depends_on = None


def _table_names(inspector) -> set[str]:
    return set(inspector.get_table_names())


def _column_names(inspector, table: str) -> set[str]:
    return {col["name"] for col in inspector.get_columns(table)}


def _index_names(inspector, table: str) -> set[str]:
    return {idx["name"] for idx in inspector.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = _table_names(inspector)

    if "ask_index_profiles" not in tables:
        op.create_table(
            "ask_index_profiles",
            sa.Column("id", sa.String(length=80), primary_key=True),
            sa.Column("engine", sa.String(length=32), nullable=False),
            sa.Column("config_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "ask_index_contents" not in tables:
        op.create_table(
            "ask_index_contents",
            sa.Column(
                "profile_id",
                sa.String(length=80),
                sa.ForeignKey("ask_index_profiles.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "content_id",
                sa.String(length=80),
                sa.ForeignKey("content_items.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("source_hash", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False),
            sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("error_code", sa.String(length=64), nullable=True),
            sa.Column("chunking_input_hash", sa.String(length=64), nullable=True),
            sa.Column("chunking_status", sa.String(length=24), nullable=True),
            sa.Column("chunking_model", sa.String(length=200), nullable=True),
            sa.Column("chunking_calls", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("chunking_input_bytes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("chunking_output_tokens", sa.Integer(), nullable=True),
            sa.Column("chunking_error_code", sa.String(length=64), nullable=True),
            sa.Column("chunking_trace", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_ask_index_contents_status", "ask_index_contents", ["status"])
    else:
        if "ix_ask_index_contents_status" not in _index_names(inspector, "ask_index_contents"):
            op.create_index("ix_ask_index_contents_status", "ask_index_contents", ["status"])

    if "ask_index_chunks" not in tables:
        op.create_table(
            "ask_index_chunks",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("stable_id", sa.String(length=64), nullable=False),
            sa.Column(
                "profile_id",
                sa.String(length=80),
                sa.ForeignKey("ask_index_profiles.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "content_id",
                sa.String(length=80),
                sa.ForeignKey("content_items.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("source_kind", sa.String(length=64), nullable=False),
            sa.Column("location_kind", sa.String(length=24), nullable=False),
            sa.Column("source_ref", sa.String(length=120), nullable=False),
            sa.Column("source_refs", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("chunk_ordinal", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("start_seconds", sa.Float(), nullable=True),
            sa.Column("end_seconds", sa.Float(), nullable=True),
            sa.Column("text_hash", sa.String(length=64), nullable=False),
            sa.Column("content_text", sa.Text(), nullable=False),
            sa.UniqueConstraint("stable_id", name="uq_ask_index_chunks_stable_id"),
        )
        op.create_index("ix_ask_index_chunks_profile_id", "ask_index_chunks", ["profile_id"])
        op.create_index("ix_ask_index_chunks_content_id", "ask_index_chunks", ["content_id"])
        op.create_index("ix_ask_index_chunks_chunk_ordinal", "ask_index_chunks", ["chunk_ordinal"])
        op.create_index(
            "ix_ask_index_chunk_source_order",
            "ask_index_chunks",
            ["profile_id", "content_id", "source_kind", "location_kind", "chunk_ordinal"],
        )
    else:
        existing_idx = _index_names(inspector, "ask_index_chunks")
        for idx_name, cols in (
            ("ix_ask_index_chunks_profile_id", ["profile_id"]),
            ("ix_ask_index_chunks_content_id", ["content_id"]),
            ("ix_ask_index_chunks_chunk_ordinal", ["chunk_ordinal"]),
            (
                "ix_ask_index_chunk_source_order",
                ["profile_id", "content_id", "source_kind", "location_kind", "chunk_ordinal"],
            ),
        ):
            if idx_name not in existing_idx:
                op.create_index(idx_name, "ask_index_chunks", cols)

    content_cols = _column_names(inspector, "content_items")
    if "access_url" not in content_cols:
        op.add_column("content_items", sa.Column("access_url", sa.Text(), nullable=True))

    if "rag_sessions" in tables:
        rag_session_cols = _column_names(inspector, "rag_sessions")
        if "archived_at" not in rag_session_cols:
            op.add_column(
                "rag_sessions",
                sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
            )

    summary_cols = _column_names(inspector, "summary_versions")
    for col_name, col_type in (
        ("summary_strength", sa.String(length=16)),
        ("material_level", sa.String(length=8)),
        ("source_version", sa.String(length=80)),
        ("source_scope", sa.JSON()),
        ("processed_source_refs", sa.JSON()),
        ("expected_source_refs", sa.JSON()),
        ("provider", sa.String(length=80)),
        ("model", sa.String(length=200)),
        ("prompt_version", sa.String(length=80)),
    ):
        if col_name not in summary_cols:
            op.add_column("summary_versions", sa.Column(col_name, col_type, nullable=True))

    if "favorite_folders" in tables:
        folder_idx = _index_names(inspector, "favorite_folders")
        if "ix_favorite_folders_parent_id" not in folder_idx:
            op.create_index("ix_favorite_folders_parent_id", "favorite_folders", ["parent_id"])
        op.execute(
            sa.text(
                "UPDATE favorite_folders SET parent_id = NULL "
                "WHERE parent_id IS NOT NULL "
                "AND (parent_id = id OR parent_id NOT IN (SELECT id FROM favorite_folders))"
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = _table_names(inspector)

    if "summary_versions" in tables:
        summary_cols = _column_names(inspector, "summary_versions")
        for col_name in (
            "prompt_version",
            "model",
            "provider",
            "expected_source_refs",
            "processed_source_refs",
            "source_scope",
            "source_version",
            "material_level",
            "summary_strength",
        ):
            if col_name in summary_cols:
                op.drop_column("summary_versions", col_name)

    if "rag_sessions" in tables and "archived_at" in _column_names(inspector, "rag_sessions"):
        op.drop_column("rag_sessions", "archived_at")

    if "content_items" in tables and "access_url" in _column_names(inspector, "content_items"):
        op.drop_column("content_items", "access_url")

    for table in ("ask_index_chunks", "ask_index_contents", "ask_index_profiles"):
        if table in tables:
            op.drop_table(table)
