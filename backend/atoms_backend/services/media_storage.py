"""Pluggable content-addressed BlobStore (LocalFS + Aliyun OSS S3-compatible).

All physical media storage operations go through :class:`BlobStore` and
:class:`BlobStoreRouter`. Every ``media_blobs`` row records its own
``storage_backend``, enabling automatic zero-downtime dual-read across
``local_fs`` and ``aliyun_oss``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlencode, urlsplit

import httpx

from atoms_backend.db.models.media_model import MediaStorageBackend
from atoms_backend.settings import settings

logger = logging.getLogger(__name__)

STREAM_CHUNK_SIZE = 65_536
PUBLIC_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{22,48}$")
PUBLIC_FILENAME_PATTERN = re.compile(r"^[a-z_]+\.[a-z0-9]{2,5}$")
LOCAL_BLOB_KEY_PATTERN = re.compile(
    r"^sha256/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{64}$",
)
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MAX_PRESIGN_TTL_SECONDS = 300
S3_REQUEST_TIMEOUT_SECONDS = 30.0
S3_UPLOAD_TIMEOUT_SECONDS = 120.0
LOCAL_DIR_MODE = 0o700
LOCAL_FILE_MODE = 0o600
PUBLIC_DIR_MODE = 0o755
PUBLIC_FILE_MODE = 0o644


class BlobStoreError(RuntimeError):
    """Base error raised by a BlobStore implementation."""


class BlobNotFoundError(BlobStoreError):
    """Raised when a requested blob object does not exist in storage."""


class BlobStoreUnavailableError(BlobStoreError):
    """Raised when the configured storage backend is unavailable or misconfigured."""


@dataclass(frozen=True, slots=True)
class StoredBlobRef:
    """Result returned after storing a content-addressed private blob."""

    storage_backend: MediaStorageBackend
    storage_key: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class FreeSpaceStatus:
    """Host disk free-space observation for the 20% watermark guard."""

    free_bytes: int
    total_bytes: int
    free_pct: float
    ok: bool


def sanitize_disposition_filename(name: str, fallback: str = "asset") -> str:
    """Return a strictly safe ASCII filename for Content-Disposition inline headers."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name).strip("._")
    if not cleaned:
        cleaned = fallback
    return cleaned[:120]


def validate_public_token(token: str) -> str:
    """Validate a public snapshot token against the strict URL-safe format."""
    if not isinstance(token, str) or not PUBLIC_TOKEN_PATTERN.fullmatch(token):
        raise BlobStoreError("Invalid public media token.")
    return token


def validate_public_filename(filename: str) -> str:
    """Validate a canonical published variant filename such as ``web.webp``."""
    if not isinstance(filename, str) or not PUBLIC_FILENAME_PATTERN.fullmatch(
        filename,
    ):
        raise BlobStoreError("Invalid public media filename.")
    return filename


def validate_sha256(digest: str) -> str:
    """Validate a lowercase 64-hex SHA-256 string."""
    if not isinstance(digest, str) or not SHA256_HEX_PATTERN.fullmatch(digest):
        raise BlobStoreError("Invalid SHA-256 digest.")
    return digest


def check_filesystem_free_space(
    path: Path,
    *,
    min_free_pct: float | None = None,
) -> FreeSpaceStatus:
    """Check free disk percentage on ``path`` (or its nearest existing parent)."""
    threshold = (
        settings.media_disk_min_free_pct
        if min_free_pct is None
        else float(min_free_pct)
    )
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        st = os.statvfs(probe)
    except OSError as exc:
        raise BlobStoreUnavailableError(
            "Could not check host storage free space.",
        ) from exc
    total = int(st.f_blocks) * int(st.f_frsize)
    free = int(st.f_bavail) * int(st.f_frsize)
    free_pct = 0.0 if total <= 0 else (free / total) * 100.0
    return FreeSpaceStatus(
        free_bytes=free,
        total_bytes=total,
        free_pct=free_pct,
        ok=free_pct >= threshold,
    )


class BlobStore(Protocol):
    """Abstract interface for private media blobs and published media snapshots."""

    backend: MediaStorageBackend

    async def put_private_blob(
        self,
        *,
        sha256: str,
        source_path: Path,
        mime_type: str,
        size_bytes: int,
    ) -> StoredBlobRef:
        """Store a content-addressed private blob idempotently from ``source_path``."""

    def open_private_stream(
        self,
        storage_key: str,
        *,
        start: int = 0,
        end: int | None = None,
    ) -> AsyncIterator[bytes]:
        """Stream private blob bytes for ``[start, end]`` (inclusive)."""

    async def read_private_bytes(
        self,
        storage_key: str,
        *,
        max_bytes: int,
    ) -> bytes:
        """Read a bounded private blob (e.g. agent_preview JPEG) into memory."""

    async def blob_exists(self, storage_key: str) -> bool:
        """Return whether a private blob key physically exists."""

    def presign_private_get(
        self,
        storage_key: str,
        *,
        mime_type: str,
        filename: str,
        ttl_seconds: int,
    ) -> str | None:
        """Return a short-lived private presigned GET URL, or None if unsupported."""

    async def publish_public_object(
        self,
        *,
        private_key: str,
        public_token: str,
        filename: str,
        mime_type: str,
        source_store: BlobStore | None = None,
    ) -> str:
        """Materialize an immutable public media object under ``m/<token>/<file>``."""

    async def revoke_public_prefix(self, public_token: str) -> None:
        """Remove all public objects under ``m/<public_token>/`` idempotently."""

    async def delete_private_blob(self, storage_key: str) -> None:
        """Delete a private blob idempotently."""

    async def check_free_space(
        self,
        *,
        min_free_pct: float | None = None,
    ) -> FreeSpaceStatus:
        """Check whether free disk space satisfies the configured watermark."""


