"""Path-safe platform session storage, quota, and read-budget tests."""

import asyncio
import json
import os
import stat
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch

from atoms_backend.services import (
    deletion_storage,
    publish_storage,
    session_data_storage,
)
from atoms_backend.services.data_validation import (
    DataValidationError,
    serialize_stored_line,
)
from atoms_backend.services.session_data_storage import (
    COLLECTION_MAX_RECORDS,
    READ_BUDGET_BYTES,
    SESSION_STORAGE_MAX_BYTES,
    SessionDataStore,
    SessionStorageError,
    StorageQuotaExceededError,
)
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.time_utils import format_iso_utc


def _store(tmp_path: Path) -> tuple[SessionDataStore, Path]:
    """Create a store rooted at a fresh temp data directory."""
    data_dir = tmp_path / "data"
    return SessionDataStore(data_dir=data_dir), data_dir


def _record_line(
    collection: str,
    data: dict[str, Any],
    *,
    submitted_at: datetime | None = None,
    record_id: str | None = None,
) -> bytes:
    """Serialize one valid stored record line for test seeding."""
    timestamp = format_iso_utc(submitted_at or datetime(2026, 12, 19, 8, 0, tzinfo=UTC))
    return serialize_stored_line(
        record_id=record_id or str(uuid.uuid4()),
        collection=collection,
        submitted_at=timestamp,
        data=data,
    )


def _seed_file(
    data_dir: Path,
    session_id: str,
    collection: str,
    content: bytes,
) -> Path:
    """Seed one safe 0600 collection file under 0700 storage directories."""
    root = data_dir / "session-storage"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    session_dir = root / session_id
    session_dir.mkdir(exist_ok=True)
    session_dir.chmod(0o700)
    path = session_dir / f"{collection}.jsonl"
    path.write_bytes(content)
    path.chmod(0o600)
    return path


def _seed_records(
    data_dir: Path,
    session_id: str,
    collection: str,
    count: int,
) -> Path:
    """Seed N valid records into one collection file."""
    lines = b"".join(
        _record_line(collection, {"index": index}) for index in range(count)
    )
    return _seed_file(data_dir, session_id, collection, lines)


async def test_append_creates_safe_layout_and_envelope(tmp_path: Path) -> None:
    """Append lazily creates 0700 dirs/0600 file and exact JSONL envelope."""
    store, data_dir = _store(tmp_path)
    session_id = str(uuid.uuid4())
    envelope = await store.append_record(
        session_id=session_id,
        collection="submissions",
        data={"name": "José 你好", "message": "line1\nline2"},
    )
    session_dir = data_dir / "session-storage" / session_id
    path = session_dir / "submissions.jsonl"
    assert session_dir.is_dir() and not session_dir.is_symlink()
    assert path.is_file() and not path.is_symlink()
    for directory in (data_dir / "session-storage", session_dir):
        info = directory.stat()
        assert stat.S_IMODE(info.st_mode) == 0o700
        assert (info.st_uid, info.st_gid) == (os.geteuid(), os.getegid())
    info = path.stat()
    assert stat.S_IMODE(info.st_mode) == 0o600
    assert (info.st_uid, info.st_gid) == (os.geteuid(), os.getegid())

    raw = path.read_bytes()
    assert raw.endswith(b"\n")
    assert raw.count(b"\n") == 1
    assert "José 你好".encode() in raw
    assert b"\\u" not in raw
    parsed = json.loads(raw)
    assert list(parsed) == ["id", "collection", "submitted_at", "data"]
    assert parsed["id"] == envelope.id
    assert uuid.UUID(parsed["id"]).version == 4
    assert parsed["collection"] == "submissions"
    assert parsed["submitted_at"] == envelope.submitted_at
    assert parsed["submitted_at"].endswith("Z")
    assert parsed["data"] == {"name": "José 你好", "message": "line1\nline2"}


async def test_validation_rejects_bad_sessions_and_collection_traversal(
    tmp_path: Path,
) -> None:
    """Session UUID and slug validation happen before touching storage."""
    store, data_dir = _store(tmp_path)
    valid_session = str(uuid.uuid4())
    for bad_session in ("../etc", "not-a-uuid", "", str(valid_session) + "/../x"):
        with pytest.raises(SessionStorageError):
            await store.append_record(
                session_id=bad_session,
                collection="submissions",
                data={"a": 1},
            )
    for bad_slug in (
        "",
        "Submissions",
        "../etc",
        "a/b",
        "a.b",
        "-bad",
        "a" * 33,
        "a b",
    ):
        with pytest.raises(DataValidationError):
            await store.append_record(
                session_id=valid_session,
                collection=bad_slug,
                data={"a": 1},
            )
    assert not (data_dir / "session-storage").exists()


