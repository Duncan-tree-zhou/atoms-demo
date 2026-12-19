"""Integration tests for the manual publish API, swap, WS frames, and state."""

import asyncio
import contextlib
import json
import re
import stat
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport
from pytest import MonkeyPatch

from atoms_backend.db.models.session_model import SessionStatus
from atoms_backend.services.publish import (
    PublishBuildOutcome,
    PublishMetadata,
    WorkerPublishClient,
)
from atoms_backend.services.publish_storage import (
    PublishedSwap,
    PublishStorageError,
    cleanup_staging_path,
    commit_published_swap,
    replace_published_from_staging,
    rollback_published_swap,
    verify_staged_site,
)
from atoms_backend.services.workspace import (
    WorkspaceService,
    encode_publish_metadata,
)
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import authenticated_async_client, authenticated_test_client
from tests.fakes import FakeEngine
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    get_session_row,
    get_session_row_async,
    make_ws_app,
    poll_until,
    prepare_test_database,
    prepare_test_database_async,
    recv_status,
    recv_until,
    set_session_status,
    start_pending_execution,
)

VERSION_RE = re.compile(r"^\d{8}T\d{6}Z$")
INTERNAL_TOKEN = "internal-token-for-tests"  # noqa: S105


class FakePublishClient:
    """Scriptable in-process fake worker publish client with gating."""

    def __init__(self, workspace_service: WorkspaceService) -> None:
        self._workspace = workspace_service
        self._lock = threading.Lock()
        self.build_calls: list[PublishMetadata] = []
        self.finalize_calls: list[PublishMetadata] = []
        self.restore_calls: list[PublishMetadata] = []
        self.cancel_calls: list[str] = []
        self._blocked: set[str] = set()
        self._started: dict[str, threading.Event] = {}
        self._release_events: dict[
            str, tuple[asyncio.AbstractEventLoop, asyncio.Event]
        ] = {}
        self._build_outcomes: dict[str, PublishBuildOutcome] = {}
        self._finalize_outcomes: dict[str, PublishBuildOutcome] = {}
        self._omit_staging: set[str] = set()
        self._omit_index: set[str] = set()
        self._finalize_blocked: set[str] = set()
        self._finalize_started: dict[str, threading.Event] = {}
        self._finalize_release: dict[
            str, tuple[asyncio.AbstractEventLoop, asyncio.Event]
        ] = {}
        self._publish_backups: dict[str, tuple[dict[str, str], str | None]] = {}
        self._restore_blocked: set[str] = set()
        self._restore_started: dict[str, threading.Event] = {}
        self._restore_release: dict[
            str, tuple[asyncio.AbstractEventLoop, asyncio.Event]
        ] = {}
        self._restore_outcomes: list[PublishBuildOutcome] = []

    def set_block(self, session_id: str) -> None:
        """Block the next build for a session until released."""
        with self._lock:
            self._blocked.add(session_id)
            self._started.setdefault(session_id, threading.Event())

    def wait_started(self, session_id: str, timeout: float = 5.0) -> bool:
        """Wait until a build for the session has entered the fake worker."""
        with self._lock:
            event = self._started.setdefault(session_id, threading.Event())
        return event.wait(timeout)

    def release(self, session_id: str) -> None:
        """Release a gated build in the app event loop."""
        with self._lock:
            entry = self._release_events.get(session_id)
        if entry is None:
            return
        loop, event = entry
        if not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(event.set)

    def set_build_outcome(
        self,
        session_id: str,
        outcome: PublishBuildOutcome,
    ) -> None:
        """Override the build result for a session."""
        with self._lock:
            self._build_outcomes[session_id] = outcome

    def set_finalize_outcome(
        self,
        session_id: str,
        outcome: PublishBuildOutcome,
    ) -> None:
        """Override the finalize result for a session."""
        with self._lock:
            self._finalize_outcomes[session_id] = outcome

    def set_finalize_block(self, session_id: str) -> None:
        """Block the next finalize response after it writes publish.json."""
        with self._lock:
            self._finalize_blocked.add(session_id)
            self._finalize_started.setdefault(session_id, threading.Event())

    def wait_finalize_started(self, session_id: str, timeout: float = 5.0) -> bool:
        """Wait until finalize has written publish.json and is blocked."""
        with self._lock:
            event = self._finalize_started.setdefault(session_id, threading.Event())
        return event.wait(timeout)

    def release_finalize(self, session_id: str) -> None:
        """Release a gated fake finalize response."""
        with self._lock:
            entry = self._finalize_release.get(session_id)
        if entry is None:
            return
        loop, event = entry
        if not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(event.set)

    def set_restore_block(self, session_id: str) -> None:
        """Block the next restore call until released."""
        with self._lock:
            self._restore_blocked.add(session_id)
            self._restore_started.setdefault(session_id, threading.Event())

    def wait_restore_started(self, session_id: str, timeout: float = 5.0) -> bool:
        """Wait until a restore call has entered the fake worker."""
        with self._lock:
            event = self._restore_started.setdefault(session_id, threading.Event())
        return event.wait(timeout)

    def release_restore(self, session_id: str) -> None:
        """Release a gated fake restore call."""
        with self._lock:
            entry = self._restore_release.get(session_id)
        if entry is None:
            return
        loop, event = entry
        if not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(event.set)

    def queue_restore_outcomes(self, *outcomes: PublishBuildOutcome) -> None:
        """Queue restore results returned before the default success behavior."""
        with self._lock:
            self._restore_outcomes.extend(outcomes)

    def omit_staging(self, session_id: str) -> None:
        """Do not create staging output on the next successful build."""
        with self._lock:
            self._omit_staging.add(session_id)

    def omit_index(self, session_id: str) -> None:
        """Create staging without index.html on the next successful build."""
        with self._lock:
            self._omit_index.add(session_id)

    async def build(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        """Record and optionally gate a build, writing staged files on success."""
        session_id = metadata.session_id
        with self._lock:
            self.build_calls.append(metadata)
            blocked = session_id in self._blocked
            outcome = self._build_outcomes.get(
                session_id,
                PublishBuildOutcome(succeeded=True, log_file="publish-test.log"),
            )
        if blocked:
            loop = asyncio.get_running_loop()
            event = asyncio.Event()
            with self._lock:
                self._release_events[session_id] = (loop, event)
                self._started.setdefault(session_id, threading.Event()).set()
            await event.wait()
            with self._lock:
                self._blocked.discard(session_id)
                self._release_events.pop(session_id, None)
        if not outcome.succeeded:
            return outcome
        with self._lock:
            omit_staging = session_id in self._omit_staging
            omit_index = session_id in self._omit_index
            self._omit_staging.discard(session_id)
            self._omit_index.discard(session_id)
        if not omit_staging:
            self._write_staging(metadata, include_index=not omit_index)
        return outcome

    def _write_staging(self, metadata: PublishMetadata, *, include_index: bool) -> None:
        """Stage a fake built site with unique content per version."""
        parsed = uuid.UUID(metadata.session_id)
        staging_root = self._workspace.staging_root()
        staging_root.mkdir(parents=True, exist_ok=True)
        staging_path = self._workspace.staging_path(parsed)
        cleanup_staging_path(staging_path)
        staging_path.mkdir(parents=True, exist_ok=True)
        (staging_path / "assets").mkdir()
        (staging_path / "assets" / "app.js").write_text(
            f"console.log('{metadata.version}:{metadata.published_at}');",
            encoding="utf-8",
        )
        if include_index:
            (staging_path / "index.html").write_text(
                f"<html><body>{metadata.version}:{metadata.published_at}</body></html>",
                encoding="utf-8",
            )

    async def finalize(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        """Snapshot/write publish.json, optionally gate, then return the outcome."""
        session_id = metadata.session_id
        with self._lock:
            self.finalize_calls.append(metadata)
            outcome = self._finalize_outcomes.get(
                session_id,
                PublishBuildOutcome(succeeded=True),
            )
            blocked = session_id in self._finalize_blocked
        workspace = self._workspace.workspace_path(uuid.UUID(session_id))
        publish_path = workspace / "publish.json"
        try:
            old_raw: str | None = publish_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            old_raw = None
        fields = {
            "published_url": metadata.published_url,
            "published_at": metadata.published_at,
            "version": metadata.version,
        }
        with self._lock:
            self._publish_backups[session_id] = (fields, old_raw)
        content = encode_publish_metadata(
            session_id=session_id,
            published_url=metadata.published_url,
            published_at=metadata.published_at,
            version=metadata.version,
        )
        temp_path = workspace / f".publish.json.tmp-{uuid.uuid4().hex}"
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(publish_path)
        if blocked:
            loop = asyncio.get_running_loop()
            event = asyncio.Event()
            with self._lock:
                self._finalize_release[session_id] = (loop, event)
                self._finalize_started.setdefault(session_id, threading.Event()).set()
            await event.wait()
            with self._lock:
                self._finalize_blocked.discard(session_id)
                self._finalize_release.pop(session_id, None)
        return outcome

    async def restore(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        """Restore the previous publish.json snapshot when metadata matches."""
        session_id = metadata.session_id
        with self._lock:
            self.restore_calls.append(metadata)
            outcome = (
                self._restore_outcomes.pop(0)
                if self._restore_outcomes
                else PublishBuildOutcome(succeeded=True)
            )
            blocked = session_id in self._restore_blocked
        if outcome.succeeded and blocked:
            loop = asyncio.get_running_loop()
            event = asyncio.Event()
            with self._lock:
                self._restore_release[session_id] = (loop, event)
                self._restore_started.setdefault(session_id, threading.Event()).set()
            await event.wait()
            with self._lock:
                self._restore_blocked.discard(session_id)
                self._restore_release.pop(session_id, None)
        if not outcome.succeeded:
            return outcome
        with self._lock:
            backup = self._publish_backups.get(session_id)
        fields = {
            "published_url": metadata.published_url,
            "published_at": metadata.published_at,
            "version": metadata.version,
        }
        if backup is None or backup[0] != fields:
            return PublishBuildOutcome(succeeded=True, restored=False)
        _fields, old_raw = backup
        workspace = self._workspace.workspace_path(uuid.UUID(session_id))
        publish_path = workspace / "publish.json"
        if old_raw is None:
            publish_path.unlink(missing_ok=True)
        else:
            temp_path = workspace / f".publish.json.tmp-{uuid.uuid4().hex}"
            temp_path.write_text(old_raw, encoding="utf-8")
            temp_path.replace(publish_path)
        with self._lock:
            self._publish_backups.pop(session_id, None)
        return PublishBuildOutcome(succeeded=True, restored=True)

    async def cancel(self, session_id: str) -> None:
        """Record a worker cancel request."""
        with self._lock:
            self.cancel_calls.append(session_id)


def _make_publish_app() -> tuple[FastAPI, FakePublishClient]:
    """Build the real app with a fake worker publish client."""
    prepare_test_database()
    app, _fake_engine = make_ws_app()
    publish_client = FakePublishClient(app.state.workspace_service)
    app.state.publish_client = publish_client
    return app, publish_client


def _parse_ts(value: str) -> datetime:
    """Parse an ISO UTC timestamp from a session payload."""
    assert value.endswith("Z")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _read_publish_json(workspace: Path) -> tuple[str, dict[str, Any]]:
    """Return raw and parsed publish.json content."""
    raw = (workspace / "publish.json").read_text(encoding="utf-8")
    data: dict[str, Any] = json.loads(raw)
    return raw, data


def _workspace(data_dir: Path, session_id: str) -> Path:
    """Return the session workspace path under isolated_data_dir."""
    return data_dir / "workspaces" / session_id


def _open_sockets(
    client: TestClient,
    session_ids: list[str],
) -> tuple[contextlib.ExitStack, list[Any]]:
    """Open WebSocket connections and consume their ready frames."""
    stack = contextlib.ExitStack()
    sockets: list[Any] = []
    for session_id in session_ids:
        ws = stack.enter_context(
            client.websocket_connect(f"/api/sessions/{session_id}/ws"),
        )
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        sockets.append(ws)
    return stack, sockets


def _start_publish(client: TestClient, session_id: str) -> dict[str, Any]:
    """POST publish and return the 202 session payload."""
    response = client.post(f"/api/sessions/{session_id}/publish")
    assert response.status_code == 202
    assert response.headers["content-type"].startswith("application/json")
    payload: dict[str, Any] = response.json()
    return payload


def _wait_idle(
    client: TestClient,
    session_id: str,
    *,
    status: str = "idle",
) -> dict[str, Any]:
    """Poll GET /api/sessions/{id} until it reaches the expected status."""
    result: dict[str, Any] = poll_until(
        lambda: get_session(client, session_id),
        lambda item: item["status"] == status,
    )
    return result


def test_publish_success_202_frames_db_files_and_ws_order(  # noqa: PLR0915
    isolated_data_dir: Path,
) -> None:
    """Successful publish returns 202, broadcasts ordered frames, and swaps files."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client, title="Site")
        other = create_ws_session(client, title="Other")
        workspace = _workspace(isolated_data_dir, session["id"])
        _raw_initial, initial_publish = _read_publish_json(workspace)
        assert initial_publish == {
            "session_id": session["id"],
            "published_url": None,
            "published_at": None,
            "version": None,
        }
        before = get_session(client, session["id"])
        fake.set_block(session["id"])
        stack, sockets = _open_sockets(
            client,
            [session["id"], session["id"], other["id"]],
        )
        try:
            ws_a, ws_b, ws_other = sockets
            started_at = time.monotonic()
            accepted = _start_publish(client, session["id"])
            elapsed = time.monotonic() - started_at
            assert elapsed < 2.0
            assert accepted["id"] == session["id"]
            assert accepted["title"] == "Site"
            assert accepted["status"] == "publishing"
            assert accepted["last_error"] is None
            assert accepted["published_url"] is None
            assert accepted["published_at"] is None
            assert accepted["created_at"] == before["created_at"]
            assert _parse_ts(accepted["updated_at"]) > _parse_ts(before["updated_at"])
            assert fake.wait_started(session["id"])

            start_frames_a = recv_until(
                ws_a,
                lambda frame: frame.get("type") == "session",
            )
            start_frames_b = recv_until(
                ws_b,
                lambda frame: frame.get("type") == "session",
            )
            for frames in (start_frames_a, start_frames_b):
                assert [frame["type"] for frame in frames] == ["status", "session"]
                assert frames[0] == {
                    "type": "status",
                    "session_id": session["id"],
                    "status": "publishing",
                }
                assert frames[1]["session"] == accepted

            assert get_session(client, session["id"])["status"] == "publishing"
            build_metadata = fake.build_calls[-1]
            assert build_metadata.session_id == session["id"]
            assert build_metadata.published_url == (
                f"https://atoms.treezh.com/p/{session['id']}/"
            )
            assert build_metadata.published_at.endswith("Z")
            assert VERSION_RE.fullmatch(build_metadata.version)
            assert fake.finalize_calls == []

            overlap = client.post(f"/api/sessions/{session['id']}/publish")
            assert overlap.status_code == 409
            assert overlap.json()["error"]["code"] == "publish_in_progress"
            busy = client.post(f"/api/sessions/{other['id']}/publish")
            assert busy.status_code == 409
            assert busy.json()["error"]["code"] == "publish_busy"

            ws_a.send_json({"type": "user_message", "text": "blocked"})
            error_frame = ws_a.receive_json()
            assert error_frame["type"] == "error"
            assert error_frame["code"] == "publish_in_progress"
            assert get_messages(client, session["id"]) == []
            ws_a.send_json({"type": "cancel"})

            fake.release(session["id"])
            frames_a = recv_status(ws_a, "idle")
            frames_b = recv_status(ws_b, "idle")
            assert frames_a == frames_b
            assert [frame["type"] for frame in frames_a] == [
                "published",
                "session",
                "status",
            ]
            published_frame, session_frame, status_frame = frames_a
            published_at = published_frame["published_at"]
            assert published_frame == {
                "type": "published",
                "session_id": session["id"],
                "published_url": f"https://atoms.treezh.com/p/{session['id']}/",
                "published_at": published_at,
            }
            final_session = get_session(client, session["id"])
            assert session_frame["session"] == final_session
            assert status_frame == {
                "type": "status",
                "session_id": session["id"],
                "status": "idle",
            }
            assert final_session["status"] == "idle"
            assert final_session["last_error"] is None
            assert final_session["published_url"] == published_frame["published_url"]
            assert final_session["published_at"] == published_at
            assert _parse_ts(final_session["updated_at"]) > _parse_ts(
                accepted["updated_at"],
            )

            raw_publish, publish_meta = _read_publish_json(workspace)
            assert publish_meta == {
                "session_id": session["id"],
                "published_url": published_frame["published_url"],
                "published_at": published_at,
                "version": build_metadata.version,
            }
            assert raw_publish == encode_publish_metadata(
                session_id=session["id"],
                published_url=published_frame["published_url"],
                published_at=published_at,
                version=build_metadata.version,
            )
            assert publish_meta != initial_publish

            published_root = isolated_data_dir / "published"
            published = published_root / session["id"]
            index = published / "index.html"
            asset = published / "assets" / "app.js"
            assert index.is_file()
            assert asset.is_file()
            assert build_metadata.version in index.read_text(encoding="utf-8")
            assert build_metadata.version in asset.read_text(encoding="utf-8")
            assert stat.S_IMODE(published.stat().st_mode) == 0o755
            assert stat.S_IMODE((published / "assets").stat().st_mode) == 0o755
            assert stat.S_IMODE(index.stat().st_mode) == 0o644
            assert stat.S_IMODE(asset.stat().st_mode) == 0o644
            assert not (isolated_data_dir / "staging" / session["id"]).exists()
            assert not [
                entry.name
                for entry in published_root.iterdir()
                if entry.name.startswith(".")
            ]

            start_pending_execution(client, other["id"], "hello")
            other_frames = recv_status(ws_other, "idle")
            assert all(frame.get("type") != "published" for frame in other_frames)
            assert all(
                not (
                    frame.get("type") == "status"
                    and frame.get("status") == "publishing"
                )
                for frame in other_frames
            )

            start_pending_execution(client, session["id"], "hello")
            turn_frames = recv_status(ws_a, "idle")
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "completed"
                for frame in turn_frames
            )

            second = _start_publish(client, other["id"])
            assert second["status"] == "publishing"
            other_done = _wait_idle(client, other["id"])
            assert other_done["published_url"] == (
                f"https://atoms.treezh.com/p/{other['id']}/"
            )
        finally:
            stack.close()


def test_publish_failure_retains_previous_snapshot_publish_json_and_fields(  # noqa: PLR0915
    isolated_data_dir: Path,
) -> None:
    """A failed publish keeps previous published files, publish.json, and fields."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        workspace = _workspace(isolated_data_dir, session["id"])
        fake.set_block(session["id"])
        _start_publish(client, session["id"])
        assert fake.wait_started(session["id"])
        fake.release(session["id"])
        first = _wait_idle(client, session["id"])
        published = isolated_data_dir / "published" / session["id"]
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _old_publish = _read_publish_json(workspace)
        old_asset = (published / "assets" / "app.js").read_text(encoding="utf-8")

        fake.set_build_outcome(
            session["id"],
            PublishBuildOutcome(
                succeeded=False,
                code="build_error",
                message="Publish failed: build exited with code 1 (see logs).",
            ),
        )
        stack, sockets = _open_sockets(client, [session["id"], session["id"]])
        try:
            ws_a, ws_b = sockets
            accepted = _start_publish(client, session["id"])
            assert accepted["status"] == "publishing"
            assert accepted["published_url"] == first["published_url"]
            assert accepted["published_at"] == first["published_at"]
            for ws in (ws_a, ws_b):
                start = recv_until(ws, lambda frame: frame.get("type") == "session")
                assert [frame["type"] for frame in start] == ["status", "session"]
            failure_a = recv_status(ws_a, "failed")
            failure_b = recv_status(ws_b, "failed")
            assert failure_a == failure_b
            assert [frame["type"] for frame in failure_a] == ["session", "status"]
            failed_session = failure_a[0]["session"]
            assert failed_session["status"] == "failed"
            assert failed_session["last_error"] == (
                "Publish failed: build exited with code 1 (see logs)."
            )
            assert failed_session["published_url"] == first["published_url"]
            assert failed_session["published_at"] == first["published_at"]
            assert failure_a[1] == {
                "type": "status",
                "session_id": session["id"],
                "status": "failed",
            }
            stored = get_session(client, session["id"])
            assert stored["status"] == "failed"
            assert stored["last_error"] == failed_session["last_error"]
            assert stored["published_url"] == first["published_url"]
            assert stored["published_at"] == first["published_at"]
            assert _parse_ts(stored["updated_at"]) > _parse_ts(first["updated_at"])

            assert (published / "index.html").read_text(encoding="utf-8") == old_index
            assert (published / "assets" / "app.js").read_text(
                encoding="utf-8",
            ) == old_asset
            raw_publish, _publish = _read_publish_json(workspace)
            assert raw_publish == old_raw_publish
            assert not (isolated_data_dir / "staging" / session["id"]).exists()
            assert not [
                entry.name
                for entry in (isolated_data_dir / "published").iterdir()
                if entry.name.startswith(".")
            ]

            fresh = create_ws_session(client)
            fresh_workspace = _workspace(isolated_data_dir, fresh["id"])
            fresh_initial = fresh_workspace / "publish.json"
            fresh_initial_raw = fresh_initial.read_text(encoding="utf-8")
            fake.set_build_outcome(
                fresh["id"],
                PublishBuildOutcome(
                    succeeded=False,
                    code="timeout",
                    message="Publish failed: the build timed out after 1 seconds "
                    "(see logs).",
                ),
            )
            _start_publish(client, fresh["id"])
            fresh_failed = _wait_idle(client, fresh["id"], status="failed")
            assert fresh_failed["last_error"] == (
                "Publish failed: the build timed out after 1 seconds (see logs)."
            )
            assert fresh_failed["published_url"] is None
            assert fresh_failed["published_at"] is None
            assert fresh_initial.read_text(encoding="utf-8") == fresh_initial_raw
            assert not (isolated_data_dir / "published" / fresh["id"]).exists()
            assert not (isolated_data_dir / "staging" / fresh["id"]).exists()

            fake.set_build_outcome(
                session["id"],
                PublishBuildOutcome(succeeded=True, log_file="publish-ok.log"),
            )
            second_start = _start_publish(client, session["id"])
            assert second_start["status"] == "publishing"
            recovered = _wait_idle(client, session["id"])
            assert recovered["status"] == "idle"
            assert recovered["last_error"] is None
            assert recovered["published_url"] == (
                f"https://atoms.treezh.com/p/{session['id']}/"
            )
            assert (published / "index.html").read_text(
                encoding="utf-8",
            ) != old_index
            _raw_new, new_publish = _read_publish_json(workspace)
            assert new_publish["published_at"] == recovered["published_at"]
            assert new_publish["published_at"] != _old_publish["published_at"]
            assert VERSION_RE.fullmatch(new_publish["version"])
        finally:
            stack.close()


def test_publish_missing_staging_index_keeps_previous_snapshot(
    isolated_data_dir: Path,
) -> None:
    """A worker success without staging index.html fails and retains old site."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        workspace = _workspace(isolated_data_dir, session["id"])
        fake.set_block(session["id"])
        _start_publish(client, session["id"])
        assert fake.wait_started(session["id"])
        fake.release(session["id"])
        first = _wait_idle(client, session["id"])
        published = isolated_data_dir / "published" / session["id"]
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        finalize_count_before = len(fake.finalize_calls)

        fake.omit_index(session["id"])
        _start_publish(client, session["id"])
        failed = _wait_idle(client, session["id"], status="failed")
        assert failed["last_error"] == (
            "Publish failed: the built site is missing index.html (see logs)."
        )
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish
        assert len(fake.finalize_calls) == finalize_count_before
        assert not (isolated_data_dir / "staging" / session["id"]).exists()

        _start_publish(client, session["id"])
        recovered = _wait_idle(client, session["id"])
        assert recovered["status"] == "idle"
        assert (published / "index.html").read_text(
            encoding="utf-8",
        ) != old_index


def test_publish_finalize_failure_rolls_back_published_and_restores_fields(
    isolated_data_dir: Path,
) -> None:
    """A worker finalize failure restores previous published/publish.json/fields."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        workspace = _workspace(isolated_data_dir, session["id"])
        fake.set_block(session["id"])
        _start_publish(client, session["id"])
        assert fake.wait_started(session["id"])
        fake.release(session["id"])
        first = _wait_idle(client, session["id"])
        published = isolated_data_dir / "published" / session["id"]
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_asset = (published / "assets" / "app.js").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)

        fake.set_finalize_outcome(
            session["id"],
            PublishBuildOutcome(
                succeeded=False,
                code="metadata_error",
                message="Publish failed: the publish metadata could not be saved.",
            ),
        )
        _start_publish(client, session["id"])
        failed = _wait_idle(client, session["id"], status="failed")
        assert failed["last_error"] == (
            "Publish failed: the publish metadata could not be saved."
        )
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        assert (published / "assets" / "app.js").read_text(
            encoding="utf-8",
        ) == old_asset
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish
        assert not (isolated_data_dir / "staging" / session["id"]).exists()
        assert not [
            entry.name
            for entry in (isolated_data_dir / "published").iterdir()
            if entry.name.startswith(".")
        ]


def test_publish_swap_error_retains_previous_snapshot_and_releases_slot(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A staging-to-published swap error fails safely and frees the slot."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        workspace = _workspace(isolated_data_dir, session["id"])
        fake.set_block(session["id"])
        _start_publish(client, session["id"])
        assert fake.wait_started(session["id"])
        fake.release(session["id"])
        first = _wait_idle(client, session["id"])
        published = isolated_data_dir / "published" / session["id"]
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)

        def _fail_swap(**_kwargs: Any) -> PublishedSwap:
            raise PublishStorageError("simulated swap failure")

        with monkeypatch.context() as scoped:
            scoped.setattr(
                "atoms_backend.services.publish.replace_published_from_staging",
                _fail_swap,
            )
            _start_publish(client, session["id"])
            failed = _wait_idle(client, session["id"], status="failed")
        assert failed["last_error"] == (
            "Publish failed: the published site could not be updated."
        )
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish
        assert not (isolated_data_dir / "staging" / session["id"]).exists()

        _start_publish(client, session["id"])
        recovered = _wait_idle(client, session["id"])
        assert recovered["status"] == "idle"
        assert recovered["last_error"] is None


def test_publish_db_persist_failure_rolls_back_swap_and_frees_slot(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A DB failure after swap restores the old site and still fails safely."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        workspace = _workspace(isolated_data_dir, session["id"])
        fake.set_block(session["id"])
        _start_publish(client, session["id"])
        assert fake.wait_started(session["id"])
        fake.release(session["id"])
        first = _wait_idle(client, session["id"])
        published = isolated_data_dir / "published" / session["id"]
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        coordinator = app.state.publish_coordinator
        original_persist_success = coordinator._persist_success  # noqa: SLF001

        async def _failing_persist_success(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("simulated DB failure")

        monkeypatch.setattr(
            coordinator,
            "_persist_success",
            _failing_persist_success,
        )
        _start_publish(client, session["id"])
        failed = _wait_idle(client, session["id"], status="failed")
        assert failed["last_error"] == (
            "Publish failed: the publish result could not be saved."
        )
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish
        assert not (isolated_data_dir / "staging" / session["id"]).exists()

        monkeypatch.setattr(
            coordinator,
            "_persist_success",
            original_persist_success,
        )
        _start_publish(client, session["id"])
        recovered = _wait_idle(client, session["id"])
        assert recovered["status"] == "idle"


def test_publish_failure_db_error_falls_back_to_failed_status(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A transient DB error persisting a failure retries once and unblocks."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        coordinator = app.state.publish_coordinator
        original_persist_failure = coordinator._persist_failure  # noqa: SLF001
        remaining = {"count": 1}

        async def _flaky_persist_failure(*args: Any, **kwargs: Any) -> Any:
            if remaining["count"] > 0:
                remaining["count"] -= 1
                raise RuntimeError("simulated failure persistence DB error")
            return await original_persist_failure(*args, **kwargs)

        monkeypatch.setattr(
            coordinator,
            "_persist_failure",
            _flaky_persist_failure,
        )
        fake.set_build_outcome(
            session["id"],
            PublishBuildOutcome(
                succeeded=False,
                code="build_error",
                message="Publish failed: build exited with code 2 (see logs).",
            ),
        )
        _start_publish(client, session["id"])
        failed = _wait_idle(client, session["id"], status="failed")
        assert failed["last_error"] == (
            "Publish failed: build exited with code 2 (see logs)."
        )
        assert remaining["count"] == 0

        monkeypatch.setattr(
            coordinator,
            "_persist_failure",
            original_persist_failure,
        )
        fake.set_build_outcome(
            session["id"],
            PublishBuildOutcome(succeeded=True, log_file="publish-recovered.log"),
        )
        _start_publish(client, session["id"])
        recovered = _wait_idle(client, session["id"])
        assert recovered["status"] == "idle"


def test_publish_conflicts_404_500_and_ordering() -> None:  # noqa: PLR0915
    """Publish returns exact 404/409/500 codes and checks session state first."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app, raise_server_exceptions=False) as client:
        unknown = uuid.uuid4()
        missing = client.post(f"/api/sessions/{unknown}/publish")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "session_not_found"
        malformed = client.post("/api/sessions/not-a-uuid/publish")
        assert malformed.status_code == 404
        assert malformed.json()["error"]["code"] == "session_not_found"

        session = create_ws_session(client)
        queued = create_ws_session(client)
        generating = create_ws_session(client)
        publishing = create_ws_session(client)
        set_session_status(queued["id"], SessionStatus.QUEUED)
        set_session_status(generating["id"], SessionStatus.GENERATING)
        set_session_status(publishing["id"], SessionStatus.PUBLISHING)
        for item in (queued, generating):
            response = client.post(f"/api/sessions/{item['id']}/publish")
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "turn_in_progress"
        publishing_response = client.post(
            f"/api/sessions/{publishing['id']}/publish",
        )
        assert publishing_response.status_code == 409
        assert publishing_response.json()["error"]["code"] == "publish_in_progress"
        assert (
            client.post(f"/api/sessions/{queued['id']}/publish").json()["error"]["code"]
            == "turn_in_progress"
        )

        fake.set_block(session["id"])
        _start_publish(client, session["id"])
        assert fake.wait_started(session["id"])
        busy_session = create_ws_session(client)
        queued_while_busy = create_ws_session(client)
        set_session_status(queued_while_busy["id"], SessionStatus.QUEUED)
        state_first = client.post(
            f"/api/sessions/{queued_while_busy['id']}/publish",
        )
        assert state_first.status_code == 409
        assert state_first.json()["error"]["code"] == "turn_in_progress"
        busy = client.post(f"/api/sessions/{busy_session['id']}/publish")
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "publish_busy"
        double = client.post(f"/api/sessions/{session['id']}/publish")
        assert double.status_code == 409
        assert double.json()["error"]["code"] == "publish_in_progress"
        fake.release(session["id"])
        _wait_idle(client, session["id"])

        coordinator = app.state.publish_coordinator
        original = coordinator._admit_publish_locked  # noqa: SLF001
        detail = "do-not-leak-publish-error"

        async def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError(detail)

        coordinator._admit_publish_locked = _boom  # noqa: SLF001
        try:
            failed = client.post(f"/api/sessions/{busy_session['id']}/publish")
            assert failed.status_code == 500
            body = failed.json()
            assert body["error"]["code"] == "internal_error"
            assert detail not in failed.text
        finally:
            coordinator._admit_publish_locked = original  # noqa: SLF001


def test_publish_public_origin_stripping(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """ATOMS_BACKEND_PUBLIC_ORIGIN trailing slashes are stripped in URLs."""
    app, fake = _make_publish_app()
    monkeypatch.setattr(settings, "public_origin", "https://example.test///")
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        _start_publish(client, session["id"])
        done = _wait_idle(client, session["id"])
        expected = f"https://example.test/p/{session['id']}/"
        assert done["published_url"] == expected
        workspace = _workspace(isolated_data_dir, session["id"])
        _raw, metadata = _read_publish_json(workspace)
        assert metadata["published_url"] == expected
        assert metadata["published_at"] == done["published_at"]
        assert VERSION_RE.fullmatch(metadata["version"])
        published_instant = _parse_ts(done["published_at"]).astimezone(UTC)
        assert metadata["version"] == published_instant.strftime("%Y%m%dT%H%M%SZ")
        assert fake.finalize_calls[-1].published_url == expected


def test_publish_startup_and_shutdown_reconciliation(
    isolated_data_dir: Path,
) -> None:
    """Restart/shutdown reconcile publishing sessions and clean staging."""
    prepare_test_database()
    first_app, _first_fake = make_ws_app()
    with authenticated_test_client(first_app) as client:
        session = create_ws_session(client)
    set_session_status(session["id"], SessionStatus.PUBLISHING)
    staging = isolated_data_dir / "staging" / session["id"]
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "index.html").write_text("stale", encoding="utf-8")

    restarted_app, _restarted_fake = _make_publish_client_app()
    with authenticated_test_client(restarted_app) as client:
        stored = get_session(client, session["id"])
        assert stored["status"] == "failed"
        assert stored["last_error"]
        assert "server restart" in stored["last_error"]
        assert not staging.exists()
        _start_publish(client, session["id"])
        recovered = _wait_idle(client, session["id"])
        assert recovered["status"] == "idle"

    shutdown_app, shutdown_fake = _make_publish_client_app()
    with authenticated_test_client(shutdown_app) as client:
        active = create_ws_session(client)
        shutdown_fake.set_block(active["id"])
        _start_publish(client, active["id"])
        assert shutdown_fake.wait_started(active["id"])
        workspace = _workspace(isolated_data_dir, active["id"])
        initial_raw, _ = _read_publish_json(workspace)
        assert stdout_session_state(client, active["id"]) == "publishing"

    stored_shutdown = get_session_row_status(active["id"])
    assert stored_shutdown["status"] == "failed"
    assert stored_shutdown["last_error"]
    assert "server shutdown" in stored_shutdown["last_error"]
    assert active["id"] in shutdown_fake.cancel_calls
    assert not (isolated_data_dir / "staging" / active["id"]).exists()
    raw_after, _ = _read_publish_json(workspace)
    assert raw_after == initial_raw


def _make_publish_client_app() -> tuple[FastAPI, FakePublishClient]:
    """Build an app without clearing the test database."""
    app, _fake_engine = make_ws_app()
    publish_client = FakePublishClient(app.state.workspace_service)
    app.state.publish_client = publish_client
    return app, publish_client


def stdout_session_state(client: TestClient, session_id: str) -> str:
    """Return the session status via REST."""
    status: str = get_session(client, session_id)["status"]
    return status


def get_session_row_status(session_id: str) -> dict[str, Any]:
    """Read session status/last_error from the database."""
    row: dict[str, Any] = get_session_row(session_id)
    return row


def test_publish_storage_atomic_swap_rollback_and_modes(
    tmp_path: Path,
) -> None:
    """Storage helpers keep the old snapshot until commit and restore on rollback."""
    published_root = tmp_path / "published"
    published = published_root / "session-1"
    staging = tmp_path / "staging" / "session-1"
    published.mkdir(parents=True)
    (published / "index.html").write_text("old site", encoding="utf-8")
    (published / "index.html").chmod(0o600)
    staging.mkdir(parents=True)
    (staging / "index.html").write_text("new site", encoding="utf-8")
    (staging / "assets").mkdir()
    (staging / "assets" / "app.js").write_text("new asset", encoding="utf-8")
    (staging / "assets" / "app.js").chmod(0o600)
    (staging / "index.html").chmod(0o600)

    swap = replace_published_from_staging(
        staging_path=staging,
        published_path=published,
        published_root=published_root,
    )

    assert swap.backup_path is not None
    assert swap.backup_path.is_dir()
    assert (swap.backup_path / "index.html").read_text(encoding="utf-8") == ("old site")
    assert (published / "index.html").read_text(encoding="utf-8") == "new site"
    assert stat.S_IMODE(published.stat().st_mode) == 0o755
    assert stat.S_IMODE((published / "assets").stat().st_mode) == 0o755
    assert stat.S_IMODE((published / "index.html").stat().st_mode) == 0o644
    assert stat.S_IMODE((published / "assets" / "app.js").stat().st_mode) == 0o644
    assert not staging.exists()

    backup_path = swap.backup_path
    assert backup_path is not None
    rollback_published_swap(swap)
    assert (published / "index.html").read_text(encoding="utf-8") == "old site"
    assert not (published / "assets").exists()
    assert not backup_path.exists()

    staging.mkdir()
    (staging / "index.html").write_text("second new", encoding="utf-8")
    second_swap = replace_published_from_staging(
        staging_path=staging,
        published_path=published,
        published_root=published_root,
    )
    second_backup = second_swap.backup_path
    assert second_backup is not None
    commit_published_swap(second_swap)
    assert (published / "index.html").read_text(encoding="utf-8") == "second new"
    assert not second_backup.exists()
    assert not [
        entry.name for entry in published_root.iterdir() if entry.name.startswith(".")
    ]


def test_publish_storage_swap_error_restores_previous_snapshot(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A mid-swap error rolls back to the previous snapshot and leaves no temp."""
    published_root = tmp_path / "published"
    published = published_root / "session-1"
    staging = tmp_path / "staging" / "session-1"
    published.mkdir(parents=True)
    (published / "index.html").write_text("old site", encoding="utf-8")
    staging.mkdir(parents=True)
    (staging / "index.html").write_text("new site", encoding="utf-8")

    def _fail_chmod(_root: Path) -> None:
        raise OSError("simulated chmod failure")

    monkeypatch.setattr(
        "atoms_backend.services.publish_storage._make_world_readable",
        _fail_chmod,
    )
    with pytest.raises(PublishStorageError):
        replace_published_from_staging(
            staging_path=staging,
            published_path=published,
            published_root=published_root,
        )
    assert (published / "index.html").read_text(encoding="utf-8") == "old site"
    assert not [
        entry.name for entry in published_root.iterdir() if entry.name.startswith(".")
    ]


def test_publish_storage_verification_rules(tmp_path: Path) -> None:
    """Staged sites must be real directories with a regular index.html."""
    missing = tmp_path / "missing"
    with pytest.raises(PublishStorageError):
        verify_staged_site(missing)
    no_index = tmp_path / "no-index"
    no_index.mkdir()
    with pytest.raises(PublishStorageError):
        verify_staged_site(no_index)
    symlink_index = tmp_path / "symlink-index"
    symlink_index.mkdir()
    (symlink_index / "index.html").symlink_to(tmp_path / "outside")
    with pytest.raises(PublishStorageError):
        verify_staged_site(symlink_index)
    symlink_dir = tmp_path / "symlink-dir"
    symlink_dir.symlink_to(no_index)
    with pytest.raises(PublishStorageError):
        verify_staged_site(symlink_dir)
    good = tmp_path / "good"
    good.mkdir()
    (good / "index.html").write_text("ok", encoding="utf-8")
    verify_staged_site(good)
    cleanup_staging_path(good)
    assert not good.exists()


def test_worker_publish_client_parses_responses_and_errors() -> None:  # noqa: C901, PLR0915
    """The API worker client maps success, structured failure, and HTTP errors."""

    async def handler(request: Any) -> Any:  # noqa: C901, PLR0911
        import httpx

        if request.url.path == "/internal/worker/publish":
            body = json.loads(request.content)
            if body["session_id"] == "busy":
                return httpx.Response(
                    409,
                    json={"error": {"code": "publish_busy", "message": "busy"}},
                )
            if body["session_id"] == "reject":
                return httpx.Response(
                    400,
                    json={"error": {"code": "invalid_request", "message": "bad"}},
                )
            if body["session_id"] == "invalid-json":
                return httpx.Response(200, content=b"not-json")
            if body["session_id"] == "failed":
                return httpx.Response(
                    200,
                    json={
                        "outcome": "failed",
                        "code": "build_error",
                        "message": "Publish failed: build exited with code 1 "
                        "(see logs).",
                        "log_file": "publish-x.log",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "outcome": "succeeded",
                    "log_file": "publish-ok.log",
                },
            )
        if request.url.path.endswith("/finalize"):
            body = json.loads(request.content)
            if body["version"] == "20261218T000001Z":
                return httpx.Response(
                    500,
                    json={"error": {"code": "internal_error", "message": "x"}},
                )
            if body["version"] == "20261218T000002Z":
                return httpx.Response(
                    200,
                    json={
                        "outcome": "failed",
                        "code": "metadata_error",
                        "message": "Publish failed: publish metadata could not "
                        "be saved.",
                    },
                )
            return httpx.Response(200, json={"outcome": "ok"})
        if request.url.path.endswith("/restore"):
            body = json.loads(request.content)
            if body["version"] == "20261218T000001Z":
                return httpx.Response(
                    500,
                    json={"error": {"code": "internal_error", "message": "x"}},
                )
            return httpx.Response(200, json={"outcome": "ok", "restored": True})
        return httpx.Response(404, json={"error": {"code": "not_found"}})

    import httpx

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url="http://worker.test")

    def _meta(session_id: str, version: str = "20261218T000000Z") -> PublishMetadata:
        return PublishMetadata(
            session_id=session_id,
            published_url=f"https://atoms.treezh.com/p/{session_id}/",
            published_at="2026-12-18T00:00:00.000000Z",
            version=version,
        )

    async def _run() -> None:
        publish_client = WorkerPublishClient(
            base_url="http://worker.test",
            token=INTERNAL_TOKEN,
            http_client=client,
        )
        ok = await publish_client.build(_meta("ok"))
        assert ok.succeeded is True
        assert ok.log_file == "publish-ok.log"
        failed = await publish_client.build(_meta("failed"))
        assert failed.succeeded is False
        assert failed.code == "build_error"
        assert failed.message == (
            "Publish failed: build exited with code 1 (see logs)."
        )
        busy = await publish_client.build(_meta("busy"))
        assert busy.succeeded is False
        assert busy.code == "publish_busy"
        assert "busy" in (busy.message or "")
        reject = await publish_client.build(_meta("reject"))
        assert reject.code == "invalid_request"
        invalid = await publish_client.build(_meta("invalid-json"))
        assert invalid.succeeded is False
        assert "invalid response" in (invalid.message or "")
        final_ok = await publish_client.finalize(_meta("ok"))
        assert final_ok.succeeded is True
        final_http = await publish_client.finalize(
            _meta("ok", "20261218T000001Z"),
        )
        assert final_http.succeeded is False
        final_failed = await publish_client.finalize(
            _meta("ok", "20261218T000002Z"),
        )
        assert final_failed.succeeded is False
        assert "metadata" in (final_failed.message or "")
        restored = await publish_client.restore(_meta("ok"))
        assert restored.succeeded is True
        assert restored.restored is True
        restore_failed = await publish_client.restore(
            _meta("ok", "20261218T000001Z"),
        )
        assert restore_failed.succeeded is False
        await publish_client.cancel("ok")

    asyncio.run(_run())


def test_publish_cancel_during_persist_restores_previous_snapshot(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown cancellation during _persist_success rolls back swap and DB."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        published_root = isolated_data_dir / "published"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_asset = (published / "assets" / "app.js").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        coordinator = app.state.publish_coordinator
        entered = threading.Event()

        async def _gated_persist(*_args: Any, **_kwargs: Any) -> Any:
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(coordinator, "_persist_success", _gated_persist)
        _start_publish(client, sid)
        assert poll_until(entered.is_set, bool, timeout=5.0)
        assert (published / "index.html").read_text(encoding="utf-8") != old_index
        assert any(entry.name.startswith(".") for entry in published_root.iterdir())

    row = get_session_row(sid)
    assert row["status"] == "failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]
    assert row["published_url"] == first["published_url"]
    assert row["published_at"] == _parse_ts(first["published_at"])
    assert (published / "index.html").read_text(encoding="utf-8") == old_index
    assert (published / "assets" / "app.js").read_text(
        encoding="utf-8",
    ) == old_asset
    raw_publish, _ = _read_publish_json(workspace)
    assert raw_publish == old_raw_publish
    assert not [
        entry.name for entry in published_root.iterdir() if entry.name.startswith(".")
    ]
    assert not (isolated_data_dir / "staging" / sid).exists()
    assert len(fake.finalize_calls) == 2
    assert len(fake.restore_calls) == 1
    assert fake.restore_calls[0].session_id == sid
    assert sid in fake.cancel_calls


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (
            "finalize_timeout",
            "Publish failed: the publish metadata update timed out.",
        ),
        (
            "worker_unavailable",
            "Publish failed: the generation worker is unavailable.",
        ),
    ],
)
def test_publish_ambiguous_finalize_reconciles_publish_json(
    isolated_data_dir: Path,
    code: str,
    message: str,
) -> None:
    """Finalize timeout/transport failure restores previous publish.json."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        published_root = isolated_data_dir / "published"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(succeeded=False, code=code, message=message),
        )
        _start_publish(client, sid)
        failed = _wait_idle(client, sid, status="failed")
        assert failed["last_error"] == message
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish
        assert len(fake.restore_calls) == 1
        assert fake.restore_calls[0].session_id == sid
        assert fake.restore_calls[0].published_at != first["published_at"]
        assert not (isolated_data_dir / "staging" / sid).exists()
        assert not [
            entry.name
            for entry in published_root.iterdir()
            if entry.name.startswith(".")
        ]

        fake.set_finalize_outcome(sid, PublishBuildOutcome(succeeded=True))
        _start_publish(client, sid)
        recovered = _wait_idle(client, sid)
        assert recovered["status"] == "idle"
        assert recovered["last_error"] is None
        assert recovered["published_url"] == first["published_url"]
        assert (published / "index.html").read_text(
            encoding="utf-8",
        ) != old_index


def test_publish_cancel_during_finalize_reconciles_publish_json(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown cancellation during finalize restores publish.json and snapshot."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        published_root = isolated_data_dir / "published"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_block(sid)
        _start_publish(client, sid)
        assert fake.wait_finalize_started(sid, timeout=5.0)
        advanced_raw, _ = _read_publish_json(workspace)
        assert advanced_raw != old_raw_publish
        assert (published / "index.html").read_text(encoding="utf-8") != old_index

    row = get_session_row(sid)
    assert row["status"] == "failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]
    assert row["published_url"] == first["published_url"]
    assert row["published_at"] == _parse_ts(first["published_at"])
    assert (published / "index.html").read_text(encoding="utf-8") == old_index
    raw_publish, _ = _read_publish_json(workspace)
    assert raw_publish == old_raw_publish
    assert len(fake.restore_calls) == 1
    assert fake.restore_calls[0].session_id == sid
    assert sid in fake.cancel_calls
    assert not (isolated_data_dir / "staging" / sid).exists()
    assert not [
        entry.name for entry in published_root.iterdir() if entry.name.startswith(".")
    ]


def test_publish_cancel_during_restore_completes_publish_json_restore(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown cancellation during restore still completes publish.json restore."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        published_root = isolated_data_dir / "published"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            ),
        )
        fake.set_restore_block(sid)
        coordinator = app.state.publish_coordinator
        wait_called = threading.Event()
        original_wait = coordinator._wait_task_after_cancel  # noqa: SLF001

        async def _marked_wait(task: Any) -> None:
            wait_called.set()
            await original_wait(task)

        monkeypatch.setattr(
            coordinator,
            "_wait_task_after_cancel",
            _marked_wait,
        )
        _start_publish(client, sid)
        assert fake.wait_restore_started(sid, timeout=5.0)
        advanced_raw, _ = _read_publish_json(workspace)
        assert advanced_raw != old_raw_publish

        def _release_after_cancel() -> None:
            assert wait_called.wait(timeout=5.0)
            fake.release_restore(sid)

        release_thread = threading.Thread(target=_release_after_cancel, daemon=True)
        release_thread.start()
        # Exiting TestClient triggers lifespan shutdown cancellation while the
        # restore call is still in flight; the helper thread releases restore
        # only after the cancellation/shield wait path is observed.

    release_thread.join(timeout=5.0)
    assert not release_thread.is_alive()
    assert wait_called.is_set()
    row = get_session_row(sid)
    assert row["status"] == "failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]
    assert row["published_url"] == first["published_url"]
    assert row["published_at"] == _parse_ts(first["published_at"])
    assert (published / "index.html").read_text(encoding="utf-8") == old_index
    raw_publish, _ = _read_publish_json(workspace)
    assert raw_publish == old_raw_publish
    assert len(fake.restore_calls) == 1
    assert fake.restore_calls[0].session_id == sid
    assert sid in fake.cancel_calls
    assert not (isolated_data_dir / "staging" / sid).exists()
    assert not [
        entry.name for entry in published_root.iterdir() if entry.name.startswith(".")
    ]


def test_publish_cancel_during_failure_persist_restores_previous_publication(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown cancellation during post-finalize failure DB write rolls back."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        published_root = isolated_data_dir / "published"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            ),
        )
        coordinator = app.state.publish_coordinator
        entered = threading.Event()

        async def _gated_persist_failure(*_args: Any, **_kwargs: Any) -> Any:
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(
            coordinator,
            "_persist_failure",
            _gated_persist_failure,
        )
        _start_publish(client, sid)
        assert poll_until(entered.is_set, bool, timeout=5.0)
        mid = get_session(client, sid)
        assert mid["status"] == "publishing"
        assert mid["published_url"] == first["published_url"]
        assert mid["published_at"] == first["published_at"]
        assert (published / "index.html").read_text(encoding="utf-8") == old_index

    row = get_session_row(sid)
    assert row["status"] == "failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]
    assert row["published_url"] == first["published_url"]
    assert row["published_at"] == _parse_ts(first["published_at"])
    assert (published / "index.html").read_text(encoding="utf-8") == old_index
    raw_publish, _ = _read_publish_json(workspace)
    assert raw_publish == old_raw_publish
    assert len(fake.restore_calls) == 1
    assert sid in fake.cancel_calls
    assert not (isolated_data_dir / "staging" / sid).exists()
    assert not [
        entry.name for entry in published_root.iterdir() if entry.name.startswith(".")
    ]


def test_publish_restore_retries_then_recovers(
    isolated_data_dir: Path,
) -> None:
    """Restore timeout/failure retries boundedly before succeeding."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            ),
        )
        failure = PublishBuildOutcome(
            succeeded=False,
            code="restore_timeout",
            message="Publish failed: the publish metadata restore timed out.",
        )
        fake.queue_restore_outcomes(failure, failure)
        _start_publish(client, sid)
        failed = _wait_idle(client, sid, status="failed")
        assert failed["last_error"] == (
            "Publish failed: the publish metadata update timed out."
        )
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        assert len(fake.restore_calls) == 3
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish


def test_publish_restore_double_failure_residual_is_honest(
    isolated_data_dir: Path,
) -> None:
    """If restore itself keeps failing, publish.json can stay ahead (documented)."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, old_publish = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            ),
        )
        failure = PublishBuildOutcome(
            succeeded=False,
            code="restore_timeout",
            message="Publish failed: the publish metadata restore timed out.",
        )
        fake.queue_restore_outcomes(failure, failure, failure)
        _start_publish(client, sid)
        failed = _wait_idle(client, sid, status="failed")
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        assert len(fake.restore_calls) == 3
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, publish_meta = _read_publish_json(workspace)
        assert raw_publish != old_raw_publish
        failed_attempt = fake.build_calls[-1]
        assert publish_meta["published_at"] == failed_attempt.published_at
        assert publish_meta["version"] == failed_attempt.version
        assert old_publish["published_at"] == first["published_at"]

        fake.set_finalize_outcome(sid, PublishBuildOutcome(succeeded=True))
        _start_publish(client, sid)
        recovered = _wait_idle(client, sid)
        assert recovered["status"] == "idle"
        _raw_new, new_publish = _read_publish_json(workspace)
        assert new_publish["published_at"] == recovered["published_at"]


def test_publish_keeps_session_publishing_until_finalize_succeeds(
    isolated_data_dir: Path,
) -> None:
    """DB never exposes idle/new publication fields before finalize succeeds."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        fake.set_finalize_block(sid)
        _start_publish(client, sid)
        assert fake.wait_finalize_started(sid, timeout=5.0)
        mid = get_session(client, sid)
        assert mid["status"] == "publishing"
        assert mid["published_url"] == first["published_url"]
        assert mid["published_at"] == first["published_at"]
        assert mid["last_error"] is None
        mid_row = get_session_row(sid)
        assert mid_row["status"] == "publishing"
        assert mid_row["published_url"] == first["published_url"]
        assert mid_row["published_at"] == _parse_ts(first["published_at"])
        assert mid_row["last_error"] is None
        fake.release_finalize(sid)
        final = _wait_idle(client, sid)
        assert final["status"] == "idle"
        assert final["last_error"] is None
        assert final["published_at"] != first["published_at"]
        assert final["published_url"] == first["published_url"]
        _raw, meta = _read_publish_json(workspace)
        assert meta["published_at"] == final["published_at"]


def test_publish_committed_then_raised_persist_failure_restores_previous(  # noqa: PLR0915
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A landed success commit plus lost ack still fails with previous fields."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        published_root = isolated_data_dir / "published"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        coordinator = app.state.publish_coordinator
        original_persist_success = coordinator._persist_success  # noqa: SLF001

        async def _commit_then_raise(
            session_id: str,
            metadata: PublishMetadata,
        ) -> dict[str, Any]:
            await original_persist_success(session_id, metadata)
            raise RuntimeError("simulated lost commit acknowledgement")

        monkeypatch.setattr(
            coordinator,
            "_persist_success",
            _commit_then_raise,
        )
        stack, sockets = _open_sockets(client, [sid, sid])
        try:
            ws_a, ws_b = sockets
            _start_publish(client, sid)
            start_a = recv_until(ws_a, lambda frame: frame.get("type") == "session")
            start_b = recv_until(ws_b, lambda frame: frame.get("type") == "session")
            assert [frame["type"] for frame in start_a] == ["status", "session"]
            assert [frame["type"] for frame in start_b] == ["status", "session"]
            failure_a = recv_status(ws_a, "failed")
            failure_b = recv_status(ws_b, "failed")
            assert failure_a == failure_b
            assert [frame["type"] for frame in failure_a] == ["session", "status"]
            failure_session = failure_a[0]["session"]
            assert failure_session["status"] == "failed"
            assert failure_session["last_error"] == (
                "Publish failed: the publish result could not be saved."
            )
            assert failure_session["published_url"] == first["published_url"]
            assert failure_session["published_at"] == first["published_at"]
            assert failure_a[1] == {
                "type": "status",
                "session_id": sid,
                "status": "failed",
            }
        finally:
            stack.close()
        stored = get_session(client, sid)
        assert stored["status"] == "failed"
        assert stored["last_error"] == (
            "Publish failed: the publish result could not be saved."
        )
        assert stored["published_url"] == first["published_url"]
        assert stored["published_at"] == first["published_at"]
        row = get_session_row(sid)
        assert row["status"] == "failed"
        assert row["published_url"] == first["published_url"]
        assert row["published_at"] == _parse_ts(first["published_at"])
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish
        assert len(fake.restore_calls) == 1
        assert not (isolated_data_dir / "staging" / sid).exists()
        assert not [
            entry.name
            for entry in published_root.iterdir()
            if entry.name.startswith(".")
        ]


def test_publish_cancel_after_landed_success_commit_restores_previous_fields(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Cancellation after a landed success commit restores previous fields."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        coordinator = app.state.publish_coordinator
        original_persist_success = coordinator._persist_success  # noqa: SLF001

        async def _commit_then_cancel(
            session_id: str,
            metadata: PublishMetadata,
        ) -> dict[str, Any]:
            await original_persist_success(session_id, metadata)
            raise asyncio.CancelledError

        monkeypatch.setattr(
            coordinator,
            "_persist_success",
            _commit_then_cancel,
        )
        _start_publish(client, sid)
        failed = _wait_idle(client, sid, status="failed")
        assert failed["last_error"] == "Publish failed: the publish was cancelled."
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        row = get_session_row(sid)
        assert row["status"] == "failed"
        assert row["published_url"] == first["published_url"]
        assert row["published_at"] == _parse_ts(first["published_at"])
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish
        assert len(fake.restore_calls) == 1
        assert not (isolated_data_dir / "staging" / sid).exists()


def test_publish_failure_persist_commit_landed_ack_loss_keeps_previous_fields(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A landed failure-persist commit plus lost ack stays failed/previous."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            ),
        )
        coordinator = app.state.publish_coordinator
        original_persist_failure = coordinator._persist_failure  # noqa: SLF001
        calls = {"count": 0}

        async def _commit_then_lose_ack(
            session_id: str,
            message: str,
            previous: Any,
        ) -> Any:
            calls["count"] += 1
            if calls["count"] == 1:
                await original_persist_failure(session_id, message, previous)
                raise RuntimeError("simulated lost failure commit acknowledgement")
            raise RuntimeError("simulated subsequent DB outage")

        monkeypatch.setattr(
            coordinator,
            "_persist_failure",
            _commit_then_lose_ack,
        )
        _start_publish(client, sid)
        assert poll_until(lambda: calls["count"] >= 3, bool, timeout=5.0)
        failed = _wait_idle(client, sid, status="failed")
        assert failed["last_error"] == (
            "Publish failed: the publish metadata update timed out."
        )
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        assert calls["count"] == 3
        row = get_session_row(sid)
        assert row["status"] == "failed"
        assert row["published_url"] == first["published_url"]
        assert row["published_at"] == _parse_ts(first["published_at"])
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish
        assert len(fake.restore_calls) == 1
        assert not (isolated_data_dir / "staging" / sid).exists()


def test_publish_failed_finalize_db_outage_remains_reconcilable(  # noqa: PLR0915
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """DB outage during failure persistence leaves publishing + previous fields."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        published_root = isolated_data_dir / "published"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            ),
        )
        coordinator = app.state.publish_coordinator
        attempts = {"count": 0}

        async def _always_fail(*_args: Any, **_kwargs: Any) -> Any:
            attempts["count"] += 1
            raise RuntimeError("simulated prolonged DB outage")

        monkeypatch.setattr(coordinator, "_persist_failure", _always_fail)
        stack, sockets = _open_sockets(client, [sid])
        try:
            ws = sockets[0]
            _start_publish(client, sid)
            start = recv_until(ws, lambda frame: frame.get("type") == "session")
            assert [frame["type"] for frame in start] == ["status", "session"]
            failure = recv_until(
                ws,
                lambda frame: (
                    frame.get("type") == "status" and frame.get("status") == "failed"
                ),
            )
            assert failure == [
                {
                    "type": "status",
                    "session_id": sid,
                    "status": "failed",
                },
            ]
            assert attempts["count"] == 3
            mid = get_session(client, sid)
            assert mid["status"] == "publishing"
            assert mid["published_url"] == first["published_url"]
            assert mid["published_at"] == first["published_at"]
            assert mid["last_error"] is None
            assert (published / "index.html").read_text(
                encoding="utf-8",
            ) == old_index
            raw_publish, _ = _read_publish_json(workspace)
            assert raw_publish == old_raw_publish
            assert not (isolated_data_dir / "staging" / sid).exists()
            assert not [
                entry.name
                for entry in published_root.iterdir()
                if entry.name.startswith(".")
            ]
        finally:
            stack.close()

    row = get_session_row(sid)
    assert row["status"] == "failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]
    assert row["published_url"] == first["published_url"]
    assert row["published_at"] == _parse_ts(first["published_at"])
    assert (published / "index.html").read_text(encoding="utf-8") == old_index
    raw_publish, _ = _read_publish_json(workspace)
    assert raw_publish == old_raw_publish

    restarted_app, _restarted_fake = _make_publish_client_app()
    with authenticated_test_client(restarted_app) as restarted:
        stored = get_session(restarted, sid)
        assert stored["status"] == "failed"
        assert stored["published_url"] == first["published_url"]
        assert stored["published_at"] == first["published_at"]


def test_publish_failure_persist_exception_backstop_retains_previous_fields(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A non-cancellation failure-persistence error falls back with old fields."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        published_root = isolated_data_dir / "published"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            ),
        )
        coordinator = app.state.publish_coordinator
        original_retry = coordinator._persist_failure_with_retry  # noqa: SLF001
        calls = {"count": 0}

        async def _flaky_retry(*args: Any, **kwargs: Any) -> Any:
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("simulated failure persistence exception")
            return await original_retry(*args, **kwargs)

        monkeypatch.setattr(
            coordinator,
            "_persist_failure_with_retry",
            _flaky_retry,
        )
        stack, sockets = _open_sockets(client, [sid])
        try:
            ws = sockets[0]
            _start_publish(client, sid)
            start = recv_until(ws, lambda frame: frame.get("type") == "session")
            assert [frame["type"] for frame in start] == ["status", "session"]
            failure = recv_status(ws, "failed")
            assert [frame["type"] for frame in failure] == ["session", "status"]
            session_frame = failure[0]["session"]
            assert session_frame["status"] == "failed"
            assert session_frame["last_error"] == (
                "Publish failed: an unexpected error occurred."
            )
            assert session_frame["published_url"] == first["published_url"]
            assert session_frame["published_at"] == first["published_at"]
            assert failure[1] == {
                "type": "status",
                "session_id": sid,
                "status": "failed",
            }
            assert calls["count"] == 2
        finally:
            stack.close()
        stored = get_session(client, sid)
        assert stored["status"] == "failed"
        assert stored["last_error"] == ("Publish failed: an unexpected error occurred.")
        assert stored["published_url"] == first["published_url"]
        assert stored["published_at"] == first["published_at"]
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish
        assert not (isolated_data_dir / "staging" / sid).exists()
        assert not [
            entry.name
            for entry in published_root.iterdir()
            if entry.name.startswith(".")
        ]


def test_publish_failure_cleanup_exception_still_persists_and_broadcasts(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A cleanup exception during failure handling does not skip failed persist."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            ),
        )
        coordinator = app.state.publish_coordinator
        original_cleanup = coordinator._cleanup_staging_async  # noqa: SLF001
        calls = {"count": 0}

        async def _flaky_cleanup(session_id: str) -> None:
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("simulated cleanup exception")
            await original_cleanup(session_id)

        monkeypatch.setattr(
            coordinator,
            "_cleanup_staging_async",
            _flaky_cleanup,
        )
        stack, sockets = _open_sockets(client, [sid])
        try:
            ws = sockets[0]
            _start_publish(client, sid)
            start = recv_until(ws, lambda frame: frame.get("type") == "session")
            assert [frame["type"] for frame in start] == ["status", "session"]
            failure = recv_status(ws, "failed")
            assert [frame["type"] for frame in failure] == ["session", "status"]
            session_frame = failure[0]["session"]
            assert session_frame["status"] == "failed"
            assert session_frame["last_error"] == (
                "Publish failed: the publish metadata update timed out."
            )
            assert session_frame["published_url"] == first["published_url"]
            assert session_frame["published_at"] == first["published_at"]
            assert calls["count"] == 1
        finally:
            stack.close()
        stored = get_session(client, sid)
        assert stored["status"] == "failed"
        assert stored["published_url"] == first["published_url"]
        assert stored["published_at"] == first["published_at"]
        assert (published / "index.html").read_text(encoding="utf-8") == old_index
        raw_publish, _ = _read_publish_json(workspace)
        assert raw_publish == old_raw_publish


def test_publish_restore_cancel_wait_timeout_documented_residual(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Bounded cancel wait can time out on an unresponsive restore (residual)."""
    app, fake = _make_publish_app()
    monkeypatch.setattr(
        "atoms_backend.services.publish.RESTORE_CANCEL_WAIT_SECONDS",
        0.1,
    )
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published = isolated_data_dir / "published" / sid
        published_root = isolated_data_dir / "published"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        fake.set_finalize_outcome(
            sid,
            PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            ),
        )
        fake.set_restore_block(sid)
        with caplog.at_level("ERROR", logger="atoms_backend.services.publish"):
            _start_publish(client, sid)
            assert fake.wait_restore_started(sid, timeout=5.0)

    row = get_session_row(sid)
    assert row["status"] == "failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]
    assert row["published_url"] == first["published_url"]
    assert row["published_at"] == _parse_ts(first["published_at"])
    assert (published / "index.html").read_text(encoding="utf-8") == old_index
    raw_publish, publish_meta = _read_publish_json(workspace)
    assert raw_publish != old_raw_publish
    failed_attempt = fake.build_calls[-1]
    assert publish_meta["published_at"] == failed_attempt.published_at
    assert len(fake.restore_calls) == 1
    assert not (isolated_data_dir / "staging" / sid).exists()
    assert not [
        entry.name for entry in published_root.iterdir() if entry.name.startswith(".")
    ]
    assert "Timed out waiting for publish metadata restore after cancel" in caplog.text


def test_publish_failure_db_outage_retries_then_reconciles(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A prolonged DB outage during failure persistence retries boundedly."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        coordinator = app.state.publish_coordinator
        attempts = {"count": 0}
        original_persist_failure = coordinator._persist_failure  # noqa: SLF001

        async def _always_fail(*_args: Any, **_kwargs: Any) -> Any:
            attempts["count"] += 1
            raise RuntimeError("simulated prolonged DB outage")

        monkeypatch.setattr(coordinator, "_persist_failure", _always_fail)
        stack, sockets = _open_sockets(client, [sid])
        try:
            ws = sockets[0]
            fake.set_build_outcome(
                sid,
                PublishBuildOutcome(
                    succeeded=False,
                    code="build_error",
                    message="Publish failed: build exited with code 7 (see logs).",
                ),
            )
            _start_publish(client, sid)
            start = recv_until(ws, lambda frame: frame.get("type") == "session")
            assert [frame["type"] for frame in start] == ["status", "session"]
            failure = recv_until(
                ws,
                lambda frame: (
                    frame.get("type") == "status" and frame.get("status") == "failed"
                ),
            )
            assert failure == [
                {
                    "type": "status",
                    "session_id": sid,
                    "status": "failed",
                },
            ]
            assert attempts["count"] == 3
            assert get_session(client, sid)["status"] == "publishing"
            assert coordinator._active_job is None  # noqa: SLF001

            monkeypatch.setattr(
                coordinator,
                "_persist_failure",
                original_persist_failure,
            )
            other = create_ws_session(client)
            _start_publish(client, other["id"])
            other_done = _wait_idle(client, other["id"])
            assert other_done["status"] == "idle"
        finally:
            stack.close()

    row = get_session_row(sid)
    assert row["status"] == "failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]


async def test_simultaneous_turn_then_publish_rejects_publish(
    monkeypatch: MonkeyPatch,
) -> None:
    """A concurrent turn admission blocks publish with turn_in_progress."""
    await prepare_test_database_async()
    app = get_app()
    fake_engine = FakeEngine()
    fake_publish = FakePublishClient(app.state.workspace_service)
    app.state.turn_engine = fake_engine
    app.state.publish_client = fake_publish
    async with lifespan_setup(app):  # noqa: SIM117
        async with authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client:
            session = (await client.post("/api/sessions", json={})).json()
            sid = session["id"]
            coordinator = app.state.turn_coordinator
            original_broadcast = coordinator._broadcast_accept  # noqa: SLF001
            entered = asyncio.Event()
            release = asyncio.Event()

            async def _gated_accept(*args: Any, **kwargs: Any) -> Any:
                entered.set()
                await release.wait()
                return await original_broadcast(*args, **kwargs)

            monkeypatch.setattr(
                coordinator,
                "_broadcast_accept",
                _gated_accept,
            )
            turn_task = asyncio.create_task(
                coordinator.handle_user_message(sid, "gate-race", None),
            )
            await asyncio.wait_for(entered.wait(), timeout=5.0)
            publish_task = asyncio.create_task(
                client.post(f"/api/sessions/{sid}/publish"),
            )
            await asyncio.sleep(0.05)
            release.set()
            assert await turn_task is None
            publish_response = await publish_task
            assert publish_response.status_code == 409
            assert publish_response.json()["error"]["code"] == "turn_in_progress"
            row = await get_session_row_async(sid)
            assert row["status"] == "generating"
            assert fake_publish.build_calls == []
            assert await asyncio.to_thread(
                fake_engine.wait_started,
                "gate-race",
                5.0,
            )
            fake_engine.release("gate-race")
            for _ in range(200):
                row = await get_session_row_async(sid)
                if row["status"] == "awaiting_plan":
                    break
                await asyncio.sleep(0.02)
            assert row["status"] == "awaiting_plan"


async def test_simultaneous_publish_then_turn_rejects_turn(
    monkeypatch: MonkeyPatch,
) -> None:
    """A concurrent publish admission rejects a turn with publish_in_progress."""
    await prepare_test_database_async()
    app = get_app()
    fake_engine = FakeEngine()
    fake_publish = FakePublishClient(app.state.workspace_service)
    app.state.turn_engine = fake_engine
    app.state.publish_client = fake_publish
    async with lifespan_setup(app):  # noqa: SIM117
        async with authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client:
            session = (await client.post("/api/sessions", json={})).json()
            sid = session["id"]
            coordinator = app.state.turn_coordinator
            publish_coordinator = app.state.publish_coordinator
            fake_publish.set_block(sid)
            original_start = publish_coordinator._broadcast_start  # noqa: SLF001
            entered = asyncio.Event()
            release = asyncio.Event()

            async def _gated_start(*args: Any, **kwargs: Any) -> Any:
                entered.set()
                await release.wait()
                return await original_start(*args, **kwargs)

            monkeypatch.setattr(
                publish_coordinator,
                "_broadcast_start",
                _gated_start,
            )
            publish_task = asyncio.create_task(
                client.post(f"/api/sessions/{sid}/publish"),
            )
            await asyncio.wait_for(entered.wait(), timeout=5.0)
            turn_task = asyncio.create_task(
                coordinator.handle_user_message(sid, "hello", None),
            )
            await asyncio.sleep(0.05)
            release.set()
            publish_response = await publish_task
            assert publish_response.status_code == 202
            assert publish_response.json()["status"] == "publishing"
            rejection = await turn_task
            assert rejection == (
                "publish_in_progress",
                "A publish is in progress for this session.",
            )
            messages = (await client.get(f"/api/sessions/{sid}/messages")).json()
            assert messages["messages"] == []
            assert fake_engine.run_requests == []
            assert await asyncio.to_thread(fake_publish.wait_started, sid, 5.0)
            fake_publish.release(sid)
            final: dict[str, Any] = {}
            for _ in range(200):
                final = (await client.get(f"/api/sessions/{sid}")).json()
                if final["status"] == "idle":
                    break
                await asyncio.sleep(0.02)
            assert final["status"] == "idle"
            assert final["published_url"] == (f"https://atoms.treezh.com/p/{sid}/")
            assert len(fake_publish.build_calls) == 1
