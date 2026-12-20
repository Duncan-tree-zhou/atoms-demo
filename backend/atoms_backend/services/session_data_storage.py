"""Path-safe platform storage for website data (JSONL session storage).

Layout: ``<data>/session-storage/<session-id>/<collection>.jsonl``. All
directory/file access is performed through directory file descriptors with
``O_NOFOLLOW``, real-directory/regular-file checks, hard-link rejection, and
strict owner/mode verification (``0700`` directories, ``0600`` files owned by
the backend process/root uid:gid). Storage operations never log data values or
filesystem paths.
"""

import asyncio
import contextlib
import os
import stat
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from atoms_backend.services.data_validation import (
    COLLECTION_SLUG_PATTERN,
    StoredRecord,
    compact_json,
    parse_stored_record_line,
    serialize_stored_line,
    validate_collection_slug,
)
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceService,
    parse_session_id,
)
from atoms_backend.settings import settings
from atoms_backend.time_utils import format_iso_utc, utc_now

SESSION_STORAGE_DIRNAME = "session-storage"
COLLECTION_SUFFIX = ".jsonl"
STORAGE_DIR_MODE = 0o700
STORAGE_FILE_MODE = 0o600
COLLECTION_MAX_RECORDS = 1000
SESSION_STORAGE_MAX_BYTES = 5 * 1024 * 1024
READ_BUDGET_BYTES = SESSION_STORAGE_MAX_BYTES

_OPEN_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_OPEN_FILE_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
_OPEN_FILE_APPEND_FLAGS = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC
CSV_BASE_COLUMNS = ("collection", "id", "submitted_at")
CSV_RESERVED_COLUMNS = frozenset(CSV_BASE_COLUMNS)
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
CSV_BOM = b"\xef\xbb\xbf"


class SessionStorageError(RuntimeError):
    """A safe path-safety/storage failure (never includes paths or data)."""

    def __init__(self, code: str) -> None:
        super().__init__("Session storage operation failed.")
        self.code = code


class StorageQuotaExceededError(RuntimeError):
    """Raised when the collection record or session byte quota would exceed."""


@dataclass(frozen=True, slots=True)
class StoredEnvelope:
    """Metadata of one successfully appended stored record."""

    id: str
    collection: str
    submitted_at: str


@dataclass(slots=True)
class _LockEntry:
    """Reference-counted per-session asyncio lock."""

    lock: asyncio.Lock
    users: int = 0


def _expected_uid() -> int:
    """Return the backend process effective uid allowed to own storage."""
    return os.geteuid()


def _expected_gid() -> int:
    """Return the backend process effective gid allowed to own storage."""
    return os.getegid()


def _identity_matches(info: os.stat_result) -> bool:
    """Return whether a stats result matches the backend owner/modes."""
    return info.st_uid == _expected_uid() and info.st_gid == _expected_gid()


def _verify_directory_identity(fd: int, *, code: str) -> os.stat_result:
    """Require a real directory owned by the backend uid/gid."""
    try:
        info = os.fstat(fd)
    except OSError as exc:
        raise SessionStorageError(code) from exc
    if not stat.S_ISDIR(info.st_mode) or not _identity_matches(info):
        raise SessionStorageError(code)
    return info


def _verify_directory(fd: int, *, code: str) -> os.stat_result:
    """Require a real 0700 directory owned by the backend uid/gid."""
    info = _verify_directory_identity(fd, code=code)
    if stat.S_IMODE(info.st_mode) != STORAGE_DIR_MODE:
        raise SessionStorageError(code)
    return info


def _verify_regular_file(fd: int) -> os.stat_result:
    """Require a real single-link 0600 regular file owned by the backend."""
    try:
        info = os.fstat(fd)
    except OSError as exc:
        raise SessionStorageError("unsafe_storage_file") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise SessionStorageError("unsafe_storage_file")
    if not _identity_matches(info):
        raise SessionStorageError("unsafe_storage_file")
    if stat.S_IMODE(info.st_mode) != STORAGE_FILE_MODE:
        raise SessionStorageError("unsafe_storage_file")
    return info