async def test_backend_owned_0755_storage_root_is_tightened_on_first_open(
    tmp_path: Path,
) -> None:
    """Fresh Docker volume root 0755 is safely tightened to 0700 (GET/POST)."""
    # GET first on a fresh 0755 root returns empty instead of 500 and repairs it.
    store, data_dir = _store(tmp_path)
    root = data_dir / "session-storage"
    root.mkdir(parents=True)
    root.chmod(0o755)
    empty = await store.read_session_data(
        session_id=str(uuid.uuid4()),
        collection=None,
        limit=200,
    )
    assert empty == {
        "collections": [],
        "records": [],
        "total_records": 0,
        "truncated": False,
    }
    assert stat.S_IMODE(root.stat().st_mode) == 0o700

    # POST first on another fresh 0755 root creates 0700 session dir/0600 file.
    post_dir = tmp_path / "post-data"
    post_store = SessionDataStore(data_dir=post_dir)
    post_root = post_dir / "session-storage"
    post_root.mkdir(parents=True)
    post_root.chmod(0o755)
    session_id = str(uuid.uuid4())
    envelope = await post_store.append_record(
        session_id=session_id,
        collection="submissions",
        data={"name": "fresh volume"},
    )
    assert envelope.collection == "submissions"
    assert stat.S_IMODE(post_root.stat().st_mode) == 0o700
    session_dir = post_root / session_id
    file_path = session_dir / "submissions.jsonl"
    assert stat.S_IMODE(session_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(file_path.stat().st_mode) == 0o600
    read = await post_store.read_session_data(
        session_id=session_id,
        collection=None,
        limit=200,
    )
    assert read["total_records"] == 1
    assert read["records"][0]["data"] == {"name": "fresh volume"}


async def test_wrong_owner_0755_storage_root_is_rejected_without_repair(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Only backend-owned real storage roots are tightened; wrong owner fails."""
    store, data_dir = _store(tmp_path)
    root = data_dir / "session-storage"
    root.mkdir(parents=True)
    root.chmod(0o755)
    expected_uid = session_data_storage._expected_uid  # noqa: SLF001
    monkeypatch.setattr(
        session_data_storage,
        "_expected_uid",
        lambda: expected_uid() + 1,
    )
    with pytest.raises(SessionStorageError):
        await store.read_session_data(
            session_id=str(uuid.uuid4()),
            collection=None,
            limit=200,
        )
    with pytest.raises(SessionStorageError):
        await store.append_record(
            session_id=str(uuid.uuid4()),
            collection="submissions",
            data={"a": 1},
        )
    assert stat.S_IMODE(root.stat().st_mode) == 0o755


def test_local_compose_session_storage_volume_and_fresh_volume_docs() -> None:
    """Local compose mounts backend-only storage volume and docs explain first run."""
    backend_root = Path(__file__).resolve().parents[1]
    compose = (backend_root / "docker-compose.yml").read_text(encoding="utf-8")
    api_block = compose.split("\n  worker:\n", 1)[0]
    worker_block = compose.split("\n  worker:\n", 1)[1].split("\n  db:\n", 1)[0]
    assert "atoms-backend-session-storage:/data/session-storage" in api_block
    assert "session-storage" not in worker_block
    assert (
        "atoms-backend-session-storage:\n    name: atoms-backend-16-session-storage"
        in compose
    )
    readme = (backend_root / "README.md").read_text(encoding="utf-8")
    assert "fresh named-volume mountpoint" in readme
    assert "install -d -m 700" in readme
    assert "not writable on a normal dev host" in readme


async def test_read_missing_storage_is_empty_and_never_creates_dirs(
    tmp_path: Path,
) -> None:
    """GET on missing storage returns an empty payload without creating roots."""
    store, data_dir = _store(tmp_path)
    empty = await store.read_session_data(
        session_id=str(uuid.uuid4()),
        collection=None,
        limit=200,
    )
    assert empty == {
        "collections": [],
        "records": [],
        "total_records": 0,
        "truncated": False,
    }
    assert not data_dir.exists()


async def test_path_safety_rejects_symlinks_modes_owner_hardlinks_special(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Symlinks, hard links, wrong modes/owners, and non-regular files fail safe."""
    session_id = str(uuid.uuid4())
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "target.txt"
    outside_file.write_text("outside-secret", encoding="utf-8")
    outside_file.chmod(0o600)

    # Symlinked session-storage root.
    data_dir = tmp_path / "case-root"
    data_dir.mkdir()
    (data_dir / "session-storage").symlink_to(outside)
    store = SessionDataStore(data_dir=data_dir)
    with pytest.raises(SessionStorageError) as exc_info:
        await store.append_record(
            session_id=session_id,
            collection="submissions",
            data={"a": 1},
        )
    assert str(tmp_path) not in str(exc_info.value)
    assert list(outside.iterdir()) == [outside_file]
    with pytest.raises(SessionStorageError):
        await store.read_session_data(
            session_id=session_id,
            collection=None,
            limit=200,
        )

    # Symlinked session directory.
    data_dir2 = tmp_path / "case-session"
    root = data_dir2 / "session-storage"
    root.mkdir(parents=True)
    root.chmod(0o700)
    (root / session_id).symlink_to(outside)
    store2 = SessionDataStore(data_dir=data_dir2)
    with pytest.raises(SessionStorageError):
        await store2.append_record(
            session_id=session_id,
            collection="submissions",
            data={"a": 1},
        )
    with pytest.raises(SessionStorageError):
        await store2.read_session_data(
            session_id=session_id,
            collection=None,
            limit=200,
        )
    assert list(outside.iterdir()) == [outside_file]

    # Symlinked collection file.
    data_dir3 = tmp_path / "case-file"
    store3 = SessionDataStore(data_dir=data_dir3)
    session_dir = data_dir3 / "session-storage" / session_id
    session_dir.mkdir(parents=True)
    (data_dir3 / "session-storage").chmod(0o700)
    session_dir.chmod(0o700)
    (session_dir / "submissions.jsonl").symlink_to(outside_file)
    with pytest.raises(SessionStorageError):
        await store3.append_record(
            session_id=session_id,
            collection="submissions",
            data={"a": 1},
        )
    with pytest.raises(SessionStorageError):
        await store3.read_session_data(
            session_id=session_id,
            collection=None,
            limit=200,
        )
    assert outside_file.read_text(encoding="utf-8") == "outside-secret"

    # Wrong file mode (group/other accessible) and hard-link trick.
    data_dir4 = tmp_path / "case-mode"
    store4 = SessionDataStore(data_dir=data_dir4)
    await store4.append_record(
        session_id=session_id,
        collection="submissions",
        data={"a": 1},
    )
    file_path = data_dir4 / "session-storage" / session_id / "submissions.jsonl"
    file_path.chmod(0o644)
    with pytest.raises(SessionStorageError):
        await store4.append_record(
            session_id=session_id,
            collection="submissions",
            data={"a": 2},
        )
    with pytest.raises(SessionStorageError):
        await store4.read_session_data(
            session_id=session_id,
            collection=None,
            limit=200,
        )
    file_path.chmod(0o600)
    link_path = file_path.with_name("hardlink.tmp")
    os.link(file_path, link_path)
    assert file_path.stat().st_nlink == 2
    with pytest.raises(SessionStorageError):
        await store4.append_record(
            session_id=session_id,
            collection="submissions",
            data={"a": 2},
        )
    link_path.unlink()

    # Wrong directory mode.
    session_dir4 = data_dir4 / "session-storage" / session_id
    session_dir4.chmod(0o755)
    with pytest.raises(SessionStorageError):
        await store4.append_record(
            session_id=session_id,
            collection="submissions",
            data={"a": 2},
        )
    with pytest.raises(SessionStorageError):
        await store4.read_session_data(
            session_id=session_id,
            collection=None,
            limit=200,
        )
    session_dir4.chmod(0o700)

    # Wrong owner (simulated expected uid/gid mismatch).
    expected_uid = session_data_storage._expected_uid  # noqa: SLF001
    monkeypatch.setattr(
        session_data_storage,
        "_expected_uid",
        lambda: expected_uid() + 1,
    )
    with pytest.raises(SessionStorageError):
        await store4.append_record(
            session_id=session_id,
            collection="submissions",
            data={"a": 3},
        )
    with pytest.raises(SessionStorageError):
        await store4.read_session_data(
            session_id=session_id,
            collection=None,
            limit=200,
        )
    monkeypatch.setattr(session_data_storage, "_expected_uid", expected_uid)

    # Non-regular entry named like a collection file.
    data_dir5 = tmp_path / "case-dir-entry"
    store5 = SessionDataStore(data_dir=data_dir5)
    session_dir5 = data_dir5 / "session-storage" / session_id
    session_dir5.mkdir(parents=True)
    (data_dir5 / "session-storage").chmod(0o700)
    session_dir5.chmod(0o700)
    (session_dir5 / "submissions.jsonl").mkdir()
    with pytest.raises(SessionStorageError):
        await store5.append_record(
            session_id=session_id,
            collection="submissions",
            data={"a": 1},
        )
    with pytest.raises(SessionStorageError):
        await store5.read_session_data(
            session_id=session_id,
            collection=None,
            limit=200,
        )

    # Non-directory session-storage root.
    data_dir6 = tmp_path / "case-root-file"
    data_dir6.mkdir()
    (data_dir6 / "session-storage").write_text("file", encoding="utf-8")
    store6 = SessionDataStore(data_dir=data_dir6)
    with pytest.raises(SessionStorageError):
        await store6.append_record(
            session_id=session_id,
            collection="submissions",
            data={"a": 1},
        )


async def test_concurrent_appends_are_serialized_without_corruption(
    tmp_path: Path,
) -> None:
    """Concurrent submissions produce complete non-interleaved JSONL lines."""
    store, data_dir = _store(tmp_path)
    session_id = str(uuid.uuid4())
    envelopes = await asyncio.gather(
        *(
            store.append_record(
                session_id=session_id,
                collection="submissions",
                data={"index": index, "text": "x" * 50},
            )
            for index in range(40)
        ),
    )
    assert len({envelope.id for envelope in envelopes}) == 40
    path = data_dir / "session-storage" / session_id / "submissions.jsonl"
    raw_lines = path.read_bytes().split(b"\n")
    assert raw_lines[-1] == b""
    lines = raw_lines[:-1]
    assert len(lines) == 40
    seen: set[int] = set()
    for raw in lines:
        parsed = json.loads(raw)
        assert set(parsed) == {"id", "collection", "submitted_at", "data"}
        assert parsed["data"]["text"] == "x" * 50
        seen.add(parsed["data"]["index"])
    assert seen == set(range(40))

    read = await store.read_session_data(
        session_id=session_id,
        collection=None,
        limit=500,
    )
    assert read["total_records"] == 40
    assert read["truncated"] is False
    assert read["records"][0]["line"] in set(range(1, 41))


async def test_torn_and_malformed_lines_skipped_but_physical_lines_kept(
    tmp_path: Path,
) -> None:
    """Malformed/blank/torn lines are skipped; valid records keep line numbers."""
    store, data_dir = _store(tmp_path)
    session_id = str(uuid.uuid4())
    valid_a = _record_line(
        "submissions",
        {"name": "A"},
        submitted_at=datetime(2026, 12, 19, 8, 0, tzinfo=UTC),
    )
    valid_b = _record_line(
        "submissions",
        {"name": "B"},
        submitted_at=datetime(2026, 12, 19, 9, 0, tzinfo=UTC),
    )
    valid_c = _record_line(
        "submissions",
        {"name": "C"},
        submitted_at=datetime(2026, 12, 19, 10, 0, tzinfo=UTC),
    )
    content = (
        valid_a
        + b"not json\n"
        + valid_b
        + b"\n"
        + b'{"id":"missing-fields"}\n'
        + valid_c
        + b'{"id":"torn-trailing"'
    )
    _seed_file(data_dir, session_id, "submissions", content)
    read = await store.read_session_data(
        session_id=session_id,
        collection=None,
        limit=200,
    )
    assert [record["line"] for record in read["records"]] == [6, 3, 1]
    assert [record["data"]["name"] for record in read["records"]] == ["C", "B", "A"]
    assert read["collections"][0]["record_count"] == 3
    assert read["total_records"] == 3
    assert read["truncated"] is False

    # A trailing valid JSON object without newline is still a torn line.
    torn_session = str(uuid.uuid4())
    _seed_file(
        data_dir,
        torn_session,
        "submissions",
        valid_a.rstrip(b"\n"),
    )
    torn_read = await store.read_session_data(
        session_id=torn_session,
        collection=None,
        limit=200,
    )
    assert torn_read["records"] == []
    assert torn_read["collections"][0]["record_count"] == 0
    assert torn_read["collections"][0]["size_bytes"] == len(valid_a) - 1


async def test_append_after_torn_line_terminates_it_without_rewriting(
    tmp_path: Path,
) -> None:
    """Appending after a torn trailing line keeps prior bytes and adds new line."""
    store, data_dir = _store(tmp_path)
    session_id = str(uuid.uuid4())
    first = _record_line("submissions", {"name": "first"})
    torn = b'{"id":"torn"'
    path = _seed_file(data_dir, session_id, "submissions", first + torn)
    before = path.read_bytes()

    await store.append_record(
        session_id=session_id,
        collection="submissions",
        data={"name": "second"},
    )
    after = path.read_bytes()
    assert after.startswith(before)
    assert after[len(before) :].startswith(b"\n")
    read = await store.read_session_data(
        session_id=session_id,
        collection=None,
        limit=200,
    )
    assert [record["line"] for record in read["records"]] == [3, 1]
    assert [record["data"]["name"] for record in read["records"]] == [
        "second",
        "first",
    ]


async def test_quota_record_boundary_1000_and_cleanup_frees_quota(
    tmp_path: Path,
) -> None:
    """1000th record succeeds, 1001st is rejected; cleanup frees the quota."""
    data_dir = tmp_path / "data"
    store = SessionDataStore(data_dir=data_dir)
    workspace = WorkspaceService(data_dir=data_dir)
    session_id = str(uuid.uuid4())
    other_session = str(uuid.uuid4())
    _seed_records(data_dir, session_id, "submissions", COLLECTION_MAX_RECORDS - 1)
    other_file = _seed_file(
        data_dir,
        other_session,
        "submissions",
        _record_line("submissions", {"other": True}),
    )

    await store.append_record(
        session_id=session_id,
        collection="submissions",
        data={"index": "1000th"},
    )
    with pytest.raises(StorageQuotaExceededError):
        await store.append_record(
            session_id=session_id,
            collection="submissions",
            data={"index": "1001st"},
        )
    read = await store.read_session_data(
        session_id=session_id,
        collection=None,
        limit=1,
    )
    assert read["collections"][0]["record_count"] == COLLECTION_MAX_RECORDS
    assert read["total_records"] == COLLECTION_MAX_RECORDS
    assert read["truncated"] is True

    deletion_storage.remove_session_files(workspace, uuid.UUID(session_id))
    assert not (data_dir / "session-storage" / session_id).exists()
    assert other_file.is_file()

    # Quota is freed after cleanup; new append recreates a clean collection.
    await store.append_record(
        session_id=session_id,
        collection="submissions",
        data={"fresh": True},
    )
    fresh = await store.read_session_data(
        session_id=session_id,
        collection=None,
        limit=200,
    )
    assert fresh["total_records"] == 1
    assert fresh["records"][0]["data"] == {"fresh": True}

    # Final DELETE residual cleanup also removes storage.
    deletion_storage.remove_residual_files(workspace, uuid.UUID(session_id))
    assert not (data_dir / "session-storage" / session_id).exists()
    assert other_file.is_file()


async def test_quota_byte_boundary_5mib_exact_and_over(tmp_path: Path) -> None:
    """The 5 MiB session byte quota is inclusive at the exact boundary."""
    sample_submitted = format_iso_utc(datetime(2026, 12, 19, 8, 0, tzinfo=UTC))
    sample_line = serialize_stored_line(
        record_id="00000000-0000-4000-8000-000000000000",
        collection="submissions",
        submitted_at=sample_submitted,
        data={"a": 1},
    )
    line_len = len(sample_line)
    assert len(str(uuid.uuid4())) == 36
    assert len(format_iso_utc(datetime(2026, 1, 1, tzinfo=UTC))) == len(
        sample_submitted,
    )

    exact_data = tmp_path / "exact"
    exact_store = SessionDataStore(data_dir=exact_data)
    exact_session = str(uuid.uuid4())
    _seed_file(
        exact_data,
        exact_session,
        "filler",
        b"x" * (SESSION_STORAGE_MAX_BYTES - line_len),
    )
    await exact_store.append_record(
        session_id=exact_session,
        collection="submissions",
        data={"a": 1},
    )
    total = sum(
        path.stat().st_size
        for path in (exact_data / "session-storage" / exact_session).glob("*.jsonl")
    )
    assert total == SESSION_STORAGE_MAX_BYTES
    with pytest.raises(StorageQuotaExceededError):
        await exact_store.append_record(
            session_id=exact_session,
            collection="submissions",
            data={"a": 1},
        )

    over_data = tmp_path / "over"
    over_store = SessionDataStore(data_dir=over_data)
    over_session = str(uuid.uuid4())
    _seed_file(
        over_data,
        over_session,
        "filler",
        b"x" * (SESSION_STORAGE_MAX_BYTES - line_len + 1),
    )
    with pytest.raises(StorageQuotaExceededError):
        await over_store.append_record(
            session_id=over_session,
            collection="submissions",
            data={"a": 1},
        )
    assert not (
        over_data / "session-storage" / over_session / "submissions.jsonl"
    ).exists()


async def test_collections_total_and_records_ordering_filter_and_limit(
    tmp_path: Path,
) -> None:
    """Collections summary is all files; records sort newest-first with tie-breaks."""
    store, data_dir = _store(tmp_path)
    session_id = str(uuid.uuid4())
    t8 = datetime(2026, 12, 19, 8, 0, tzinfo=UTC)
    t9 = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
    submissions = (
        _record_line("submissions", {"name": "A"}, submitted_at=t8)
        + b"malformed\n"
        + _record_line("submissions", {"name": "B"}, submitted_at=t9)
        + _record_line("submissions", {"name": "B2"}, submitted_at=t9)
    )
    contact = _record_line("contact", {"name": "C"}, submitted_at=t9)
    _seed_file(data_dir, session_id, "submissions", submissions)
    _seed_file(data_dir, session_id, "contact", contact)

    read = await store.read_session_data(
        session_id=session_id,
        collection=None,
        limit=200,
    )
    assert [item["name"] for item in read["collections"]] == [
        "contact",
        "submissions",
    ]
    assert [item["record_count"] for item in read["collections"]] == [1, 3]
    assert [item["size_bytes"] for item in read["collections"]] == [
        len(contact),
        len(submissions),
    ]
    for item in read["collections"]:
        assert item["file"] == f"{item['name']}.jsonl"
        assert item["updated_at"] is not None
        assert item["updated_at"].endswith("Z")
    assert [
        (record["collection"], record["line"], record["data"]["name"])
        for record in read["records"]
    ] == [
        ("submissions", 4, "B2"),
        ("submissions", 3, "B"),
        ("contact", 1, "C"),
        ("submissions", 1, "A"),
    ]
    assert read["total_records"] == 4
    assert read["truncated"] is False

    filtered = await store.read_session_data(
        session_id=session_id,
        collection="contact",
        limit=200,
    )
    assert [item["name"] for item in filtered["collections"]] == [
        "contact",
        "submissions",
    ]
    assert [record["collection"] for record in filtered["records"]] == ["contact"]
    assert filtered["total_records"] == 1
    assert filtered["truncated"] is False

    limited = await store.read_session_data(
        session_id=session_id,
        collection="submissions",
        limit=2,
    )
    assert [
        (record["collection"], record["line"]) for record in limited["records"]
    ] == [("submissions", 4), ("submissions", 3)]
    assert limited["total_records"] == 3
    assert limited["truncated"] is True

    empty_filter = await store.read_session_data(
        session_id=session_id,
        collection="other",
        limit=200,
    )
    assert empty_filter["records"] == []
    assert empty_filter["total_records"] == 0
    assert empty_filter["truncated"] is False
    assert [item["name"] for item in empty_filter["collections"]] == [
        "contact",
        "submissions",
    ]


async def test_read_budget_5mib_bounds_scan_and_marks_truncated(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """GET scan reads at most 5 MiB; unread newer files set truncated/lower bound."""
    store, data_dir = _store(tmp_path)
    session_id = str(uuid.uuid4())
    valid_first = _record_line("aaa", {"name": "first"})
    filler = b"x" * (READ_BUDGET_BYTES - len(valid_first) - 1) + b"\n"
    _seed_file(data_dir, session_id, "aaa", valid_first + filler)
    valid_later = _record_line("zzz", {"name": "later"})
    _seed_file(data_dir, session_id, "zzz", valid_later)
    size_aaa = (data_dir / "session-storage" / session_id / "aaa.jsonl").stat()
    assert size_aaa.st_size == READ_BUDGET_BYTES

    original_read_all = session_data_storage._read_all_fd  # noqa: SLF001
    bytes_read = 0

    def counting_read(fd: int, max_bytes: int) -> bytes:
        nonlocal bytes_read
        data = original_read_all(fd, max_bytes)
        bytes_read += len(data)
        return data

    monkeypatch.setattr(session_data_storage, "_read_all_fd", counting_read)
    read = await store.read_session_data(
        session_id=session_id,
        collection=None,
        limit=200,
    )
    assert bytes_read <= READ_BUDGET_BYTES
    assert [item["name"] for item in read["collections"]] == ["aaa", "zzz"]
    assert read["collections"][0]["record_count"] == 1
    assert read["collections"][0]["size_bytes"] == READ_BUDGET_BYTES
    assert read["collections"][1]["record_count"] == 0
    assert read["collections"][1]["size_bytes"] == len(valid_later)
    assert [record["data"]["name"] for record in read["records"]] == ["first"]
    assert read["total_records"] == 1
    assert read["truncated"] is True

    filtered = await store.read_session_data(
        session_id=session_id,
        collection="zzz",
        limit=200,
    )
    assert filtered["records"] == []
    assert filtered["total_records"] == 0
    assert filtered["truncated"] is True
    assert [item["name"] for item in filtered["collections"]] == ["aaa", "zzz"]


async def test_read_many_tiny_collections_is_sorted_and_bounded(
    tmp_path: Path,
) -> None:
    """Many tiny collections stay complete/sorted within a bounded GET scan."""
    store, data_dir = _store(tmp_path)
    session_id = str(uuid.uuid4())
    count = 150
    for index in range(count):
        name = f"c{index:03d}"
        _seed_file(
            data_dir,
            session_id,
            name,
            _record_line(name, {"index": index}),
        )
    started = time.monotonic()
    read = await store.read_session_data(
        session_id=session_id,
        collection=None,
        limit=500,
    )
    elapsed = time.monotonic() - started
    assert elapsed < 5.0
    assert len(read["collections"]) == count
    assert [item["name"] for item in read["collections"]] == sorted(
        item["name"] for item in read["collections"]
    )
    assert all(item["record_count"] == 1 for item in read["collections"])
    assert read["total_records"] == count
    assert len(read["records"]) == count
    assert read["truncated"] is False
    assert len(json.dumps(read)) < 512 * 1024


def test_publish_and_offline_swap_never_touch_storage(tmp_path: Path) -> None:
    """Publishing swaps only staging→published and leaves session storage intact."""
    data_dir = tmp_path / "data"
    store = SessionDataStore(data_dir=data_dir)
    session_id = str(uuid.uuid4())
    asyncio.run(
        store.append_record(
            session_id=session_id,
            collection="submissions",
            data={"name": "Keep me"},
        ),
    )
    storage_file = data_dir / "session-storage" / session_id / "submissions.jsonl"
    before = storage_file.read_bytes()
    before_mtime = storage_file.stat().st_mtime_ns

    staging = data_dir / "staging" / session_id
    staging.mkdir(parents=True)
    (staging / "index.html").write_text("<html>site</html>", encoding="utf-8")
    published = data_dir / "published" / session_id
    published_root = data_dir / "published"
    swap = publish_storage.replace_published_from_staging(
        staging_path=staging,
        published_path=published,
        published_root=published_root,
    )
    publish_storage.commit_published_swap(swap)
    assert (published / "index.html").is_file()
    assert not any(
        path.name == "session-storage" or path.suffix == ".jsonl"
        for path in published.rglob("*")
    )
    assert storage_file.read_bytes() == before
    assert storage_file.stat().st_mtime_ns == before_mtime

    workspace = WorkspaceService(data_dir=data_dir)
    deletion_storage.remove_published_site(workspace, uuid.UUID(session_id))
    assert not published.exists()
    assert storage_file.read_bytes() == before
