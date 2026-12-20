"""Deterministic alias cleanup/config race and rollback identity tests."""

import asyncio
import threading
from pathlib import Path
from typing import Any, Self

import pytest
from httpx import AsyncClient
from pytest import MonkeyPatch

import atoms_backend.services.published_aliases as aliases_module
import atoms_backend.web.api.sessions.config as config_api
from atoms_backend.services import deletion_storage
from atoms_backend.services.published_aliases import (
    remove_alias_mappings,
    rollback_alias_sync,
    sync_alias_mappings,
)
from tests.feature_helpers import feature_client, poll_until_async
from tests.test_alias_serving import (
    _create_session,
    _publish_wait,
    _set_config,
    _static_get,
)


async def _wait_thread_event(event: threading.Event, timeout: float = 10.0) -> None:
    """Wait for a threading.Event without blocking the asyncio loop."""
    assert await asyncio.to_thread(event.wait, timeout), "expected thread event"


async def _session_ready(client: AsyncClient, session_id: str) -> bool:
    response = await client.get(f"/api/sessions/{session_id}")
    return bool(
        response.status_code == 200 and response.json()["status"] == "delete_ready",
    )


def _make_published_root(tmp_path: Path) -> Path:
    root = tmp_path / "published"
    root.mkdir()
    root.chmod(0o755)
    return root


class _TrackingRLock:
    """RLock wrapper that signals when another thread contends on the lock."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.contended = threading.Event()

    def __enter__(self) -> Self:
        if not self._lock.acquire(blocking=False):
            self.contended.set()
            self._lock.acquire()
        return self

    def __exit__(self, *_args: object) -> None:
        self._lock.release()


@pytest.mark.anyio
async def test_cleanup_scan_paused_then_claim_keeps_claimer_alias(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Cleanup scan paused -> B claim -> cleanup resumes -> B alias remains."""
    async with feature_client() as (_app, client, _publish):
        session_a = await _create_session(client, "A")
        session_b = await _create_session(client, "B")
        await _publish_wait(client, session_a)
        await _publish_wait(client, session_b)
        root = isolated_data_dir / "published"
        ghost = root / "ghost-old"
        ghost.symlink_to(session_a, target_is_directory=True)

        a_scanned = threading.Event()
        release_a = threading.Event()
        original_collect = aliases_module._collect_alias_removal_candidates  # noqa: SLF001

        def _paused_collect(*args: Any, **kwargs: Any) -> list[Path]:
            result = original_collect(*args, **kwargs)
            if not a_scanned.is_set():
                a_scanned.set()
                assert release_a.wait(10.0)
            return result

        monkeypatch.setattr(
            aliases_module,
            "_collect_alias_removal_candidates",
            _paused_collect,
        )
        b_sync_started = threading.Event()
        original_sync = config_api.sync_alias_mappings

        def _observed_sync(*args: Any, **kwargs: Any) -> Any:
            if len(args) >= 2 and str(args[1]) == session_b:
                b_sync_started.set()
            return original_sync(*args, **kwargs)

        monkeypatch.setattr(config_api, "sync_alias_mappings", _observed_sync)

        delete_response = await client.post(f"/api/sessions/{session_a}/delete")
        assert delete_response.status_code == 202
        await _wait_thread_event(a_scanned)
        assert ghost.is_symlink()
        assert ghost.readlink().as_posix() == session_a

        claim_task = asyncio.create_task(
            _set_config(client, session_b, ["ghost-old"]),
        )
        await _wait_thread_event(b_sync_started)
        assert not claim_task.done()
        release_a.set()
        claim = await claim_task
        assert claim.status_code == 200
        assert claim.json()["route_names"] == ["ghost-old"]
        await poll_until_async(lambda: _session_ready(client, session_a))

        assert ghost.is_symlink()
        assert ghost.readlink().as_posix() == session_b
        assert (await client.get(f"/api/sessions/{session_b}/config")).json()[
            "route_names"
        ] == ["ghost-old"]
        html_b = (root / session_b / "index.html").read_bytes()
        assert _static_get(root, "/p/ghost-old/") == (200, html_b)