def _write_all_fd(fd: int, data: bytes) -> None:
    """Write all bytes to a file descriptor, handling POSIX short writes."""
    view = memoryview(data)
    written = 0
    while written < len(view):
        written += os.write(fd, view[written:])


async def _iter_file_chunks(source_path: Path) -> AsyncIterator[bytes]:
    """Stream regular file bytes in bounded chunks without following symlinks."""
    fd = await asyncio.to_thread(
        os.open,
        source_path,
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        while True:
            chunk = await asyncio.to_thread(os.read, fd, STREAM_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk
    finally:
        with contextlib.suppress(OSError):
            await asyncio.to_thread(os.close, fd)


def _ensure_real_dir(path: Path, *, mode: int) -> None:
    """Create a real directory without following symlinks on any new component."""
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise BlobStoreError("Media storage directory path is not a directory.")
        return
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise BlobStoreError("Media storage directory path is not a directory.")


def _assert_no_symlink_components(root: Path, relative_parts: tuple[str, ...]) -> Path:
    """Traverse relative path components under ``root``, rejecting symlinks."""
    current = root
    for part in relative_parts:
        if not part or part in {".", ".."} or "/" in part or "\\" in part:
            raise BlobStoreError("Invalid storage path component.")
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise BlobStoreError("Symlink detected inside media storage tree.")
    return current


def _atomic_copy_file(
    source_path: Path,
    dest_path: Path,
    *,
    file_mode: int,
    dir_mode: int,
) -> int:
    """Copy a regular file atomically via ``O_NOFOLLOW`` temp file + replace."""
    _ensure_real_dir(dest_path.parent, mode=dir_mode)
    src_fd = os.open(source_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    total = 0
    tmp_path = dest_path.parent / f".{dest_path.name}.tmp-{secrets.token_hex(8)}"
    dst_fd: int | None = None
    try:
        src_info = os.fstat(src_fd)
        if not stat.S_ISREG(src_info.st_mode):
            raise BlobStoreError("Source blob path is not a regular file.")
        dst_fd = os.open(
            tmp_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            file_mode,
        )
        while True:
            chunk = os.read(src_fd, STREAM_CHUNK_SIZE)
            if not chunk:
                break
            view = memoryview(chunk)
            written = 0
            while written < len(view):
                written += os.write(dst_fd, view[written:])
            total += len(chunk)
        os.fchmod(dst_fd, file_mode)
        os.fsync(dst_fd)
        os.close(dst_fd)
        dst_fd = None
        tmp_path.replace(dest_path)
        return total
    except BaseException:
        if dst_fd is not None:
            with contextlib.suppress(OSError):
                os.close(dst_fd)
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    finally:
        with contextlib.suppress(OSError):
            os.close(src_fd)


def _atomic_write_stream_chunks(
    dest_path: Path,
    *,
    file_mode: int,
    dir_mode: int,
) -> tuple[Path, int]:
    """Open a new temp file next to ``dest_path`` with ``O_NOFOLLOW``."""
    _ensure_real_dir(dest_path.parent, mode=dir_mode)
    tmp_path = dest_path.parent / f".{dest_path.name}.tmp-{secrets.token_hex(8)}"
    fd = os.open(
        tmp_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        file_mode,
    )
    return tmp_path, fd


class LocalFSBlobStore:
    """Content-addressed local filesystem BlobStore with Caddy parity."""

    backend = MediaStorageBackend.LOCAL_FS

    def __init__(
        self,
        *,
        blobs_root: Path | None = None,
        published_root: Path | None = None,
    ) -> None:
        self._blobs_root = blobs_root
        self._published_root = published_root

    @property
    def blobs_root(self) -> Path:
        """Return the private content-addressed blobs root directory."""
        return (
            self._blobs_root
            if self._blobs_root is not None
            else settings.media_blobs_path
        )

    @property
    def published_root(self) -> Path:
        """Return the published-media root directory containing ``m/``."""
        return (
            self._published_root
            if self._published_root is not None
            else settings.published_media_path
        )

    @staticmethod
    def storage_key_for(sha256: str) -> str:
        """Return the canonical LocalFS key ``sha256/<ab>/<cd>/<sha256>``."""
        digest = validate_sha256(sha256)
        return f"sha256/{digest[:2]}/{digest[2:4]}/{digest}"

    def _resolve_blob_path(self, storage_key: str) -> Path:
        """Validate ``storage_key`` and resolve it safely under ``blobs_root``."""
        if not LOCAL_BLOB_KEY_PATTERN.fullmatch(storage_key):
            raise BlobStoreError("Invalid local blob storage key.")
        parts = tuple(storage_key.split("/"))
        return _assert_no_symlink_components(self.blobs_root, parts)

    def _resolve_public_dir(self, public_token: str) -> Path:
        """Resolve ``<published_root>/m/<public_token>`` safely."""
        token = validate_public_token(public_token)
        return _assert_no_symlink_components(self.published_root, ("m", token))

    async def put_private_blob(
        self,
        *,
        sha256: str,
        source_path: Path,
        mime_type: str,
        size_bytes: int,
    ) -> StoredBlobRef:
        """Store a content-addressed blob atomically under ``media-blobs/``."""
        del mime_type
        digest = validate_sha256(sha256)
        key = self.storage_key_for(digest)
        written = await asyncio.to_thread(
            self._put_sync,
            key,
            source_path,
            size_bytes,
        )
        return StoredBlobRef(
            storage_backend=self.backend,
            storage_key=key,
            size_bytes=written,
            sha256=digest,
        )

    def _put_sync(self, key: str, source_path: Path, expected_size: int) -> int:
        _ensure_real_dir(self.blobs_root, mode=LOCAL_DIR_MODE)
        dest = self._resolve_blob_path(key)
        try:
            existing = dest.lstat()
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode):
                raise BlobStoreError("Existing blob path is not a regular file.")
            if existing.st_size == expected_size:
                return int(existing.st_size)
        return _atomic_copy_file(
            source_path,
            dest,
            file_mode=LOCAL_FILE_MODE,
            dir_mode=LOCAL_DIR_MODE,
        )

    async def open_private_stream(
        self,
        storage_key: str,
        *,
        start: int = 0,
        end: int | None = None,
    ) -> AsyncIterator[bytes]:
        """Yield regular-file chunks from ``[start, end]`` without symlinks."""
        path = self._resolve_blob_path(storage_key)
        try:
            fd = await asyncio.to_thread(
                os.open,
                path,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            )
        except FileNotFoundError as exc:
            raise BlobNotFoundError("Media blob not found.") from exc
        except OSError as exc:
            raise BlobStoreUnavailableError("Media blob could not be opened.") from exc
        try:
            info = await asyncio.to_thread(os.fstat, fd)
            if not stat.S_ISREG(info.st_mode):
                raise BlobStoreError("Media blob path is not a regular file.")
            file_size = int(info.st_size)
            last = file_size - 1 if end is None else min(end, file_size - 1)
            if start < 0 or (file_size > 0 and start > last):
                return
            remaining = (last - start + 1) if file_size > 0 else 0
            if start > 0:
                await asyncio.to_thread(os.lseek, fd, start, os.SEEK_SET)
            while remaining > 0:
                to_read = min(STREAM_CHUNK_SIZE, remaining)
                chunk = await asyncio.to_thread(os.read, fd, to_read)
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
        finally:
            with contextlib.suppress(OSError):
                await asyncio.to_thread(os.close, fd)

    async def read_private_bytes(
        self,
        storage_key: str,
        *,
        max_bytes: int,
    ) -> bytes:
        """Read up to ``max_bytes`` from a local private blob."""
        chunks: list[bytes] = []
        total = 0
        async for chunk in self.open_private_stream(storage_key):
            total += len(chunk)
            if total > max_bytes:
                raise BlobStoreError("Media blob exceeds read limit.")
            chunks.append(chunk)
        return b"".join(chunks)

    async def blob_exists(self, storage_key: str) -> bool:
        """Return True if the private blob exists as a regular file."""
        return await asyncio.to_thread(self._blob_exists_sync, storage_key)

    def _blob_exists_sync(self, storage_key: str) -> bool:
        try:
            path = self._resolve_blob_path(storage_key)
            info = path.lstat()
        except (FileNotFoundError, BlobStoreError, OSError):
            return False
        return not stat.S_ISLNK(info.st_mode) and stat.S_ISREG(info.st_mode)

    def presign_private_get(
        self,
        storage_key: str,
        *,
        mime_type: str,
        filename: str,
        ttl_seconds: int,
    ) -> str | None:
        """LocalFS streams directly through FastAPI and does not presign URLs."""
        del storage_key, mime_type, filename, ttl_seconds
        return None

    async def publish_public_object(
        self,
        *,
        private_key: str,
        public_token: str,
        filename: str,
        mime_type: str,
        source_store: BlobStore | None = None,
    ) -> str:
        """Materialize ``published-media/m/<public_token>/<filename>`` safely."""
        del mime_type
        token = validate_public_token(public_token)
        safe_name = validate_public_filename(filename)
        public_dir = self._resolve_public_dir(token)
        dest = public_dir / safe_name
        if source_store is None or source_store.backend == self.backend:
            src_path = self._resolve_blob_path(private_key)
            await asyncio.to_thread(
                self._publish_from_local_sync,
                src_path,
                dest,
            )
        else:
            await self._publish_from_remote(source_store, private_key, dest)
        return f"m/{token}/{safe_name}"

    def _publish_from_local_sync(self, src_path: Path, dest: Path) -> None:
        _ensure_real_dir(self.published_root, mode=PUBLIC_DIR_MODE)
        _ensure_real_dir(self.published_root / "m", mode=PUBLIC_DIR_MODE)
        _atomic_copy_file(
            src_path,
            dest,
            file_mode=PUBLIC_FILE_MODE,
            dir_mode=PUBLIC_DIR_MODE,
        )

    async def _publish_from_remote(
        self,
        source_store: BlobStore,
        private_key: str,
        dest: Path,
    ) -> None:
        await asyncio.to_thread(
            _ensure_real_dir,
            self.published_root,
            mode=PUBLIC_DIR_MODE,
        )
        await asyncio.to_thread(
            _ensure_real_dir,
            self.published_root / "m",
            mode=PUBLIC_DIR_MODE,
        )
        tmp_path, fd = await asyncio.to_thread(
            _atomic_write_stream_chunks,
            dest,
            file_mode=PUBLIC_FILE_MODE,
            dir_mode=PUBLIC_DIR_MODE,
        )
        try:
            async for chunk in source_store.open_private_stream(private_key):
                await asyncio.to_thread(_write_all_fd, fd, chunk)
            await asyncio.to_thread(os.fchmod, fd, PUBLIC_FILE_MODE)
            await asyncio.to_thread(os.fsync, fd)
            await asyncio.to_thread(os.close, fd)
            fd = -1
            await asyncio.to_thread(tmp_path.replace, dest)
        except BaseException:
            if fd >= 0:
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(os.close, fd)
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise

    async def revoke_public_prefix(self, public_token: str) -> None:
        """Remove ``published-media/m/<public_token>/`` without following symlinks."""
        token = validate_public_token(public_token)
        await asyncio.to_thread(self._revoke_sync, token)

    def _revoke_sync(self, token: str) -> None:
        m_root = self.published_root / "m"
        try:
            m_info = m_root.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(m_info.st_mode) or not stat.S_ISDIR(m_info.st_mode):
            raise BlobStoreError("Published media root is not a real directory.")
        target = m_root / token
        try:
            info = target.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)

    async def delete_private_blob(self, storage_key: str) -> None:
        """Remove a private content-addressed blob idempotently."""
        await asyncio.to_thread(self._delete_sync, storage_key)

    def _delete_sync(self, storage_key: str) -> None:
        path = self._resolve_blob_path(storage_key)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise BlobStoreError("Refusing to delete non-regular blob path.")
        path.unlink(missing_ok=True)

    async def check_free_space(
        self,
        *,
        min_free_pct: float | None = None,
    ) -> FreeSpaceStatus:
        """Check local host filesystem free space for the media blobs tree."""
        return await asyncio.to_thread(
            check_filesystem_free_space,
            self.blobs_root,
            min_free_pct=min_free_pct,
        )

    def list_private_keys(self) -> list[str]:
        """List all private blob keys currently stored under ``blobs_root``."""
        sha_root = self.blobs_root / "sha256"
        if not sha_root.is_dir() or sha_root.is_symlink():
            return []
        keys: list[str] = []
        for level1 in sorted(sha_root.iterdir()):
            if level1.is_symlink() or not level1.is_dir():
                continue
            for level2 in sorted(level1.iterdir()):
                if level2.is_symlink() or not level2.is_dir():
                    continue
                for entry in sorted(level2.iterdir()):
                    if entry.is_symlink() or not entry.is_file():
                        continue
                    rel = f"sha256/{level1.name}/{level2.name}/{entry.name}"
                    if LOCAL_BLOB_KEY_PATTERN.fullmatch(rel):
                        keys.append(rel)
        return keys


def _s3_uri_encode(value: str, *, safe: str = "/") -> str:
    """RFC 3986 percent-encoding required by AWS Signature Version 4."""
    return quote(value, safe=safe)


def _sigv4_signing_key(
    secret_key: str,
    date_stamp: str,
    region: str,
    service: str = "s3",
) -> bytes:
    """Derive the AWS SigV4 signing key."""
    k_date = hmac.new(
        f"AWS4{secret_key}".encode(),
        date_stamp.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    k_region = hmac.new(k_date, region.encode("utf-8"), hashlib.sha256).digest()
    k_service = hmac.new(k_region, service.encode("utf-8"), hashlib.sha256).digest()
    return hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()


def _normalize_oss_region(region: str) -> str:
    """Return a clean region string for SigV4 scope (default ``cn-hangzhou``)."""
    cleaned = region.strip()
    if cleaned.startswith("oss-"):
        cleaned = cleaned[4:]
    return cleaned or "cn-hangzhou"


class S3CompatibleBlobStore:
    """Async S3-compatible BlobStore targeting Aliyun OSS (internal + external).

    Server-side operations (``PutObject``, ``GetObject``, ``HeadObject``,
    ``CopyObject``, ``ListObjectsV2``, ``DeleteObject``) target
    ``internal_endpoint`` (ECS VPC endpoint, zero public egress). Short-lived
    browser presigned GET URLs target ``external_endpoint``.
    """

    backend = MediaStorageBackend.ALIYUN_OSS

    def __init__(
        self,
        *,
        bucket: str,
        region: str,
        access_key_id: str,
        access_key_secret: str,
        external_endpoint: str,
        internal_endpoint: str = "",
        private_prefix: str = "private",
        public_prefix: str = "public",
        force_path_style: bool = False,
        http_client: httpx.AsyncClient | None = None,
        local_disk_check_path: Path | None = None,
    ) -> None:
        self._bucket = bucket.strip()
        self._region = _normalize_oss_region(region)
        self._access_key_id = access_key_id.strip()
        self._access_key_secret = access_key_secret.strip()
        self._external_endpoint = (external_endpoint or internal_endpoint).strip()
        self._internal_endpoint = (internal_endpoint or external_endpoint).strip()
        self._private_prefix = private_prefix.strip().strip("/") or "private"
        self._public_prefix = public_prefix.strip().strip("/") or "public"
        self._force_path_style = force_path_style
        self._http_client = http_client
        self._local_disk_check_path = local_disk_check_path
        if not (
            self._bucket
            and self._internal_endpoint
            and self._access_key_id
            and self._access_key_secret
        ):
            raise BlobStoreUnavailableError(
                "Aliyun OSS storage is not completely configured.",
            )

    def private_key_for(self, sha256: str) -> str:
        """Return ``<private_prefix>/blobs/sha256/<ab>/<cd>/<sha256>``."""
        digest = validate_sha256(sha256)
        return (
            f"{self._private_prefix}/blobs/sha256/{digest[:2]}/{digest[2:4]}/{digest}"
        )

    def public_key_for(self, public_token: str, filename: str) -> str:
        """Return ``<public_prefix>/m/<public_token>/<filename>``."""
        token = validate_public_token(public_token)
        safe_name = validate_public_filename(filename)
        return f"{self._public_prefix}/m/{token}/{safe_name}"

    def _build_target(
        self,
        endpoint: str,
        object_key: str,
    ) -> tuple[str, str, str]:
        """Return ``(scheme, host_header, canonical_uri)`` for S3 addressing."""
        raw = endpoint if "://" in endpoint else f"https://{endpoint}"
        parsed = urlsplit(raw)
        scheme = parsed.scheme or "https"
        netloc = parsed.netloc
        if not netloc:
            raise BlobStoreUnavailableError("Invalid OSS endpoint configuration.")
        clean_key = object_key.lstrip("/")
        if self._force_path_style:
            uri = f"/{_s3_uri_encode(self._bucket, safe='')}"
            if clean_key:
                uri = f"{uri}/{_s3_uri_encode(clean_key, safe='/')}"
            return scheme, netloc, uri
        host = f"{self._bucket}.{netloc}"
        uri = f"/{_s3_uri_encode(clean_key, safe='/')}" if clean_key else "/"
        return scheme, host, uri

    def _sign_headers(
        self,
        *,
        method: str,
        endpoint: str,
        object_key: str,
        query_params: dict[str, str] | None = None,
        extra_headers: dict[str, str] | None = None,
        payload_hash: str = "UNSIGNED-PAYLOAD",
        now: datetime | None = None,
    ) -> tuple[str, dict[str, str]]:
        """Build URL and SigV4-signed HTTP headers for one S3 request."""
        timestamp = (now or datetime.now(UTC)).astimezone(UTC)
        amz_date = timestamp.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = timestamp.strftime("%Y%m%d")
        scheme, host, canonical_uri = self._build_target(endpoint, object_key)

        sorted_query = sorted((query_params or {}).items())
        canonical_query = "&".join(
            f"{_s3_uri_encode(k, safe='')}={_s3_uri_encode(v, safe='')}"
            for k, v in sorted_query
        )
        headers_lower: dict[str, str] = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if extra_headers:
            for name, value in extra_headers.items():
                headers_lower[name.lower()] = " ".join(value.strip().split())

        signed_names = sorted(headers_lower.keys())
        canonical_headers = "".join(
            f"{name}:{headers_lower[name]}\n" for name in signed_names
        )
        signed_headers = ";".join(signed_names)
        canonical_request = "\n".join(
            [
                method.upper(),
                canonical_uri,
                canonical_query,
                canonical_headers,
                signed_headers,
                payload_hash,
            ],
        )
        credential_scope = f"{date_stamp}/{self._region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ],
        )
        signing_key = _sigv4_signing_key(
            self._access_key_secret,
            date_stamp,
            self._region,
        )
        signature = hmac.new(
            signing_key,
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        auth_header = (
            f"AWS4-HMAC-SHA256 Credential={self._access_key_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        request_headers = {
            name: value for name, value in headers_lower.items() if name != "host"
        }
        request_headers["Authorization"] = auth_header
        url = f"{scheme}://{host}{canonical_uri}"
        if canonical_query:
            url = f"{url}?{canonical_query}"
        return url, request_headers

    def _make_client(
        self,
        *,
        timeout: float = S3_REQUEST_TIMEOUT_SECONDS,
    ) -> tuple[httpx.AsyncClient, bool]:
        if self._http_client is not None:
            return self._http_client, False
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=10.0,
                read=timeout,
                write=timeout,
                pool=10.0,
            ),
            trust_env=False,
        )
        return client, True

    async def put_private_blob(
        self,
        *,
        sha256: str,
        source_path: Path,
        mime_type: str,
        size_bytes: int,
    ) -> StoredBlobRef:
        """Stream-upload a content-addressed blob to OSS via the internal endpoint."""
        digest = validate_sha256(sha256)
        key = self.private_key_for(digest)
        url, headers = self._sign_headers(
            method="PUT",
            endpoint=self._internal_endpoint,
            object_key=key,
            extra_headers={
                "Content-Type": mime_type,
                "Content-Length": str(size_bytes),
                "Cache-Control": "private, no-store",
            },
            payload_hash=digest,
        )

        client, owns = self._make_client(timeout=S3_UPLOAD_TIMEOUT_SECONDS)
        try:
            response = await client.put(
                url,
                headers=headers,
                content=_iter_file_chunks(source_path),
            )
        except httpx.HTTPError as exc:
            raise BlobStoreUnavailableError(
                "Could not upload media blob to object storage.",
            ) from exc
        finally:
            if owns:
                await client.aclose()
        if response.status_code not in {200, 201, 204}:
            raise BlobStoreUnavailableError(
                f"Object storage rejected blob upload (status {response.status_code}).",
            )
        return StoredBlobRef(
            storage_backend=self.backend,
            storage_key=key,
            size_bytes=size_bytes,
            sha256=digest,
        )

    async def open_private_stream(
        self,
        storage_key: str,
        *,
        start: int = 0,
        end: int | None = None,
    ) -> AsyncIterator[bytes]:
        """Stream private blob bytes from OSS via the internal endpoint."""
        extra: dict[str, str] = {}
        if end is not None:
            extra["Range"] = f"bytes={start}-{end}"
        elif start > 0:
            extra["Range"] = f"bytes={start}-"
        url, headers = self._sign_headers(
            method="GET",
            endpoint=self._internal_endpoint,
            object_key=storage_key,
            extra_headers=extra,
            payload_hash=hashlib.sha256(b"").hexdigest(),
        )
        client, owns = self._make_client(timeout=S3_UPLOAD_TIMEOUT_SECONDS)
        try:
            async with client.stream("GET", url, headers=headers) as response:
                if response.status_code == 404:
                    raise BlobNotFoundError("Media blob not found in object storage.")
                if response.status_code not in {200, 206}:
                    raise BlobStoreUnavailableError(
                        "Object storage could not serve media blob "
                        f"(status {response.status_code}).",
                    )
                async for chunk in response.aiter_bytes(STREAM_CHUNK_SIZE):
                    if chunk:
                        yield chunk
        except BlobStoreError:
            raise
        except httpx.HTTPError as exc:
            raise BlobStoreUnavailableError(
                "Could not read media blob from object storage.",
            ) from exc
        finally:
            if owns:
                await client.aclose()

    async def read_private_bytes(
        self,
        storage_key: str,
        *,
        max_bytes: int,
    ) -> bytes:
        """Read a bounded private object from OSS."""
        chunks: list[bytes] = []
        total = 0
        async for chunk in self.open_private_stream(storage_key):
            total += len(chunk)
            if total > max_bytes:
                raise BlobStoreError("Media blob exceeds read limit.")
            chunks.append(chunk)
        return b"".join(chunks)

    async def blob_exists(self, storage_key: str) -> bool:
        """Check whether an object exists via signed ``HEAD``."""
        url, headers = self._sign_headers(
            method="HEAD",
            endpoint=self._internal_endpoint,
            object_key=storage_key,
            payload_hash=hashlib.sha256(b"").hexdigest(),
        )
        client, owns = self._make_client()
        try:
            response = await client.head(url, headers=headers)
        except httpx.HTTPError as exc:
            raise BlobStoreUnavailableError(
                "Could not check media blob in object storage.",
            ) from exc
        finally:
            if owns:
                await client.aclose()
        if response.status_code == 200:
            return True
        if response.status_code == 404:
            return False
        raise BlobStoreUnavailableError(
            f"Unexpected object storage HEAD status ({response.status_code}).",
        )

    def presign_private_get(
        self,
        storage_key: str,
        *,
        mime_type: str,
        filename: str,
        ttl_seconds: int,
        now: datetime | None = None,
    ) -> str | None:
        """Generate a short-lived (<=300s) SigV4 presigned GET URL on external OSS.

        Aliyun OSS default bucket domains reject ``response-content-type`` (HTTP
        400 InvalidRequest EC 0017-00000902) and ``response-content-disposition``
        query overrides; canonical ``Content-Type`` and ``Cache-Control`` are
        stored natively on object metadata by :meth:`put_private_blob` while
        ``response-cache-control=private, no-store`` is retained in the query.
        """
        del mime_type, filename
        ttl = max(1, min(int(ttl_seconds), MAX_PRESIGN_TTL_SECONDS))
        timestamp = (now or datetime.now(UTC)).astimezone(UTC)
        amz_date = timestamp.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = timestamp.strftime("%Y%m%d")
        scheme, host, canonical_uri = self._build_target(
            self._external_endpoint,
            storage_key,
        )
        credential_scope = f"{date_stamp}/{self._region}/s3/aws4_request"
        query_params = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self._access_key_id}/{credential_scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(ttl),
            "X-Amz-SignedHeaders": "host",
            "response-cache-control": "private, no-store",
        }
        canonical_query = "&".join(
            f"{_s3_uri_encode(k, safe='')}={_s3_uri_encode(v, safe='')}"
            for k, v in sorted(query_params.items())
        )
        canonical_request = "\n".join(
            [
                "GET",
                canonical_uri,
                canonical_query,
                f"host:{host}\n",
                "host",
                "UNSIGNED-PAYLOAD",
            ],
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ],
        )
        signing_key = _sigv4_signing_key(
            self._access_key_secret,
            date_stamp,
            self._region,
        )
        signature = hmac.new(
            signing_key,
            string_to_sign.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return (
            f"{scheme}://{host}{canonical_uri}?{canonical_query}"
            f"&X-Amz-Signature={signature}"
        )

    async def publish_public_object(
        self,
        *,
        private_key: str,
        public_token: str,
        filename: str,
        mime_type: str,
        source_store: BlobStore | None = None,
    ) -> str:
        """Copy private OSS object to ``public/m/<token>/<file>``."""
        dest_key = self.public_key_for(public_token, filename)
        if source_store is None or source_store.backend == self.backend:
            copy_source = f"/{self._bucket}/{_s3_uri_encode(private_key, safe='/')}"
            url, headers = self._sign_headers(
                method="PUT",
                endpoint=self._internal_endpoint,
                object_key=dest_key,
                extra_headers={
                    "x-amz-copy-source": copy_source,
                    "x-amz-metadata-directive": "REPLACE",
                    "Content-Type": mime_type,
                    "Cache-Control": "public, max-age=31536000, immutable",
                },
                payload_hash=hashlib.sha256(b"").hexdigest(),
            )
            client, owns = self._make_client()
            try:
                response = await client.put(url, headers=headers)
            except httpx.HTTPError as exc:
                raise BlobStoreUnavailableError(
                    "Could not copy published media object in object storage.",
                ) from exc
            finally:
                if owns:
                    await client.aclose()
            if response.status_code not in {200, 201, 204}:
                raise BlobStoreUnavailableError(
                    "Object storage CopyObject failed "
                    f"(status {response.status_code}).",
                )
            return dest_key

        # Dual-read publish: stream from another backend via temp file into OSS.
        tmp_fd, tmp_name = await asyncio.to_thread(
            tempfile.mkstemp,
            prefix="atoms-s3-pub-",
        )
        tmp_path = Path(tmp_name)
        hasher = hashlib.sha256()
        total_bytes = 0
        try:
            try:
                async for chunk in source_store.open_private_stream(private_key):
                    hasher.update(chunk)
                    total_bytes += len(chunk)
                    await asyncio.to_thread(_write_all_fd, tmp_fd, chunk)
            finally:
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(os.close, tmp_fd)
            url, headers = self._sign_headers(
                method="PUT",
                endpoint=self._internal_endpoint,
                object_key=dest_key,
                extra_headers={
                    "Content-Type": mime_type,
                    "Content-Length": str(total_bytes),
                    "Cache-Control": "public, max-age=31536000, immutable",
                },
                payload_hash=hasher.hexdigest(),
            )
            client, owns = self._make_client(timeout=S3_UPLOAD_TIMEOUT_SECONDS)
            try:
                response = await client.put(
                    url,
                    headers=headers,
                    content=_iter_file_chunks(tmp_path),
                )
            except httpx.HTTPError as exc:
                raise BlobStoreUnavailableError(
                    "Could not upload published media object to object storage.",
                ) from exc
            finally:
                if owns:
                    await client.aclose()
        finally:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        if response.status_code not in {200, 201, 204}:
            raise BlobStoreUnavailableError(
                "Object storage rejected public media upload "
                f"(status {response.status_code}).",
            )
        return dest_key

    async def list_prefix_keys(self, prefix: str) -> list[str]:
        """List all object keys matching ``prefix`` using ``ListObjectsV2``."""
        keys: list[str] = []
        continuation: str | None = None
        client, owns = self._make_client()
        try:
            while True:
                params: dict[str, str] = {"list-type": "2", "prefix": prefix}
                if continuation:
                    params["continuation-token"] = continuation
                url, headers = self._sign_headers(
                    method="GET",
                    endpoint=self._internal_endpoint,
                    object_key="",
                    query_params=params,
                    payload_hash=hashlib.sha256(b"").hexdigest(),
                )
                response = await client.get(url, headers=headers)
                if response.status_code != 200:
                    raise BlobStoreUnavailableError(
                        "Object storage ListObjectsV2 failed "
                        f"(status {response.status_code}).",
                    )
                page_keys, next_token = _parse_list_objects_v2(response.content)
                keys.extend(page_keys)
                if not next_token:
                    break
                continuation = next_token
        except BlobStoreError:
            raise
        except httpx.HTTPError as exc:
            raise BlobStoreUnavailableError(
                "Could not list objects in object storage.",
            ) from exc
        finally:
            if owns:
                await client.aclose()
        return keys

    async def revoke_public_prefix(self, public_token: str) -> None:
        """Delete all published objects under ``<public_prefix>/m/<public_token>/``."""
        token = validate_public_token(public_token)
        prefix = f"{self._public_prefix}/m/{token}/"
        keys = await self.list_prefix_keys(prefix)
        for key in keys:
            await self.delete_private_blob(key)

    async def delete_private_blob(self, storage_key: str) -> None:
        """Delete one object key idempotently (404 counts as success)."""
        url, headers = self._sign_headers(
            method="DELETE",
            endpoint=self._internal_endpoint,
            object_key=storage_key,
            payload_hash=hashlib.sha256(b"").hexdigest(),
        )
        client, owns = self._make_client()
        try:
            response = await client.delete(url, headers=headers)
        except httpx.HTTPError as exc:
            raise BlobStoreUnavailableError(
                "Could not delete object from object storage.",
            ) from exc
        finally:
            if owns:
                await client.aclose()
        if response.status_code not in {200, 204, 404}:
            raise BlobStoreUnavailableError(
                f"Object storage rejected DELETE (status {response.status_code}).",
            )

    async def check_free_space(
        self,
        *,
        min_free_pct: float | None = None,
    ) -> FreeSpaceStatus:
        """Check local disk free space used for upload temp files and processing."""
        probe = (
            self._local_disk_check_path
            if self._local_disk_check_path is not None
            else settings.media_uploads_path
        )
        return await asyncio.to_thread(
            check_filesystem_free_space,
            probe,
            min_free_pct=min_free_pct,
        )


def _parse_list_objects_v2(xml_bytes: bytes) -> tuple[list[str], str | None]:
    """Extract ``<Key>`` elements and optional ``<NextContinuationToken>``."""
    try:
        root = ET.fromstring(xml_bytes)  # noqa: S314
    except ET.ParseError as exc:
        raise BlobStoreUnavailableError(
            "Object storage returned invalid XML listing.",
        ) from exc
    keys: list[str] = []
    next_token: str | None = None
    is_truncated = False
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag == "Key" and elem.text:
            keys.append(elem.text)
        elif tag == "IsTruncated" and elem.text:
            is_truncated = elem.text.strip().lower() == "true"
        elif tag == "NextContinuationToken" and elem.text:
            next_token = elem.text.strip()
    return keys, (next_token if is_truncated else None)


class BlobStoreRouter:
    """Route reads per-blob ``storage_backend`` and writes to the active backend."""

    def __init__(
        self,
        *,
        local_store: LocalFSBlobStore | None = None,
        oss_store: S3CompatibleBlobStore | None = None,
    ) -> None:
        self._local_store = local_store
        self._oss_store = oss_store

    @property
    def local_store(self) -> LocalFSBlobStore:
        """Return the LocalFSBlobStore (always available)."""
        if self._local_store is None:
            return LocalFSBlobStore()
        return self._local_store

    @property
    def oss_store(self) -> S3CompatibleBlobStore | None:
        """Return the configured S3CompatibleBlobStore, or None if unset."""
        if self._oss_store is not None:
            return self._oss_store
        if not settings.is_oss_configured:
            return None
        return S3CompatibleBlobStore(
            bucket=settings.oss_bucket,
            region=settings.oss_region,
            access_key_id=settings.oss_access_key_id,
            access_key_secret=settings.oss_access_key_secret,
            external_endpoint=settings.oss_endpoint,
            internal_endpoint=settings.oss_internal_endpoint,
            private_prefix=settings.oss_private_prefix,
            public_prefix=settings.oss_public_prefix,
        )

    @property
    def primary_backend(self) -> MediaStorageBackend:
        """Return the configured active backend for new writes and publishes."""
        if settings.media_storage_backend == MediaStorageBackend.ALIYUN_OSS.value:
            return MediaStorageBackend.ALIYUN_OSS
        return MediaStorageBackend.LOCAL_FS

    def primary_store(self) -> BlobStore:
        """Return the active writer BlobStore."""
        return self.store_for(self.primary_backend)

    def store_for(self, backend: MediaStorageBackend | str) -> BlobStore:
        """Return the BlobStore for a specific ``media_blobs.storage_backend``."""
        resolved = (
            backend
            if isinstance(backend, MediaStorageBackend)
            else MediaStorageBackend(backend)
        )
        if resolved == MediaStorageBackend.LOCAL_FS:
            return self.local_store
        oss = self.oss_store
        if oss is None:
            raise BlobStoreUnavailableError(
                "Aliyun OSS backend is requested but not configured.",
            )
        return oss

    def all_configured_stores(self) -> list[BlobStore]:
        """Return all configured stores (local plus OSS when configured)."""
        stores: list[BlobStore] = [self.local_store]
        oss = self.oss_store
        if oss is not None:
            stores.append(oss)
        return stores

    def public_url_for(self, public_token: str, filename: str) -> str:
        """Build the contract public URL ``<base>/m/<public_token>/<filename>``."""
        token = validate_public_token(public_token)
        safe_name = validate_public_filename(filename)
        base = settings.media_public_base_url_normalized
        if base:
            return f"{base}/m/{token}/{safe_name}"
        return f"/m/{token}/{safe_name}"


def build_presign_query_preview(params: dict[str, str]) -> str:
    """Encode query parameters cleanly (test/debug helper)."""
    return urlencode(sorted(params.items()))
