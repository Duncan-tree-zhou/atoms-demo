"""Add custom session image & MP4 media asset tables (issue #181).

Revision ID: c8e2a4f1b6d9
Revises: a3c9e5f7b2d4
Create Date: 2026-12-30 23:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "c8e2a4f1b6d9"
down_revision = "a3c9e5f7b2d4"
branch_labels = None
depends_on = None

media_storage_backend_enum = postgresql.ENUM(
    "local_fs",
    "aliyun_oss",
    name="media_storage_backend",
    create_type=False,
)
media_asset_kind_enum = postgresql.ENUM(
    "image",
    "video",
    name="media_asset_kind",
    create_type=False,
)
media_asset_status_enum = postgresql.ENUM(
    "uploading",
    "processing",
    "ready",
    "failed",
    "deleting",
    "deleted",
    name="media_asset_status",
    create_type=False,
)
media_variant_name_enum = postgresql.ENUM(
    "source",
    "web",
    "thumb",
    "poster",
    "agent_preview",
    name="media_variant_name",
    create_type=False,
)
asset_binding_scope_enum = postgresql.ENUM(
    "session_draft",
    "published_snapshot",
    name="asset_binding_scope",
    create_type=False,
)
asset_binding_status_enum = postgresql.ENUM(
    "staging",
    "active",
    "revoked",
    "deleted",
    name="asset_binding_status",
    create_type=False,
)
media_upload_status_enum = postgresql.ENUM(
    "open",
    "completed",
    "aborted",
    "expired",
    name="media_upload_status",
    create_type=False,
)


def upgrade() -> None:
    """Create the 4-table media core plus media_uploads tracking table."""
    bind = op.get_bind()
    media_storage_backend_enum.create(bind, checkfirst=True)
    media_asset_kind_enum.create(bind, checkfirst=True)
    media_asset_status_enum.create(bind, checkfirst=True)
    media_variant_name_enum.create(bind, checkfirst=True)
    asset_binding_scope_enum.create(bind, checkfirst=True)
    asset_binding_status_enum.create(bind, checkfirst=True)
    media_upload_status_enum.create(bind, checkfirst=True)

    op.create_table(
        "media_blobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("storage_backend", media_storage_backend_enum, nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column(
            "ref_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sha256", name="uq_media_blobs_sha256"),
        sa.CheckConstraint("size_bytes >= 0", name="ck_media_blobs_size_nonneg"),
        sa.CheckConstraint("ref_count >= 0", name="ck_media_blobs_ref_count_nonneg"),
    )
    op.create_index("ix_media_blobs_ref_count", "media_blobs", ["ref_count"])
    op.create_index(
        "ix_media_blobs_storage_backend",
        "media_blobs",
        ["storage_backend"],
    )

    op.create_table(
        "media_assets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", media_asset_kind_enum, nullable=False),
        sa.Column(
            "status",
            media_asset_status_enum,
            nullable=False,
            server_default=sa.text("'uploading'"),
        ),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column(
            "size_bytes",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("alt_text", sa.String(length=500), nullable=True),
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("size_bytes >= 0", name="ck_media_assets_size_nonneg"),
        sa.CheckConstraint(
            "width IS NULL OR width >= 1",
            name="ck_media_assets_width_pos",
        ),
        sa.CheckConstraint(
            "height IS NULL OR height >= 1",
            name="ck_media_assets_height_pos",
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 1",
            name="ck_media_assets_duration_pos",
        ),
    )
    op.create_index("ix_media_assets_status", "media_assets", ["status"])
    op.create_index("ix_media_assets_created_at", "media_assets", ["created_at"])

    op.create_table(
        "media_variants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("blob_id", sa.Uuid(), nullable=False),
        sa.Column("variant_name", media_variant_name_enum, nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["asset_id"], ["media_assets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["blob_id"], ["media_blobs.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint(
            "asset_id",
            "variant_name",
            name="uq_media_variants_asset_variant",
        ),
        sa.CheckConstraint("size_bytes >= 0", name="ck_media_variants_size_nonneg"),
        sa.CheckConstraint(
            "width IS NULL OR width >= 1",
            name="ck_media_variants_width_pos",
        ),
        sa.CheckConstraint(
            "height IS NULL OR height >= 1",
            name="ck_media_variants_height_pos",
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 1",
            name="ck_media_variants_duration_pos",
        ),
    )
    op.create_index("ix_media_variants_asset_id", "media_variants", ["asset_id"])
    op.create_index("ix_media_variants_blob_id", "media_variants", ["blob_id"])

    op.create_table(
        "asset_bindings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("scope", asset_binding_scope_enum, nullable=False),
        sa.Column("publish_version", sa.String(length=64), nullable=True),
        sa.Column("public_token", sa.String(length=64), nullable=True),
        sa.Column("status", asset_binding_status_enum, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["asset_id"], ["media_assets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("public_token", name="uq_asset_bindings_public_token"),
    )
    op.create_index(
        "ix_asset_bindings_session_scope_status",
        "asset_bindings",
        ["session_id", "scope", "status"],
    )
    op.create_index("ix_asset_bindings_asset_id", "asset_bindings", ["asset_id"])
    op.create_index(
        "uq_asset_bindings_active_draft",
        "asset_bindings",
        ["session_id", "asset_id"],
        unique=True,
        postgresql_where=sa.text("scope = 'session_draft' AND status = 'active'"),
    )
    op.create_index(
        "ix_asset_bindings_published_version",
        "asset_bindings",
        ["session_id", "publish_version"],
        postgresql_where=sa.text("scope = 'published_snapshot'"),
    )

    op.create_table(
        "media_uploads",
        sa.Column("upload_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("declared_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("declared_mime", sa.String(length=128), nullable=False),
        sa.Column("expected_sha256", sa.String(length=64), nullable=True),
        sa.Column("part_size_bytes", sa.Integer(), nullable=False),
        sa.Column("max_parts", sa.Integer(), nullable=False),
        sa.Column(
            "parts_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "status",
            media_upload_status_enum,
            nullable=False,
            server_default=sa.text("'open'"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("upload_id"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["asset_id"], ["media_assets.id"], ondelete="CASCADE"),
        sa.CheckConstraint(
            "declared_size_bytes >= 1",
            name="ck_media_uploads_size_pos",
        ),
        sa.CheckConstraint(
            "part_size_bytes >= 1",
            name="ck_media_uploads_part_size_pos",
        ),
        sa.CheckConstraint(
            "max_parts >= 1 AND max_parts <= 64",
            name="ck_media_uploads_max_parts_bounds",
        ),
    )
    op.create_index(
        "ix_media_uploads_session_status",
        "media_uploads",
        ["session_id", "status"],
    )
    op.create_index("ix_media_uploads_asset_id", "media_uploads", ["asset_id"])
    op.create_index("ix_media_uploads_expires_at", "media_uploads", ["expires_at"])


def downgrade() -> None:
    """Drop all media asset tables and enums cleanly (other data preserved)."""
    op.drop_index("ix_media_uploads_expires_at", table_name="media_uploads")
    op.drop_index("ix_media_uploads_asset_id", table_name="media_uploads")
    op.drop_index("ix_media_uploads_session_status", table_name="media_uploads")
    op.drop_table("media_uploads")

    op.drop_index("ix_asset_bindings_published_version", table_name="asset_bindings")
    op.drop_index("uq_asset_bindings_active_draft", table_name="asset_bindings")
    op.drop_index("ix_asset_bindings_asset_id", table_name="asset_bindings")
    op.drop_index("ix_asset_bindings_session_scope_status", table_name="asset_bindings")
    op.drop_table("asset_bindings")

    op.drop_index("ix_media_variants_blob_id", table_name="media_variants")
    op.drop_index("ix_media_variants_asset_id", table_name="media_variants")
    op.drop_table("media_variants")

    op.drop_index("ix_media_assets_created_at", table_name="media_assets")
    op.drop_index("ix_media_assets_status", table_name="media_assets")
    op.drop_table("media_assets")

    op.drop_index("ix_media_blobs_storage_backend", table_name="media_blobs")
    op.drop_index("ix_media_blobs_ref_count", table_name="media_blobs")
    op.drop_table("media_blobs")

    bind = op.get_bind()
    media_upload_status_enum.drop(bind, checkfirst=True)
    asset_binding_status_enum.drop(bind, checkfirst=True)
    asset_binding_scope_enum.drop(bind, checkfirst=True)
    media_variant_name_enum.drop(bind, checkfirst=True)
    media_asset_status_enum.drop(bind, checkfirst=True)
    media_asset_kind_enum.drop(bind, checkfirst=True)
    media_storage_backend_enum.drop(bind, checkfirst=True)