@pytest.mark.anyio
async def test_claim_plan_paused_then_cleanup_keeps_claimer_alias(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """B claim plan paused -> A cleanup runs -> B still succeeds/preserves."""
    async with feature_client() as (_app, client, _publish):
        session_a = await _create_session(client, "A")
        session_b = await _create_session(client, "B")
        await _publish_wait(client, session_a)
        await _publish_wait(client, session_b)
        root = isolated_data_dir / "published"
        ghost = root / "ghost-old"
        ghost.symlink_to(session_a, target_is_directory=True)

        b_planned = threading.Event()
        release_b = threading.Event()
        original_plan = aliases_module._plan_alias_changes  # noqa: SLF001

        def _paused_plan(
            published_root: Path,
            canonical: str,
            names: list[str],
        ) -> Any:
            plan = original_plan(published_root, canonical, names)
            if (
                canonical == session_b
                and "ghost-old" in names
                and not b_planned.is_set()
            ):
                b_planned.set()
                assert release_b.wait(10.0)
            return plan

        monkeypatch.setattr(aliases_module, "_plan_alias_changes", _paused_plan)
        tracking_lock = _TrackingRLock()
        monkeypatch.setattr(
            aliases_module,
            "_ALIAS_MUTATION_LOCK",
            tracking_lock,
        )
        a_cleanup_finished = threading.Event()
        original_remove = deletion_storage.remove_published_site

        def _observed_remove(*args: Any, **kwargs: Any) -> None:
            is_session_a = len(args) >= 2 and str(args[1]) == session_a
            try:
                return original_remove(*args, **kwargs)  # type: ignore[no-any-return]
            finally:
                if is_session_a:
                    a_cleanup_finished.set()

        monkeypatch.setattr(
            deletion_storage,
            "remove_published_site",
            _observed_remove,
        )
        claim_task = asyncio.create_task(
            _set_config(client, session_b, ["ghost-old"]),
        )
        await _wait_thread_event(b_planned)
        assert ghost.readlink().as_posix() == session_a

        delete_response = await client.post(f"/api/sessions/{session_a}/delete")
        assert delete_response.status_code == 202
        cleanup_blocked = await asyncio.to_thread(
            tracking_lock.contended.wait,
            5.0,
        )
        cleanup_finished_while_held = a_cleanup_finished.is_set()
        release_b.set()
        claim = await claim_task
        assert cleanup_blocked, "A cleanup must block on the alias mutation lock"
        assert not cleanup_finished_while_held
        assert claim.status_code == 200
        assert claim.json()["route_names"] == ["ghost-old"]
        await poll_until_async(lambda: _session_ready(client, session_a))

        assert ghost.is_symlink()
        assert ghost.readlink().as_posix() == session_b
        assert (await client.get(f"/api/sessions/{session_b}/config")).json()[
            "route_names"
        ] == ["ghost-old"]
        html_b = (root / session_b / "index.html").read_bytes()
        assert _static_get(root, "/p/ghost-old/") == (200, html_b)


def test_remove_alias_mappings_rechecks_target_immediately_before_unlink(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A candidate replaced by another session's target before unlink is kept."""
    root = _make_published_root(tmp_path)
    session_a = "11111111-1111-4111-8111-111111111111"
    session_b = "22222222-2222-4222-8222-222222222222"
    ghost = root / "ghost-old"
    ghost.symlink_to(session_a, target_is_directory=True)
    original_collect = aliases_module._collect_alias_removal_candidates  # noqa: SLF001

    def _race_after_scan(
        published_root: Path,
        canonical: str,
        route_names: Any,
    ) -> list[Path]:
        result = original_collect(published_root, canonical, route_names)
        ghost.unlink()
        ghost.symlink_to(session_b, target_is_directory=True)
        return result

    monkeypatch.setattr(
        aliases_module,
        "_collect_alias_removal_candidates",
        _race_after_scan,
    )
    remove_alias_mappings(root, session_a, ())

    assert ghost.is_symlink()
    assert ghost.readlink().as_posix() == session_b


def test_rollback_alias_sync_preserves_other_sessions_symlink(
    tmp_path: Path,
) -> None:
    """Rollback never unlinks a symlink whose target changed to another session."""
    root = _make_published_root(tmp_path)
    session_a = "11111111-1111-4111-8111-111111111111"
    session_b = "22222222-2222-4222-8222-222222222222"
    session_c = "33333333-3333-4333-8333-333333333333"
    snapshot = root / session_b
    snapshot.mkdir()
    snapshot.chmod(0o755)
    index = snapshot / "index.html"
    index.write_text("<html><head></head><body>b</body></html>", encoding="utf-8")
    index.chmod(0o644)
    ghost = root / "ghost-old"
    ghost.symlink_to(session_a, target_is_directory=True)

    rollback = sync_alias_mappings(root, session_b, ["ghost-old"])
    assert ghost.is_symlink()
    assert ghost.readlink().as_posix() == session_b
    assert rollback.operations

    ghost.unlink()
    ghost.symlink_to(session_c, target_is_directory=True)
    rollback_alias_sync(rollback)

    assert ghost.is_symlink()
    assert ghost.readlink().as_posix() == session_c
    assert rollback.operations == []


def test_rollback_alias_sync_restores_only_own_changes(tmp_path: Path) -> None:
    """Normal rollback restores replaced/removed links and removes created ones."""
    root = _make_published_root(tmp_path)
    session_b = "22222222-2222-4222-8222-222222222222"
    session_a = "11111111-1111-4111-8111-111111111111"
    snapshot = root / session_b
    snapshot.mkdir()
    snapshot.chmod(0o755)
    index = snapshot / "index.html"
    index.write_text("<html><head></head><body>b</body></html>", encoding="utf-8")
    index.chmod(0o644)
    ghost = root / "ghost-old"
    ghost.symlink_to(session_a, target_is_directory=True)
    stale_own = root / "stale-own"
    stale_own.symlink_to(session_b, target_is_directory=True)

    rollback = sync_alias_mappings(root, session_b, ["ghost-old", "new-alias"])
    assert ghost.readlink().as_posix() == session_b
    assert (root / "new-alias").is_symlink()
    assert not stale_own.exists()

    rollback_alias_sync(rollback)

    assert ghost.is_symlink()
    assert ghost.readlink().as_posix() == session_a
    assert not (root / "new-alias").exists()
    assert stale_own.is_symlink()
    assert stale_own.readlink().as_posix() == session_b
