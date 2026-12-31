"""SQLAlchemy models for custom session image and MP4 media assets."""

import enum
import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from atoms_backend.db.base import Base
from atoms_backend.time_utils import utc_now


class MediaStorageBackend(enum.StrEnum):
    """Physical blob storage backend."""

    LOCAL_FS = "local_fs"
    ALIYUN_OSS = "aliyun_oss"


class MediaAssetKind(enum.StrEnum):
    """Logical media asset kind."""

    IMAGE = "image"
    VIDEO = "video"


class MediaAssetStatus(enum.StrEnum):
    """Lifecycle status of a logical media asset."""

    UPLOADING = "uploading"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    DELETING = "deleting"
    DELETED = "deleted"


class MediaVariantName(enum.StrEnum):
    """Derived media representation name."""

    SOURCE = "source"
    WEB = "web"
    THUMB = "thumb"
    POSTER = "poster"
    AGENT_PREVIEW = "agent_preview"


class AssetBindingScope(enum.StrEnum):
    """Scope of a session-to-asset binding."""

    SESSION_DRAFT = "session_draft"
    PUBLISHED_SNAPSHOT = "published_snapshot"


class AssetBindingStatus(enum.StrEnum):
    """Lifecycle state of an asset binding."""

    STAGING = "staging"
    ACTIVE = "active"
    REVOKED = "revoked"
    DELETED = "deleted"


class MediaUploadStatus(enum.StrEnum):
    """Lifecycle state of a chunked upload session."""

    OPEN = "open"
    COMPLETED = "completed"
    ABORTED = "aborted"
    EXPIRED = "expired"


def _enum_values(enum_cls: type[enum.StrEnum]) -> list[str]:
    """Return the string values stored in PostgreSQL enums."""
    return [member.value for member in enum_cls]


def _json_type() -> sa.types.TypeEngine[Any]:
    """Return a JSON column type using JSONB on PostgreSQL."""
    return sa.JSON().with_variant(
        postgresql.JSONB(astext_type=sa.Text()),
        "postgresql",
    )


