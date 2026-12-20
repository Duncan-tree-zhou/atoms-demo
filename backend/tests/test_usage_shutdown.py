"""Lifespan shutdown tests for best-effort usage persistence tasks."""

import asyncio
import gc
import threading
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch

import atoms_backend.services.usage as usage_module
import atoms_backend.web.lifespan as lifespan_module
from atoms_backend.services import publish as publish_module
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import authenticated_test_client
from tests.feature_helpers import make_feature_app
from tests.test_publish import (
    _make_publish_app,
    _parse_ts,
    _read_publish_json,
    _start_publish,
    _wait_idle,
    _workspace,
)
from tests.ws_helpers import create_ws_session, get_session_row, poll_until


@pytest.mark.anyio
async def test_lifespan_drains_pending_usage_task_before_db_dispose(
    monkeypatch: MonkeyPatch,
) -> None:
    """Pending usage write tasks finish before the DB engine is disposed."""
    app, _publish = await make_feature_app()
    lifespan = lifespan_setup(app)
    await lifespan.__aenter__()
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def pending_usage_write() -> None:
        started.set()
        await release.wait()
        finished.set()

    task = asyncio.create_task(pending_usage_write())
    app.state.usage_tasks = {task}
    drain_entered = asyncio.Event()
    original_drain = usage_module.drain_usage_tasks

    async def observed_drain(target_app: object) -> None:
        assert target_app is app
        drain_entered.set()
        await original_drain(target_app)

    monkeypatch.setattr(lifespan_module, "drain_usage_tasks", observed_drain)
    disposed = asyncio.Event()
    engine = app.state.db_engine
    original_dispose = type(engine).dispose

    async def observed_dispose(
        engine_self: object,
        *args: object,
        **kwargs: object,
    ) -> None:
        assert engine_self is engine
        assert finished.is_set(), "usage task must finish before DB disposal"
        disposed.set()
        await original_dispose(engine_self, *args, **kwargs)

    monkeypatch.setattr(type(engine), "dispose", observed_dispose)
    await started.wait()
    exit_task = asyncio.create_task(lifespan.__aexit__(None, None, None))
    try:
        await asyncio.wait_for(drain_entered.wait(), timeout=5.0)
        assert not exit_task.done()
        assert not finished.is_set()
        release.set()
        await asyncio.wait_for(exit_task, timeout=5.0)
    finally:
        release.set()
        if not exit_task.done():
            await exit_task
    assert finished.is_set()
    assert task.done()
    assert not task.cancelled()
    assert disposed.is_set()


@pytest.mark.anyio
async def test_lifespan_cancels_stuck_usage_tasks_within_bound_and_safe(
    monkeypatch: MonkeyPatch,
) -> None:
    """Stuck usage tasks are cancelled within the bounded shutdown window."""
    monkeypatch.setattr(
        usage_module,
        "USAGE_SHUTDOWN_DRAIN_TIMEOUT_SECONDS",
        0.05,
    )
    monkeypatch.setattr(
        usage_module,
        "USAGE_SHUTDOWN_CANCEL_GRACE_SECONDS",
        0.5,
    )
    app, _publish = await make_feature_app()
    lifespan = lifespan_setup(app)
    await lifespan.__aenter__()

    async def stuck_usage_write() -> None:
        await asyncio.Event().wait()

    async def failing_usage_write() -> None:
        raise RuntimeError("usage task failure")

    stuck = asyncio.create_task(stuck_usage_write())
    failing = asyncio.create_task(failing_usage_write())
    app.state.usage_tasks = {stuck, failing}
    await asyncio.wait_for(lifespan.__aexit__(None, None, None), timeout=2.0)

    assert stuck.done()
    assert stuck.cancelled()
    assert failing.done()
    gc.collect()


def test_publish_cancel_during_alias_sync_rolls_back_swap_and_fields(  # noqa: PLR0915
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown cancellation during alias sync restores snapshot/fields/aliases."""
    app, fake = _make_publish_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = _workspace(isolated_data_dir, sid)
        configured = client.put(
            f"/api/sessions/{sid}/config",
            json={"route_names": ["shop"]},
        )
        assert configured.status_code == 200
        _start_publish(client, sid)
        first = _wait_idle(client, sid)
        published_root = isolated_data_dir / "published"
        published = published_root / sid
        alias = published_root / "shop"
        old_index = (published / "index.html").read_text(encoding="utf-8")
        old_asset = (published / "assets" / "app.js").read_text(encoding="utf-8")
        old_raw_publish, _ = _read_publish_json(workspace)
        assert alias.is_symlink()
        assert alias.readlink().as_posix() == sid

        sync_started = threading.Event()
        release_sync = threading.Event()
        sync_calls = {"count": 0}
        original_sync = publish_module.sync_alias_mappings

        def _gated_sync(*args: Any, **kwargs: Any) -> Any:
            sync_calls["count"] += 1
            if sync_calls["count"] == 1:
                sync_started.set()
                assert release_sync.wait(timeout=10.0)
            return original_sync(*args, **kwargs)

        monkeypatch.setattr(publish_module, "sync_alias_mappings", _gated_sync)
        cancel_wait_entered = threading.Event()
        original_wait = publish_module.await_task_cancellation_safe

        async def _marked_wait(task: Any, **kwargs: Any) -> Any:
            cancel_wait_entered.set()
            return await original_wait(task, **kwargs)

        monkeypatch.setattr(
            publish_module,
            "await_task_cancellation_safe",
            _marked_wait,
        )
        _start_publish(client, sid)
        assert poll_until(sync_started.is_set, bool, timeout=5.0)
        assert (published / "index.html").read_text(encoding="utf-8") != old_index
        assert any(entry.name.startswith(".") for entry in published_root.iterdir())

        def _release_after_cancel() -> None:
            assert cancel_wait_entered.wait(timeout=5.0)
            release_sync.set()

        release_thread = threading.Thread(
            target=_release_after_cancel,
            daemon=True,
        )
        release_thread.start()
        # Exiting TestClient triggers lifespan shutdown cancellation while
        # sync_alias_mappings is gated; the helper releases it only after the
        # publish cancellation cleanup wait path is observed.

    release_thread.join(timeout=5.0)
    assert not release_thread.is_alive()
    assert cancel_wait_entered.is_set()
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
    assert len(fake.finalize_calls) == 1
    assert sid in fake.cancel_calls
    assert alias.is_symlink()
    assert alias.readlink().as_posix() == sid
    assert (alias / "index.html").read_text(encoding="utf-8") == old_index
    assert not [
        entry.name for entry in published_root.iterdir() if entry.name.startswith(".")
    ]
    assert not (isolated_data_dir / "staging" / sid).exists()