def _read_all_fd(fd: int, max_bytes: int) -> bytes:
    """Read up to ``max_bytes`` from an open file descriptor."""
    if max_bytes <= 0:
        return b""
    chunks = bytearray()
    remaining = max_bytes
    while remaining > 0:
        chunk = os.read(fd, min(65536, remaining))
        if not chunk:
            break
        chunks.extend(chunk)
        remaining -= len(chunk)
    return bytes(chunks)


def _write_all_fd(fd: int, payload: bytes) -> None:
    """Write all bytes to an O_APPEND file descriptor (single write usually)."""
    view = memoryview(payload)
    offset = 0
    while offset < len(view):
        written = os.write(fd, view[offset:])
        if written <= 0:
            raise OSError("short write")
        offset += written


def _complete_lines(data: bytes) -> list[bytes]:
    """Return newline-terminated physical lines, dropping a torn trailing one."""
    if not data:
        return []
    return data.split(b"\n")[:-1]


class SessionDataStore:
    """Platform-owned path-safe JSONL session storage with atomic quotas."""

    def __init__(
        self,
        *,
        workspace_service: WorkspaceService | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self._workspace_service = workspace_service
        self._data_dir = data_dir
        self._locks_guard = asyncio.Lock()
        self._locks: dict[str, _LockEntry] = {}

    @property
    def data_dir(self) -> Path:
        """Return the configured platform data directory."""
        if self._data_dir is not None:
            return self._data_dir
        if self._workspace_service is not None:
            return self._workspace_service.data_dir
        return settings.data_dir

    def storage_root(self) -> Path:
        """Return the platform session-storage root path."""
        return self.data_dir / SESSION_STORAGE_DIRNAME

    @contextlib.asynccontextmanager
    async def session_lock(self, session_id: str) -> AsyncIterator[None]:
        """Serialize storage mutations for one session in this process."""
        try:
            key = str(parse_session_id(session_id))
        except InvalidSessionIdError as exc:
            raise SessionStorageError("invalid_session") from exc
        async with self._locks_guard:
            entry = self._locks.get(key)
            if entry is None:
                entry = _LockEntry(lock=asyncio.Lock())
                self._locks[key] = entry
            entry.users += 1
        try:
            async with entry.lock:
                yield
        finally:
            async with self._locks_guard:
                entry.users -= 1
                if entry.users <= 0 and self._locks.get(key) is entry:
                    del self._locks[key]

    async def append_record(
        self,
        *,
        session_id: str,
        collection: str,
        data: dict[str, Any],
        before_write: Callable[[], Awaitable[None]] | None = None,
    ) -> StoredEnvelope:
        """Atomically check quota and append one JSONL envelope line."""
        try:
            parsed_session = parse_session_id(session_id)
        except InvalidSessionIdError as exc:
            raise SessionStorageError("invalid_session") from exc
        validate_collection_slug(collection)
        canonical_session = str(parsed_session)
        async with self.session_lock(canonical_session):
            if before_write is not None:
                await before_write()
            return await asyncio.to_thread(
                self._append_sync,
                parsed_session,
                collection,
                data,
            )

    async def read_session_data(
        self,
        *,
        session_id: str,
        collection: str | None,
        limit: int,
    ) -> dict[str, Any]:
        """Return collections summary and newest-first records within budget."""
        try:
            parsed_session = parse_session_id(session_id)
        except InvalidSessionIdError as exc:
            raise SessionStorageError("invalid_session") from exc
        if collection is not None:
            validate_collection_slug(collection)
        return await asyncio.to_thread(
            self._read_sync,
            str(parsed_session),
            collection,
            limit,
        )

    def _open_data_dir(self, *, create: bool) -> int | None:
        """Open the configured data directory without following symlinks."""
        flags = _OPEN_DIR_FLAGS
        try:
            return os.open(self.data_dir, flags)
        except FileNotFoundError:
            if not create:
                return None
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise SessionStorageError("storage_unavailable") from exc
            try:
                return os.open(self.data_dir, flags)
            except OSError as exc:
                raise SessionStorageError("unsafe_storage_root") from exc
        except OSError as exc:
            raise SessionStorageError("unsafe_storage_root") from exc

    def _open_storage_root(
        self,
        data_fd: int,
        *,
        create: bool,
    ) -> int | None:
        """Open/create the 0700 ``session-storage`` root safely."""
        return self._open_child_dir(
            data_fd,
            SESSION_STORAGE_DIRNAME,
            create=create,
            code="unsafe_storage_root",
            repair_mode=True,
        )

    def _open_session_dir(
        self,
        storage_fd: int,
        session_name: str,
        *,
        create: bool,
    ) -> int | None:
        """Open/create a session's 0700 storage directory safely."""
        return self._open_child_dir(
            storage_fd,
            session_name,
            create=create,
            code="unsafe_session_dir",
        )

    def _open_child_dir(  # noqa: C901
        self,
        parent_fd: int,
        name: str,
        *,
        create: bool,
        code: str,
        repair_mode: bool = False,
    ) -> int | None:
        """Open one direct child directory with strict ownership checks.

        Only the top-level ``session-storage`` root opts into ``repair_mode``:
        a fresh Docker named volume can mount as backend-owned ``0755``, so a
        real backend-owned root is safely tightened to ``0700``. Session
        directories and collection files never repair modes; wrong owner,
        symlink, non-directory, and malformed entries are always rejected.
        """
        try:
            fd = os.open(name, _OPEN_DIR_FLAGS, dir_fd=parent_fd)
        except FileNotFoundError:
            if not create:
                return None
            created = False
            try:
                os.mkdir(name, STORAGE_DIR_MODE, dir_fd=parent_fd)
                created = True
            except FileExistsError:
                created = False
            except OSError as exc:
                raise SessionStorageError(code) from exc
            try:
                fd = os.open(name, _OPEN_DIR_FLAGS, dir_fd=parent_fd)
            except OSError as exc:
                raise SessionStorageError(code) from exc
            if created:
                try:
                    os.fchmod(fd, STORAGE_DIR_MODE)
                except OSError as exc:
                    os.close(fd)
                    raise SessionStorageError(code) from exc
        except OSError as exc:
            raise SessionStorageError(code) from exc
        try:
            info = _verify_directory_identity(fd, code=code)
            if repair_mode and stat.S_IMODE(info.st_mode) != STORAGE_DIR_MODE:
                try:
                    os.fchmod(fd, STORAGE_DIR_MODE)
                except OSError as exc:
                    raise SessionStorageError(code) from exc
            _verify_directory(fd, code=code)
        except SessionStorageError:
            os.close(fd)
            raise
        return fd

    def _list_safe_jsonl_entries(
        self, session_fd: int
    ) -> list[tuple[str, os.stat_result]]:
        """List safe ``.jsonl`` entries (regular, 0600, single-link)."""
        try:
            names = os.listdir(session_fd)
        except OSError as exc:
            raise SessionStorageError("storage_unavailable") from exc
        entries: list[tuple[str, os.stat_result]] = []
        for name in sorted(names):
            if not name.endswith(COLLECTION_SUFFIX):
                continue
            try:
                info = os.stat(name, dir_fd=session_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise SessionStorageError("unsafe_storage_file") from exc
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SessionStorageError("unsafe_storage_file")
            if not _identity_matches(info):
                raise SessionStorageError("unsafe_storage_file")
            if stat.S_IMODE(info.st_mode) != STORAGE_FILE_MODE:
                raise SessionStorageError("unsafe_storage_file")
            entries.append((name, info))
        return entries

    def _open_collection_read(self, session_fd: int, filename: str) -> int:
        """Open a collection file read-only via dirfd and verify safety."""
        try:
            fd = os.open(
                filename,
                _OPEN_FILE_READ_FLAGS,
                dir_fd=session_fd,
            )
        except OSError as exc:
            raise SessionStorageError("unsafe_storage_file") from exc
        try:
            _verify_regular_file(fd)
        except SessionStorageError:
            os.close(fd)
            raise
        return fd

    def _open_collection_append(self, session_fd: int, filename: str) -> int:
        """Open/create a collection file for O_APPEND writes safely."""
        created = False
        try:
            fd = os.open(
                filename,
                _OPEN_FILE_APPEND_FLAGS | os.O_CREAT | os.O_EXCL,
                STORAGE_FILE_MODE,
                dir_fd=session_fd,
            )
            created = True
        except FileExistsError:
            try:
                fd = os.open(
                    filename,
                    _OPEN_FILE_APPEND_FLAGS,
                    dir_fd=session_fd,
                )
            except OSError as exc:
                raise SessionStorageError("unsafe_storage_file") from exc
        except OSError as exc:
            raise SessionStorageError("unsafe_storage_file") from exc
        if created:
            try:
                os.fchmod(fd, STORAGE_FILE_MODE)
            except OSError as exc:
                os.close(fd)
                raise SessionStorageError("unsafe_storage_file") from exc
        try:
            _verify_regular_file(fd)
        except SessionStorageError:
            os.close(fd)
            raise
        return fd

    def _count_valid_records(self, session_fd: int, collection: str) -> int:
        """Count valid stored records in one collection file safely."""
        filename = f"{collection}{COLLECTION_SUFFIX}"
        try:
            fd = self._open_collection_read(session_fd, filename)
        except SessionStorageError:
            # A missing target file is normal for a new collection; an unsafe
            # existing entry must still be rejected below.
            try:
                os.stat(filename, dir_fd=session_fd, follow_symlinks=False)
            except FileNotFoundError:
                return 0
            raise
        try:
            info = os.fstat(fd)
            if info.st_size > SESSION_STORAGE_MAX_BYTES:
                raise StorageQuotaExceededError
            content = _read_all_fd(fd, SESSION_STORAGE_MAX_BYTES + 1)
        finally:
            os.close(fd)
        count = 0
        for raw_line in _complete_lines(content):
            if parse_stored_record_line(raw_line, collection) is not None:
                count += 1
        return count

    def _needs_leading_newline(self, session_fd: int, filename: str) -> bool:
        """Return whether an existing file has a torn unterminated trailing line."""
        try:
            fd = self._open_collection_read(session_fd, filename)
        except SessionStorageError:
            try:
                os.stat(filename, dir_fd=session_fd, follow_symlinks=False)
            except FileNotFoundError:
                return False
            raise
        try:
            info = os.fstat(fd)
            if info.st_size <= 0:
                return False
            last = os.pread(fd, 1, info.st_size - 1)
            return last != b"\n"
        except OSError as exc:
            raise SessionStorageError("unsafe_storage_file") from exc
        finally:
            os.close(fd)

    def _enforce_quota(
        self,
        session_fd: int,
        collection: str,
        new_line_bytes: int,
    ) -> None:
        """Atomically check record and byte quotas for an append."""
        entries = self._list_safe_jsonl_entries(session_fd)
        total_bytes = sum(int(info.st_size) for _, info in entries)
        if total_bytes + new_line_bytes > SESSION_STORAGE_MAX_BYTES:
            raise StorageQuotaExceededError
        existing = self._count_valid_records(session_fd, collection)
        if existing >= COLLECTION_MAX_RECORDS:
            raise StorageQuotaExceededError

    def _append_sync(
        self,
        session_id: uuid.UUID,
        collection: str,
        data: dict[str, Any],
    ) -> StoredEnvelope:
        """Append one envelope line under the caller's per-session lock."""
        record_id = str(uuid.uuid4())
        submitted_at = format_iso_utc(utc_now())
        line = serialize_stored_line(
            record_id=record_id,
            collection=collection,
            submitted_at=submitted_at,
            data=data,
        )
        session_name = str(session_id)
        filename = f"{collection}{COLLECTION_SUFFIX}"
        data_fd = self._open_data_dir(create=True)
        if data_fd is None:
            raise SessionStorageError("storage_unavailable")
        try:
            storage_fd = self._open_storage_root(data_fd, create=True)
            if storage_fd is None:
                raise SessionStorageError("storage_unavailable")
        finally:
            os.close(data_fd)
        try:
            session_fd = self._open_session_dir(
                storage_fd,
                session_name,
                create=True,
            )
            if session_fd is None:
                raise SessionStorageError("storage_unavailable")
        finally:
            os.close(storage_fd)
        try:
            if self._needs_leading_newline(session_fd, filename):
                line = b"\n" + line
            self._enforce_quota(session_fd, collection, len(line))
            fd = self._open_collection_append(session_fd, filename)
            try:
                _verify_regular_file(fd)
                _write_all_fd(fd, line)
            finally:
                os.close(fd)
        finally:
            os.close(session_fd)
        return StoredEnvelope(
            id=record_id,
            collection=collection,
            submitted_at=submitted_at,
        )

    def _empty_response(self) -> dict[str, Any]:
        """Return the contract empty read response."""
        return {
            "collections": [],
            "records": [],
            "total_records": 0,
            "truncated": False,
        }

    def _scan_collections(  # noqa: C901
        self,
        session_fd: int,
        filter_collection: str | None,
        limit: int,
    ) -> dict[str, Any]:
        """Scan files within the read budget and build the response payload."""
        entries = self._list_safe_jsonl_entries(session_fd)
        consumed = 0
        budget_unread = False
        collections: list[dict[str, Any]] = []
        matching: list[tuple[StoredRecord, int, str]] = []
        for filename, info in entries:
            collection_name = filename[: -len(COLLECTION_SUFFIX)]
            if not COLLECTION_SLUG_PATTERN.fullmatch(collection_name):
                continue
            size_bytes = int(info.st_size)
            remaining_budget = max(0, READ_BUDGET_BYTES - consumed)
            to_read = min(size_bytes, remaining_budget)
            if to_read < size_bytes:
                budget_unread = True
            read_bytes = b""
            if to_read > 0:
                try:
                    fd = self._open_collection_read(session_fd, filename)
                except SessionStorageError:
                    try:
                        os.stat(
                            filename,
                            dir_fd=session_fd,
                            follow_symlinks=False,
                        )
                    except FileNotFoundError:
                        continue
                    raise
                try:
                    read_bytes = _read_all_fd(fd, to_read)
                finally:
                    os.close(fd)
                consumed += len(read_bytes)
            record_count = 0
            for line_number, raw_line in enumerate(
                _complete_lines(read_bytes),
                start=1,
            ):
                record = parse_stored_record_line(raw_line, collection_name)
                if record is None:
                    continue
                record_count += 1
                if filter_collection is None or filter_collection == collection_name:
                    matching.append((record, line_number, filename))
            updated_at: str | None
            try:
                updated_at = format_iso_utc(
                    datetime.fromtimestamp(info.st_mtime, tz=UTC),
                )
            except (OSError, OverflowError, ValueError):
                updated_at = None
            collections.append(
                {
                    "name": collection_name,
                    "file": filename,
                    "record_count": record_count,
                    "size_bytes": size_bytes,
                    "updated_at": updated_at,
                },
            )
        matching.sort(
            key=lambda item: (
                item[0].submitted_at_dt,
                item[0].collection,
                item[1],
            ),
            reverse=True,
        )
        total_records = len(matching)
        records = [
            {
                "collection": record.collection,
                "file": filename,
                "line": line_number,
                "id": record.id,
                "submitted_at": record.submitted_at,
                "data": record.data,
            }
            for record, line_number, filename in matching[:limit]
        ]
        return {
            "collections": collections,
            "records": records,
            "total_records": total_records,
            "truncated": budget_unread or total_records > limit,
        }

    def _read_sync(
        self,
        session_name: str,
        filter_collection: str | None,
        limit: int,
    ) -> dict[str, Any]:
        """Read storage safely, returning empty when missing/deleted."""
        data_fd = self._open_data_dir(create=False)
        if data_fd is None:
            return self._empty_response()
        try:
            storage_fd = self._open_storage_root(data_fd, create=False)
            if storage_fd is None:
                return self._empty_response()
        finally:
            os.close(data_fd)
        try:
            session_fd = self._open_session_dir(
                storage_fd,
                session_name,
                create=False,
            )
            if session_fd is None:
                return self._empty_response()
        finally:
            os.close(storage_fd)
        try:
            try:
                return self._scan_collections(session_fd, filter_collection, limit)
            except FileNotFoundError:
                return self._empty_response()
        finally:
            os.close(session_fd)

    def _open_session_dir_for_read(self, session_name: str) -> int | None:
        """Open a session's storage directory read-only, or None if missing."""
        data_fd = self._open_data_dir(create=False)
        if data_fd is None:
            return None
        try:
            storage_fd = self._open_storage_root(data_fd, create=False)
        finally:
            os.close(data_fd)
        if storage_fd is None:
            return None
        try:
            return self._open_session_dir(storage_fd, session_name, create=False)
        finally:
            os.close(storage_fd)

    def _scan_records(
        self,
        session_fd: int,
        filter_collection: str | None,
    ) -> tuple[list[dict[str, Any]], list[tuple[StoredRecord, int]]]:
        """Scan collections within the read budget for stats/CSV views."""
        entries = self._list_safe_jsonl_entries(session_fd)
        consumed = 0
        collections: list[dict[str, Any]] = []
        records: list[tuple[StoredRecord, int]] = []
        for filename, info in entries:
            collection_name = filename[: -len(COLLECTION_SUFFIX)]
            if not COLLECTION_SLUG_PATTERN.fullmatch(collection_name):
                continue
            size_bytes = int(info.st_size)
            remaining_budget = max(0, READ_BUDGET_BYTES - consumed)
            to_read = min(size_bytes, remaining_budget)
            read_bytes = b""
            if to_read > 0:
                try:
                    fd = self._open_collection_read(session_fd, filename)
                except SessionStorageError:
                    try:
                        os.stat(
                            filename,
                            dir_fd=session_fd,
                            follow_symlinks=False,
                        )
                    except FileNotFoundError:
                        continue
                    raise
                try:
                    read_bytes = _read_all_fd(fd, to_read)
                finally:
                    os.close(fd)
                consumed += len(read_bytes)
            collection_records: list[tuple[StoredRecord, int]] = []
            for line_number, raw_line in enumerate(
                _complete_lines(read_bytes),
                start=1,
            ):
                record = parse_stored_record_line(raw_line, collection_name)
                if record is None:
                    continue
                collection_records.append((record, line_number))
                if filter_collection is None or filter_collection == collection_name:
                    records.append((record, line_number))
            collections.append(
                {
                    "name": collection_name,
                    "size_bytes": size_bytes,
                    "records": collection_records,
                },
            )
        collections.sort(key=lambda item: item["name"])
        return collections, records

    async def read_session_stats(
        self,
        *,
        session_id: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Return compact submission statistics within the read budget."""
        try:
            parsed_session = parse_session_id(session_id)
        except InvalidSessionIdError as exc:
            raise SessionStorageError("invalid_session") from exc
        return await asyncio.to_thread(
            self._stats_sync,
            str(parsed_session),
            now,
        )

    def _stats_sync(
        self,
        session_name: str,
        now: datetime | None,
    ) -> dict[str, Any]:
        """Compute stats from valid parsed records using server UTC windows."""
        reference = now if now is not None else utc_now()
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)
        reference = reference.astimezone(UTC)
        cutoff_24h = reference - timedelta(hours=24)
        cutoff_7d = reference - timedelta(days=7)
        scanned: list[dict[str, Any]] = []
        session_fd = self._open_session_dir_for_read(session_name)
        if session_fd is not None:
            try:
                scanned, _records = self._scan_records(session_fd, None)
            except FileNotFoundError:
                scanned = []
            finally:
                os.close(session_fd)
        collections_out: list[dict[str, Any]] = []
        total_records = 0
        total_last_24h = 0
        total_last_7d = 0
        newest_dt: datetime | None = None
        newest_value: str | None = None
        for entry in scanned:
            records: list[tuple[StoredRecord, int]] = entry["records"]
            count = len(records)
            last_24h = sum(
                1 for record, _line in records if record.submitted_at_dt >= cutoff_24h
            )
            last_7d = sum(
                1 for record, _line in records if record.submitted_at_dt >= cutoff_7d
            )
            collection_newest_dt: datetime | None = None
            collection_newest_value: str | None = None
            for record, _line in records:
                if collection_newest_dt is None or (
                    record.submitted_at_dt > collection_newest_dt
                ):
                    collection_newest_dt = record.submitted_at_dt
                    collection_newest_value = record.submitted_at
                if newest_dt is None or record.submitted_at_dt > newest_dt:
                    newest_dt = record.submitted_at_dt
                    newest_value = record.submitted_at
            collections_out.append(
                {
                    "name": entry["name"],
                    "record_count": count,
                    "size_bytes": entry["size_bytes"],
                    "last_submitted_at": collection_newest_value,
                    "last_24h": last_24h,
                    "last_7d": last_7d,
                },
            )
            total_records += count
            total_last_24h += last_24h
            total_last_7d += last_7d
        collections_out.sort(key=lambda item: item["name"])
        return {
            "session_id": session_name,
            "total_records": total_records,
            "total_last_24h": total_last_24h,
            "total_last_7d": total_last_7d,
            "last_submitted_at": newest_value,
            "collections": collections_out,
        }

    async def export_session_csv(
        self,
        *,
        session_id: str,
        collection: str | None,
    ) -> bytes:
        """Return a UTF-8 BOM/RFC 4180 CSV export for valid stored records."""
        try:
            parsed_session = parse_session_id(session_id)
        except InvalidSessionIdError as exc:
            raise SessionStorageError("invalid_session") from exc
        if collection is not None:
            validate_collection_slug(collection)
        return await asyncio.to_thread(
            self._export_csv_sync,
            str(parsed_session),
            collection,
        )

    def _collect_export_records(
        self,
        session_name: str,
        filter_collection: str | None,
    ) -> list[tuple[StoredRecord, int]]:
        """Return export-scanned records (unsorted) within the read budget."""
        records: list[tuple[StoredRecord, int]] = []
        session_fd = self._open_session_dir_for_read(session_name)
        if session_fd is not None:
            try:
                _collections, records = self._scan_records(
                    session_fd,
                    filter_collection,
                )
            except FileNotFoundError:
                records = []
            finally:
                os.close(session_fd)
        return records

    def _build_csv_columns(
        self,
        ordered: list[tuple[StoredRecord, int]],
    ) -> tuple[list[str], dict[str, str]]:
        """Build base + first-seen union data columns with deterministic dedupe."""
        columns = list(CSV_BASE_COLUMNS)
        used = set(columns)
        key_to_column: dict[str, str] = {}
        for record, _line in ordered:
            for key in record.data:
                if key in key_to_column:
                    continue
                base = f"data_{key}" if key in CSV_RESERVED_COLUMNS else key
                candidate = base
                if candidate in used:
                    suffix = 2
                    while f"{base}_{suffix}" in used:
                        suffix += 1
                    candidate = f"{base}_{suffix}"
                used.add(candidate)
                key_to_column[key] = candidate
        columns.extend(key_to_column.values())
        return columns, key_to_column

    def _export_csv_sync(
        self,
        session_name: str,
        filter_collection: str | None,
    ) -> bytes:
        """Build the complete CSV export bytes from currently stored records."""
        ordered = sorted(
            self._collect_export_records(session_name, filter_collection),
            key=lambda item: (
                item[0].submitted_at_dt,
                item[0].collection,
                item[1],
            ),
        )
        columns, key_to_column = self._build_csv_columns(ordered)
        lines = [_serialize_csv_row(columns)]
        for record, _line in ordered:
            cells = [record.collection, record.id, record.submitted_at]
            for key in key_to_column:
                value = record.data.get(key)
                if value is None:
                    cells.append("")
                elif isinstance(value, str):
                    cells.append(value)
                else:
                    cells.append(compact_json(value))
            lines.append(_serialize_csv_row(cells))
        return CSV_BOM + "".join(lines).encode("utf-8")


def _format_csv_cell(value: str) -> str:
    """Neutralize spreadsheet formulas, then apply RFC 4180 quoting."""
    if value[:1] in CSV_FORMULA_PREFIXES:
        value = "'" + value
    if any(char in value for char in (",", '"', "\r", "\n")):
        return '"' + value.replace('"', '""') + '"'
    return value


def _serialize_csv_row(cells: list[str]) -> str:
    """Serialize one CSV logical row with CRLF line ending."""
    return ",".join(_format_csv_cell(cell) for cell in cells) + "\r\n"