class MediaBlob(Base):
    """Content-addressed physical media blob with per-blob backend routing."""

    __tablename__ = "media_blobs"
    __table_args__ = (
        sa.UniqueConstraint("sha256", name="uq_media_blobs_sha256"),
        sa.CheckConstraint("size_bytes >= 0", name="ck_media_blobs_size_nonneg"),
        sa.CheckConstraint("ref_count >= 0", name="ck_media_blobs_ref_count_nonneg"),
        sa.Index("ix_media_blobs_ref_count", "ref_count"),
        sa.Index("ix_media_blobs_storage_backend", "storage_backend"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    sha256: Mapped[str] = mapped_column(sa.String(length=64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(sa.BigInteger(), nullable=False)
    mime_type: Mapped[str] = mapped_column(sa.String(length=128), nullable=False)
    storage_backend: Mapped[MediaStorageBackend] = mapped_column(
        sa.Enum(
            MediaStorageBackend,
            name="media_storage_backend",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
    )
    storage_key: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    ref_count: Mapped[int] = mapped_column(
        sa.Integer(),
        nullable=False,
        default=0,
        server_default=sa.text("0"),
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )


class MediaAsset(Base):
    """Logical media asset decoupled from sessions for future library reuse."""

    __tablename__ = "media_assets"
    __table_args__ = (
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
        sa.Index("ix_media_assets_status", "status"),
        sa.Index("ix_media_assets_created_at", "created_at"),
        sa.Index("ix_media_assets_owner_id", "owner_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    kind: Mapped[MediaAssetKind] = mapped_column(
        sa.Enum(
            MediaAssetKind,
            name="media_asset_kind",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
    )
    status: Mapped[MediaAssetStatus] = mapped_column(
        sa.Enum(
            MediaAssetStatus,
            name="media_asset_status",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
        default=MediaAssetStatus.UPLOADING,
        server_default=sa.text("'uploading'"),
    )
    display_name: Mapped[str] = mapped_column(sa.String(length=200), nullable=False)
    original_filename: Mapped[str] = mapped_column(
        sa.String(length=255),
        nullable=False,
    )
    mime_type: Mapped[str] = mapped_column(sa.String(length=128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(
        sa.BigInteger(),
        nullable=False,
        default=0,
        server_default=sa.text("0"),
    )
    sha256: Mapped[str | None] = mapped_column(sa.String(length=64), nullable=True)
    width: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)
    height: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)
    alt_text: Mapped[str | None] = mapped_column(sa.String(length=500), nullable=True)
    tags: Mapped[Any] = mapped_column(
        _json_type(),
        nullable=False,
        default=list,
        server_default=sa.text("'[]'::jsonb"),
    )
    error_code: Mapped[str | None] = mapped_column(sa.String(length=64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(
        sa.String(length=300),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )


class MediaVariant(Base):
    """Derived representation of a logical media asset backed by a MediaBlob."""

    __tablename__ = "media_variants"
    __table_args__ = (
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
        sa.Index("ix_media_variants_asset_id", "asset_id"),
        sa.Index("ix_media_variants_blob_id", "blob_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("media_assets.id", ondelete="CASCADE"),
        nullable=False,
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("media_blobs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    variant_name: Mapped[MediaVariantName] = mapped_column(
        sa.Enum(
            MediaVariantName,
            name="media_variant_name",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
    )
    mime_type: Mapped[str] = mapped_column(sa.String(length=128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(sa.BigInteger(), nullable=False)
    width: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)
    height: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )


class AssetBinding(Base):
    """Polymorphic binding isolating session draft assets from published snapshots."""

    __tablename__ = "asset_bindings"
    __table_args__ = (
        sa.UniqueConstraint("public_token", name="uq_asset_bindings_public_token"),
        sa.Index(
            "ix_asset_bindings_session_scope_status",
            "session_id",
            "scope",
            "status",
        ),
        sa.Index("ix_asset_bindings_asset_id", "asset_id"),
        sa.Index(
            "uq_asset_bindings_active_draft",
            "session_id",
            "asset_id",
            unique=True,
            postgresql_where=sa.text(
                "scope = 'session_draft' AND status = 'active'",
            ),
        ),
        sa.Index(
            "ix_asset_bindings_published_version",
            "session_id",
            "publish_version",
            postgresql_where=sa.text("scope = 'published_snapshot'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("media_assets.id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    scope: Mapped[AssetBindingScope] = mapped_column(
        sa.Enum(
            AssetBindingScope,
            name="asset_binding_scope",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
    )
    publish_version: Mapped[str | None] = mapped_column(
        sa.String(length=64),
        nullable=True,
    )
    public_token: Mapped[str | None] = mapped_column(
        sa.String(length=64),
        nullable=True,
    )
    status: Mapped[AssetBindingStatus] = mapped_column(
        sa.Enum(
            AssetBindingStatus,
            name="asset_binding_status",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
    )


class MediaUpload(Base):
    """Transient chunked binary upload tracking row."""

    __tablename__ = "media_uploads"
    __table_args__ = (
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
        sa.Index("ix_media_uploads_session_status", "session_id", "status"),
        sa.Index("ix_media_uploads_asset_id", "asset_id"),
        sa.Index("ix_media_uploads_expires_at", "expires_at"),
    )

    upload_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("media_assets.id", ondelete="CASCADE"),
        nullable=False,
    )
    declared_size_bytes: Mapped[int] = mapped_column(sa.BigInteger(), nullable=False)
    declared_mime: Mapped[str] = mapped_column(sa.String(length=128), nullable=False)
    expected_sha256: Mapped[str | None] = mapped_column(
        sa.String(length=64),
        nullable=True,
    )
    part_size_bytes: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    max_parts: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    parts_json: Mapped[Any] = mapped_column(
        _json_type(),
        nullable=False,
        default=dict,
        server_default=sa.text("'{}'::jsonb"),
    )
    status: Mapped[MediaUploadStatus] = mapped_column(
        sa.Enum(
            MediaUploadStatus,
            name="media_upload_status",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
        default=MediaUploadStatus.OPEN,
        server_default=sa.text("'open'"),
    )
    expires_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )
