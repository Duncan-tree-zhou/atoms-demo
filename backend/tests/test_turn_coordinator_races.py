"""Regression tests for FIFO admission and shutdown/queued-start races."""

import asyncio
import contextlib
import json
from collections import deque
from collections.abc import Callable
from typing import Any

import pytest
from httpx import ASGITransport
from pytest import MonkeyPatch
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from atoms_backend.db.models.session_model import SessionStatus
from atoms_backend.errors import ApiError
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from tests.auth_helpers import authenticated_async_client
from tests.fakes import FakeEngine
from tests.ws_helpers import (
    get_session_row_async,
    prepare_test_database_async,
    seed_pending_plan_async,
)


async def _build_coordinator() -> tuple[
    Any,
    FakeEngine,
    SessionHub,
    TurnCoordinator,
    AsyncEngine,
]:
    """Create an app + coordinator wired to the real test database."""
    await prepare_test_database_async()
    app = get_app()
    db_engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    app.state.db_session_factory = factory
    fake = FakeEngine()
    hub = SessionHub(send_timeout=0.05)
    coordinator = TurnCoordinator(
        hub=hub,
        workspace_service=app.state.workspace_service,
        get_engine=lambda: fake,
        get_session_factory=lambda: factory,
    )
    return app, fake, hub, coordinator, db_engine


async def _create_sessions(app: Any, count: int) -> list[dict[str, Any]]:
    """Create sessions over the real REST endpoint."""
    sessions: list[dict[str, Any]] = []
    transport = ASGITransport(app=app)
    async with authenticated_async_client(
        transport=transport, base_url="http://test"
    ) as client:
        for _ in range(count):
            response = await client.post("/api/sessions", json={})
            assert response.status_code == 201
            sessions.append(response.json())
    return sessions


async def _wait_started(
    fake: FakeEngine,
    prompt: str,
    timeout: float = 5.0,
) -> bool:
    """Wait for a gated prompt to enter FakeEngine without blocking the loop."""
    return await asyncio.to_thread(fake.wait_started, prompt, timeout)


async def _wait_until(
    predicate: Callable[[], bool],
    timeout: float = 2.0,
) -> None:
    """Poll a synchronous predicate on the event loop."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.01)


async def test_new_turn_queues_behind_older_queued_turns_when_slot_frees(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """A new accept cannot take a freed slot ahead of earlier queued turns."""
    app, fake, _hub, coordinator, db_engine = await _build_coordinator()
    release_gate = asyncio.Event()
    entered_gate = asyncio.Event()
    x_accept: asyncio.Task[tuple[str, str] | None] | None = None
    try:
        sessions = await _create_sessions(app, 6)
        s0, s1, s2, q1, q2, new_session = [session["id"] for session in sessions]
        for index, session_id in enumerate((s0, s1, s2), start=1):
            assert (
                await coordinator.handle_user_message(
                    session_id,
                    f"gate-f{index}",
                    None,
                )
                is None
            )
            assert await _wait_started(fake, f"gate-f{index}")
        assert await coordinator.handle_user_message(q1, "gate-q1", None) is None
        assert await coordinator.handle_user_message(q2, "gate-q2", None) is None
        assert not await _wait_started(fake, "gate-q1", timeout=0.1)

        original_update = coordinator._update_session_status  # noqa: SLF001
        gate_used = False

        async def gated_update(
            session_id: str,
            status: SessionStatus,
            last_error: str | None,
        ) -> dict[str, object] | None:
            nonlocal gate_used
            if (
                session_id == q1
                and status == SessionStatus.GENERATING
                and not gate_used
            ):
                gate_used = True
                entered_gate.set()
                await release_gate.wait()
            return await original_update(session_id, status, last_error)

        monkeypatch.setattr(
            coordinator,
            "_update_session_status",
            gated_update,
        )

        # s0 finishes: scheduler reserves q1 and blocks in its DB update.
        fake.release("gate-f1")
        await asyncio.wait_for(entered_gate.wait(), timeout=5.0)
        # s1 finishes while the scheduler lock is busy: count drops to 2.
        fake.release("gate-f2")
        await _wait_until(
            lambda: (
                s1 not in coordinator._active  # noqa: SLF001
                and coordinator._generating_count == 2  # noqa: SLF001
            ),
            timeout=5.0,
        )
        await asyncio.sleep(0.05)

        # Accept X while q2 is still queued and no scheduler slot was assigned
        # to X: X must queue behind q2 rather than start as generating.
        x_accept = asyncio.create_task(
            coordinator.handle_user_message(new_session, "new-x", None),
        )
        await _wait_until(
            lambda: (
                new_session in coordinator._active  # noqa: SLF001
                and coordinator._active[new_session].pending is False  # noqa: SLF001
            ),
            timeout=5.0,
        )
        assert coordinator._active[new_session].state == "queued"  # noqa: SLF001
        assert [
            turn.session_id
            for turn in coordinator._queue  # noqa: SLF001
        ] == [q2, new_session]
        assert coordinator._generating_count == 2  # noqa: SLF001
        assert (await get_session_row_async(new_session))["status"] == "queued"

        release_gate.set()
        assert await asyncio.wait_for(x_accept, timeout=5.0) is None
        assert await _wait_started(fake, "gate-q2", timeout=5.0)
        assert not await _wait_started(fake, "new-x", timeout=0.2)
        assert (await get_session_row_async(new_session))["status"] == "queued"

        fake.release("gate-q1")
        assert await _wait_started(fake, "new-x", timeout=5.0)
        prompts = fake.run_keys
        assert prompts.index("gate-q1") < prompts.index("new-x")
        assert prompts.index("gate-q2") < prompts.index("new-x")
    finally:
        release_gate.set()
        if x_accept is not None and not x_accept.done():
            x_accept.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await x_accept
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_shutdown_during_inflight_queued_start_reconciles_failed(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown during a queued-start DB await leaves failed state, no task."""
    app, fake, _hub, coordinator, db_engine = await _build_coordinator()
    release_gate = asyncio.Event()
    entered_gate = asyncio.Event()
    shutdown_task: asyncio.Task[None] | None = None
    try:
        sessions = await _create_sessions(app, 4)
        s0, s1, s2, q1 = [session["id"] for session in sessions]
        for index, session_id in enumerate((s0, s1, s2), start=1):
            assert (
                await coordinator.handle_user_message(
                    session_id,
                    f"gate-f{index}",
                    None,
                )
                is None
            )
            assert await _wait_started(fake, f"gate-f{index}")
        assert await coordinator.handle_user_message(q1, "gate-q1", None) is None
        before = await get_session_row_async(q1)
        assert before["status"] == "queued"

        original_update = coordinator._update_session_status  # noqa: SLF001
        gate_used = False

        async def gated_update(
            session_id: str,
            status: SessionStatus,
            last_error: str | None,
        ) -> dict[str, object] | None:
            nonlocal gate_used
            if (
                session_id == q1
                and status == SessionStatus.GENERATING
                and not gate_used
            ):
                gate_used = True
                entered_gate.set()
                await release_gate.wait()
            return await original_update(session_id, status, last_error)

        monkeypatch.setattr(
            coordinator,
            "_update_session_status",
            gated_update,
        )

        # s0 finishes: scheduler reserves q1 and blocks in its DB update.
        fake.release("gate-f1")
        await asyncio.wait_for(entered_gate.wait(), timeout=5.0)

        shutdown_task = asyncio.create_task(coordinator.shutdown())
        await _wait_until(
            lambda: coordinator._shutting_down,  # noqa: SLF001
            timeout=2.0,
        )
        await asyncio.sleep(0.05)
        assert not shutdown_task.done()

        release_gate.set()
        await asyncio.wait_for(shutdown_task, timeout=5.0)

        row = await get_session_row_async(q1)
        assert row["status"] == "failed"
        assert row["last_error"] is not None
        assert "server shutdown" in row["last_error"]
        assert row["updated_at"] > before["updated_at"]
        assert not coordinator._active  # noqa: SLF001
        assert not coordinator._queue  # noqa: SLF001
        assert coordinator._generating_count == 0  # noqa: SLF001
        assert all(task.done() for task in coordinator._tasks)  # noqa: SLF001
        assert "gate-q1" not in [request.prompt for request in fake.run_requests]
        for session_id in (s1, s2):
            failed_row = await get_session_row_async(session_id)
            assert failed_row["status"] == "failed"
            assert failed_row["last_error"] is not None
            assert "server shutdown" in failed_row["last_error"]
    finally:
        release_gate.set()
        if shutdown_task is not None and not shutdown_task.done():
            shutdown_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await shutdown_task
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_shutdown_during_inflight_accept_waits_then_fails_session(
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown waits for an in-flight accept, starts no turn, and fails the row."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    release_gate = asyncio.Event()
    entered_gate = asyncio.Event()
    accept_task: asyncio.Task[tuple[str, str] | None] | None = None
    shutdown_task: asyncio.Task[None] | None = None
    try:
        session = (await _create_sessions(app, 1))[0]
        session_id = session["id"]
        before = await get_session_row_async(session_id)
        original_broadcast_accept = coordinator._broadcast_accept  # noqa: SLF001

        async def gated_broadcast_accept(
            target_session_id: str,
            turn: Any,
            user_message_json: dict[str, object],
            session_json: dict[str, object],
            client_message_id: str | None,
        ) -> None:
            entered_gate.set()
            await release_gate.wait()
            await original_broadcast_accept(
                target_session_id,
                turn,
                user_message_json,
                session_json,
                client_message_id,
            )

        monkeypatch.setattr(
            coordinator,
            "_broadcast_accept",
            gated_broadcast_accept,
        )
        accept_task = asyncio.create_task(
            coordinator.handle_user_message(session_id, "accept-gated", None),
        )
        await asyncio.wait_for(entered_gate.wait(), timeout=5.0)

        shutdown_task = asyncio.create_task(coordinator.shutdown())
        await _wait_until(
            lambda: coordinator._shutting_down,  # noqa: SLF001
            timeout=2.0,
        )
        await asyncio.sleep(0.05)
        assert not shutdown_task.done()
        assert coordinator._accepting == 1  # noqa: SLF001

        release_gate.set()
        assert await asyncio.wait_for(accept_task, timeout=5.0) is None
        await asyncio.wait_for(shutdown_task, timeout=5.0)

        row = await get_session_row_async(session_id)
        assert row["status"] == "failed"
        assert row["last_error"] is not None
        assert "server shutdown" in row["last_error"]
        assert row["updated_at"] > before["updated_at"]
        assert "accept-gated" not in [request.prompt for request in fake.run_requests]
        assert not coordinator._active  # noqa: SLF001
        assert not coordinator._queue  # noqa: SLF001
        assert coordinator._generating_count == 0  # noqa: SLF001
        assert all(task.done() for task in coordinator._tasks)  # noqa: SLF001
        assert coordinator._session_locks == {}  # noqa: SLF001
        assert hub._session_locks == {}  # noqa: SLF001
    finally:
        release_gate.set()
        for task in (accept_task, shutdown_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await coordinator.shutdown()
        await db_engine.dispose()


async def _assert_approval_shutdown_clean(
    app: Any,
    hub: SessionHub,
    coordinator: TurnCoordinator,
    session_id: str,
    plan_id: str,
) -> None:
    """Assert a shutdown-drained approval left awaiting_plan and no execution."""
    row = await get_session_row_async(session_id)
    assert row["status"] == "awaiting_plan"
    assert row["last_error"] is None
    transport = ASGITransport(app=app)
    async with authenticated_async_client(
        transport=transport, base_url="http://test"
    ) as client:
        turns_response = await client.get(f"/api/sessions/{session_id}/turns")
        assert turns_response.status_code == 200
        turns = turns_response.json()["turns"]
        messages_response = await client.get(f"/api/sessions/{session_id}/messages")
        assert messages_response.status_code == 200
        messages = messages_response.json()["messages"]
    assert [(turn["kind"], turn["status"]) for turn in turns] == [
        ("planning", "completed"),
    ]
    assert turns[0]["plan"]["plan_id"] == plan_id
    assert turns[0]["plan"]["status"] == "pending"
    assert messages == []
    assert coordinator._active == {}  # noqa: SLF001
    assert coordinator._queue == deque()  # noqa: SLF001
    assert coordinator._generating_count == 0  # noqa: SLF001
    assert all(task.done() for task in coordinator._tasks)  # noqa: SLF001
    assert coordinator._session_locks == {}  # noqa: SLF001
    assert hub._session_locks == {}  # noqa: SLF001
    assert hub._progress_snapshots == {}  # noqa: SLF001
    assert hub._activity_snapshots == {}  # noqa: SLF001
    assert hub._active_turn_ids == {}  # noqa: SLF001


async def test_shutdown_waits_for_inflight_approval_and_fails_before_commit(
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown drains an approval admitted before its commit; no turn starts."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    release_gate = asyncio.Event()
    entered_gate = asyncio.Event()
    approval_task: asyncio.Task[dict[str, object]] | None = None
    shutdown_task: asyncio.Task[None] | None = None
    try:
        session = (await _create_sessions(app, 1))[0]
        session_id = session["id"]
        plan_id = await seed_pending_plan_async(session_id, "gate-run")
        original = coordinator._approve_plan_locked  # noqa: SLF001

        async def gated_approve(*args: Any, **kwargs: Any) -> Any:
            entered_gate.set()
            await release_gate.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(coordinator, "_approve_plan_locked", gated_approve)
        approval_task = asyncio.create_task(
            coordinator.approve_plan(session_id, plan_id),
        )
        await asyncio.wait_for(entered_gate.wait(), timeout=5.0)
        shutdown_task = asyncio.create_task(coordinator.shutdown())
        await _wait_until(
            lambda: coordinator._shutting_down,  # noqa: SLF001
            timeout=2.0,
        )
        await asyncio.sleep(0.05)
        assert not shutdown_task.done()
        assert coordinator._accepting == 1  # noqa: SLF001

        release_gate.set()
        with pytest.raises(ApiError) as exc_info:
            await asyncio.wait_for(approval_task, timeout=5.0)
        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "internal_error"
        assert "shutting down" in exc_info.value.message
        await asyncio.wait_for(shutdown_task, timeout=5.0)
        await _assert_approval_shutdown_clean(
            app,
            hub,
            coordinator,
            session_id,
            plan_id,
        )
        assert fake.run_requests == []
    finally:
        release_gate.set()
        for task in (approval_task, shutdown_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_shutdown_during_gated_approval_commit_rolls_back_and_drains(
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown during a gated commit compensates and leaves no running turn."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    commit_entered = asyncio.Event()
    commit_release = asyncio.Event()
    approval_task: asyncio.Task[dict[str, object]] | None = None
    shutdown_task: asyncio.Task[None] | None = None
    try:
        session = (await _create_sessions(app, 1))[0]
        session_id = session["id"]
        plan_id = await seed_pending_plan_async(session_id, "gate-run")
        original_commit = AsyncSession.commit
        armed = True

        async def gated_commit(self: AsyncSession) -> None:
            nonlocal armed
            if armed:
                armed = False
                commit_entered.set()
                await commit_release.wait()
            await original_commit(self)

        monkeypatch.setattr(AsyncSession, "commit", gated_commit)
        approval_task = asyncio.create_task(
            coordinator.approve_plan(session_id, plan_id),
        )
        await asyncio.wait_for(commit_entered.wait(), timeout=5.0)
        shutdown_task = asyncio.create_task(coordinator.shutdown())
        await _wait_until(
            lambda: coordinator._shutting_down,  # noqa: SLF001
            timeout=2.0,
        )
        await asyncio.sleep(0.05)
        assert not shutdown_task.done()
        assert coordinator._accepting == 1  # noqa: SLF001

        commit_release.set()
        with pytest.raises(ApiError) as exc_info:
            await asyncio.wait_for(approval_task, timeout=5.0)
        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "internal_error"
        assert "shutting down" in exc_info.value.message
        await asyncio.wait_for(shutdown_task, timeout=5.0)
        await _assert_approval_shutdown_clean(
            app,
            hub,
            coordinator,
            session_id,
            plan_id,
        )
        assert fake.run_requests == []
    finally:
        commit_release.set()
        for task in (approval_task, shutdown_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_shutdown_after_broadcast_before_start_task_compensates_approval(
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown before _start_task rolls back the approved execution cleanly."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    entered_gate = asyncio.Event()
    release_gate = asyncio.Event()
    approval_task: asyncio.Task[dict[str, object]] | None = None
    shutdown_task: asyncio.Task[None] | None = None
    try:
        session = (await _create_sessions(app, 1))[0]
        session_id = session["id"]
        plan_id = await seed_pending_plan_async(session_id, "gate-run")
        original_start = coordinator._start_task  # noqa: SLF001

        async def gated_start(turn: Any) -> bool:
            entered_gate.set()
            await release_gate.wait()
            return await original_start(turn)

        monkeypatch.setattr(coordinator, "_start_task", gated_start)
        approval_task = asyncio.create_task(
            coordinator.approve_plan(session_id, plan_id),
        )
        await asyncio.wait_for(entered_gate.wait(), timeout=5.0)
        shutdown_task = asyncio.create_task(coordinator.shutdown())
        await _wait_until(
            lambda: coordinator._shutting_down,  # noqa: SLF001
            timeout=2.0,
        )
        await asyncio.sleep(0.05)
        assert not shutdown_task.done()
        assert coordinator._accepting == 1  # noqa: SLF001

        release_gate.set()
        with pytest.raises(ApiError) as exc_info:
            await asyncio.wait_for(approval_task, timeout=5.0)
        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "internal_error"
        assert "shutting down" in exc_info.value.message
        await asyncio.wait_for(shutdown_task, timeout=5.0)
        await _assert_approval_shutdown_clean(
            app,
            hub,
            coordinator,
            session_id,
            plan_id,
        )
        assert fake.run_requests == []
    finally:
        release_gate.set()
        for task in (approval_task, shutdown_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_shutdown_during_approval_broadcast_compensates_approval(
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown during approval broadcast clears snapshots and rolls back state."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    entered_gate = asyncio.Event()
    release_gate = asyncio.Event()
    approval_task: asyncio.Task[dict[str, object]] | None = None
    shutdown_task: asyncio.Task[None] | None = None
    try:
        session = (await _create_sessions(app, 1))[0]
        session_id = session["id"]
        plan_id = await seed_pending_plan_async(session_id, "gate-run")
        original_broadcast = hub._broadcast_locked  # noqa: SLF001

        async def gated_broadcast(target_session_id: str, text: str) -> None:
            if not entered_gate.is_set():
                entered_gate.set()
                await release_gate.wait()
            await original_broadcast(target_session_id, text)

        monkeypatch.setattr(hub, "_broadcast_locked", gated_broadcast)
        approval_task = asyncio.create_task(
            coordinator.approve_plan(session_id, plan_id),
        )
        await asyncio.wait_for(entered_gate.wait(), timeout=5.0)
        shutdown_task = asyncio.create_task(coordinator.shutdown())
        await _wait_until(
            lambda: coordinator._shutting_down,  # noqa: SLF001
            timeout=2.0,
        )
        await asyncio.sleep(0.05)
        assert not shutdown_task.done()
        assert coordinator._accepting == 1  # noqa: SLF001

        release_gate.set()
        with pytest.raises(ApiError) as exc_info:
            await asyncio.wait_for(approval_task, timeout=5.0)
        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "internal_error"
        assert "shutting down" in exc_info.value.message
        await asyncio.wait_for(shutdown_task, timeout=5.0)
        await _assert_approval_shutdown_clean(
            app,
            hub,
            coordinator,
            session_id,
            plan_id,
        )
        assert fake.run_requests == []
    finally:
        release_gate.set()
        for task in (approval_task, shutdown_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_queued_approval_slot_release_starts_execution_turn_once(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """A queued approval racing a freed slot starts exactly one engine run."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    approval_b: asyncio.Task[dict[str, object]] | None = None
    try:
        monkeypatch.setattr(coordinator, "_max_concurrent_turns", lambda: 1)
        broadcasts: list[dict[str, Any]] = []
        original_broadcast = hub._broadcast_locked  # noqa: SLF001

        async def record_broadcast(target_session_id: str, text: str) -> None:
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    broadcasts.append(parsed)
            await original_broadcast(target_session_id, text)

        monkeypatch.setattr(hub, "_broadcast_locked", record_broadcast)
        sessions = await _create_sessions(app, 2)
        session_a, session_b = (session["id"] for session in sessions)
        plan_a = await seed_pending_plan_async(session_a, "gate-a")
        plan_b = await seed_pending_plan_async(session_b, "gate-b")
        await coordinator.approve_plan(session_a, plan_a)
        assert await asyncio.to_thread(fake.wait_started, "gate-a", 5.0)
        assert coordinator._generating_count == 1  # noqa: SLF001

        entered_after = asyncio.Event()
        release_after = asyncio.Event()
        original_shutdown_requested = coordinator._shutdown_requested  # noqa: SLF001
        unlocked = False

        async def gated_shutdown_requested() -> bool:
            nonlocal unlocked
            if not unlocked and coordinator._active.get(session_b) is not None:  # noqa: SLF001
                unlocked = True
                entered_after.set()
                await release_after.wait()
            return await original_shutdown_requested()

        monkeypatch.setattr(
            coordinator,
            "_shutdown_requested",
            gated_shutdown_requested,
        )
        approval_b = asyncio.create_task(
            coordinator.approve_plan(session_b, plan_b),
        )
        await asyncio.wait_for(entered_after.wait(), timeout=5.0)
        turn_b = coordinator._active[session_b]  # noqa: SLF001
        assert turn_b.state == "queued"
        assert [turn.session_id for turn in coordinator._queue] == [session_b]  # noqa: SLF001

        fake.release("gate-a")
        await _wait_until(
            lambda: (
                turn_b.state == "generating" and len(coordinator._queue) == 0  # noqa: SLF001
            ),
            timeout=5.0,
        )
        await asyncio.sleep(0.1)
        assert [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ] == []

        release_after.set()
        await asyncio.wait_for(approval_b, timeout=5.0)
        assert await asyncio.to_thread(fake.wait_started, "gate-b", 5.0)
        await asyncio.sleep(0.1)
        runs_b = [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ]
        assert len(runs_b) == 1
        execution_turn_id = runs_b[0].turn_id
        fake.release("gate-b")
        await _wait_until(
            lambda: session_b not in coordinator._active,  # noqa: SLF001
            timeout=5.0,
        )
        await asyncio.sleep(0.1)
        assert [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ] == runs_b

        generating_sessions = [
            frame
            for frame in broadcasts
            if frame.get("type") == "session"
            and frame.get("session", {}).get("id") == session_b
            and frame["session"]["status"] == "generating"
        ]
        status_generating = [
            frame
            for frame in broadcasts
            if frame.get("type") == "status"
            and frame.get("session_id") == session_b
            and frame.get("status") == "generating"
        ]
        assert len(generating_sessions) == 1
        assert len(status_generating) == 1
        progress_frames = [
            frame
            for frame in broadcasts
            if frame.get("type") == "progress"
            and frame.get("turn_id") == execution_turn_id
        ]
        progress_seqs = [frame["seq"] for frame in progress_frames]
        assert len(progress_seqs) == len(set(progress_seqs))
        assert progress_seqs.count(1) == 1
        assert progress_seqs.count(2) == 1
        turn_finished = [
            frame
            for frame in broadcasts
            if frame.get("type") == "turn_finished"
            and frame.get("turn_id") == execution_turn_id
        ]
        assert len(turn_finished) == 1
        row = await get_session_row_async(session_b)
        assert row["status"] == "idle"
    finally:
        if approval_b is not None and not approval_b.done():
            approval_b.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await approval_b
        fake.release("gate-a")
        fake.release("gate-b")
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_queued_approval_pending_window_slot_release_starts_once(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """A slot freed while approval is pending still starts the queued execution."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    approval_b: asyncio.Task[dict[str, object]] | None = None
    try:
        monkeypatch.setattr(coordinator, "_max_concurrent_turns", lambda: 1)
        broadcasts: list[dict[str, Any]] = []
        entered_gate = asyncio.Event()
        release_gate = asyncio.Event()
        gated_sessions: set[str] = set()
        original_broadcast = hub._broadcast_locked  # noqa: SLF001

        async def gated_broadcast(target_session_id: str, text: str) -> None:
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    broadcasts.append(parsed)
            if target_session_id in gated_sessions and not entered_gate.is_set():
                entered_gate.set()
                await release_gate.wait()
            await original_broadcast(target_session_id, text)

        monkeypatch.setattr(hub, "_broadcast_locked", gated_broadcast)
        finish_schedule_done = asyncio.Event()
        original_schedule = coordinator._schedule_queued  # noqa: SLF001

        async def tracked_schedule() -> None:
            await original_schedule()
            finish_schedule_done.set()

        monkeypatch.setattr(coordinator, "_schedule_queued", tracked_schedule)
        completions: dict[str, asyncio.Event] = {}
        original_finish = coordinator._finish_turn  # noqa: SLF001

        async def tracked_finish(turn: Any, outcome: Any) -> None:
            try:
                await original_finish(turn, outcome)
            finally:
                event = completions.get(turn.session_id)
                if event is not None:
                    event.set()

        monkeypatch.setattr(coordinator, "_finish_turn", tracked_finish)
        sessions = await _create_sessions(app, 2)
        session_a, session_b = (session["id"] for session in sessions)
        completions[session_a] = asyncio.Event()
        completions[session_b] = asyncio.Event()
        plan_a = await seed_pending_plan_async(session_a, "gate-a")
        plan_b = await seed_pending_plan_async(session_b, "gate-b")
        await coordinator.approve_plan(session_a, plan_a)
        assert await asyncio.to_thread(fake.wait_started, "gate-a", 5.0)

        gated_sessions.add(session_b)
        approval_b = asyncio.create_task(
            coordinator.approve_plan(session_b, plan_b),
        )
        await asyncio.wait_for(entered_gate.wait(), timeout=5.0)
        turn_b = coordinator._queue[0]  # noqa: SLF001
        assert turn_b.session_id == session_b
        assert turn_b.state == "queued"
        assert turn_b.pending is True

        # Free A's slot while B is still pending inside its broadcast window.
        fake.release("gate-a")
        await asyncio.wait_for(finish_schedule_done.wait(), timeout=5.0)
        await asyncio.wait_for(completions[session_a].wait(), timeout=5.0)
        assert turn_b.pending is True
        assert [turn.session_id for turn in coordinator._queue] == [session_b]  # noqa: SLF001
        assert coordinator._generating_count == 0  # noqa: SLF001
        assert [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ] == []

        release_gate.set()
        await asyncio.wait_for(approval_b, timeout=5.0)
        # The approval's post-pending scheduler pass starts B before returning.
        assert turn_b.state == "generating"
        assert turn_b.pending is False
        assert turn_b.task is not None
        assert coordinator._queue == deque()  # noqa: SLF001
        assert await asyncio.to_thread(fake.wait_started, "gate-b", 5.0)
        runs_b = [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ]
        assert len(runs_b) == 1
        execution_turn_id = runs_b[0].turn_id

        fake.release("gate-b")
        await asyncio.wait_for(completions[session_b].wait(), timeout=5.0)
        assert [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ] == runs_b
        row = await get_session_row_async(session_b)
        assert row["status"] == "idle"
        generating_sessions = [
            frame
            for frame in broadcasts
            if frame.get("type") == "session"
            and frame.get("session", {}).get("id") == session_b
            and frame["session"]["status"] == "generating"
        ]
        status_generating = [
            frame
            for frame in broadcasts
            if frame.get("type") == "status"
            and frame.get("session_id") == session_b
            and frame.get("status") == "generating"
        ]
        progress_frames = [
            frame
            for frame in broadcasts
            if frame.get("type") == "progress"
            and frame.get("turn_id") == execution_turn_id
        ]
        progress_seqs = [frame["seq"] for frame in progress_frames]
        assert len(generating_sessions) == 1
        assert len(status_generating) == 1
        assert len(progress_seqs) == len(set(progress_seqs))
        assert turn_finished_count(broadcasts, execution_turn_id) == 1
    finally:
        release_gate.set()
        if approval_b is not None and not approval_b.done():
            approval_b.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await approval_b
        fake.release("gate-a")
        fake.release("gate-b")
        await coordinator.shutdown()
        await db_engine.dispose()


def turn_finished_count(
    broadcasts: list[dict[str, Any]],
    turn_id: str,
) -> int:
    """Count turn_finished frames for one turn id."""
    return sum(
        1
        for frame in broadcasts
        if frame.get("type") == "turn_finished" and frame.get("turn_id") == turn_id
    )


def _record_broadcasts(
    monkeypatch: MonkeyPatch,
    hub: SessionHub,
) -> list[dict[str, Any]]:
    """Record JSON frames broadcast through the hub."""
    broadcasts: list[dict[str, Any]] = []
    original_broadcast = hub._broadcast_locked  # noqa: SLF001

    async def record_broadcast(target_session_id: str, text: str) -> None:
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                broadcasts.append(parsed)
        await original_broadcast(target_session_id, text)

    monkeypatch.setattr(hub, "_broadcast_locked", record_broadcast)
    return broadcasts


def _install_commit_failure(
    monkeypatch: MonkeyPatch,
) -> tuple[asyncio.Event, asyncio.Event, Callable[[], None]]:
    """Fail the next AsyncSession.commit after a deterministic release gate."""
    entered = asyncio.Event()
    release = asyncio.Event()
    state: dict[str, bool] = {"armed": True}
    original_commit = AsyncSession.commit

    async def failing_commit(self: AsyncSession) -> None:
        if state["armed"]:
            state["armed"] = False
            entered.set()
            await release.wait()
            raise RuntimeError("simulated approval commit failure")
        await original_commit(self)

    def disarm() -> None:
        state["armed"] = False
        release.set()

    monkeypatch.setattr(AsyncSession, "commit", failing_commit)
    return entered, release, disarm


async def _get_session_turns_and_messages(
    app: Any,
    session_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch a session's turns and messages through the real REST API."""
    transport = ASGITransport(app=app)
    async with authenticated_async_client(
        transport=transport,
        base_url="http://test",
    ) as client:
        turns_response = await client.get(f"/api/sessions/{session_id}/turns")
        assert turns_response.status_code == 200
        messages_response = await client.get(
            f"/api/sessions/{session_id}/messages",
        )
        assert messages_response.status_code == 200
    return turns_response.json()["turns"], messages_response.json()["messages"]


def _frames_for_session(
    broadcasts: list[dict[str, Any]],
    session_id: str,
) -> list[dict[str, Any]]:
    """Return frames that reference a session id in a public payload."""
    return [
        frame
        for frame in broadcasts
        if frame.get("session_id") == session_id
        or frame.get("session", {}).get("id") == session_id
        or frame.get("message", {}).get("session_id") == session_id
    ]


async def test_failed_queued_approval_commit_schedules_later_queued_approval(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """A failed pending approval commit releases later queued approval work."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    approval_b: asyncio.Task[dict[str, object]] | None = None
    disarm_commit: Callable[[], None] | None = None
    try:
        monkeypatch.setattr(coordinator, "_max_concurrent_turns", lambda: 1)
        broadcasts = _record_broadcasts(monkeypatch, hub)
        sessions = await _create_sessions(app, 3)
        session_a, session_b, session_c = (session["id"] for session in sessions)
        plan_a = await seed_pending_plan_async(session_a, "gate-a")
        plan_b = await seed_pending_plan_async(session_b, "gate-b")
        plan_c = await seed_pending_plan_async(session_c, "gate-c")
        await coordinator.approve_plan(session_a, plan_a)
        assert await asyncio.to_thread(fake.wait_started, "gate-a", 5.0)
        assert coordinator._generating_count == 1  # noqa: SLF001

        commit_entered, commit_release, disarm_commit = _install_commit_failure(
            monkeypatch,
        )
        approval_b = asyncio.create_task(
            coordinator.approve_plan(session_b, plan_b),
        )
        await asyncio.wait_for(commit_entered.wait(), timeout=5.0)
        turn_b = coordinator._queue[0]  # noqa: SLF001
        assert turn_b.session_id == session_b
        assert turn_b.state == "queued"
        assert turn_b.pending is True

        result_c = await coordinator.approve_plan(session_c, plan_c)
        assert result_c["status"] == "queued"
        assert [
            turn.session_id
            for turn in coordinator._queue  # noqa: SLF001
        ] == [session_b, session_c]
        turn_c = coordinator._queue[1]  # noqa: SLF001
        assert turn_c.pending is False
        assert turn_c.state == "queued"
        assert coordinator._active[session_c] is turn_c  # noqa: SLF001
        assert not await _wait_started(fake, "gate-c", timeout=0.1)

        # Free A's slot while B is still pending: FIFO must not bypass B.
        fake.release("gate-a")
        await _wait_until(
            lambda: (
                session_a not in coordinator._active  # noqa: SLF001
                and coordinator._generating_count == 0  # noqa: SLF001
            ),
            timeout=5.0,
        )
        assert [
            turn.session_id
            for turn in coordinator._queue  # noqa: SLF001
        ] == [session_b, session_c]
        assert turn_c.state == "queued"
        assert not await _wait_started(fake, "gate-c", timeout=0.1)

        # B's approval commit fails: B rolls back cleanly and C starts once.
        commit_release.set()
        with pytest.raises(ApiError) as exc_info:
            await asyncio.wait_for(approval_b, timeout=5.0)
        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "internal_error"
        assert exc_info.value.message == "The plan could not be approved."
        assert coordinator._queue == deque()  # noqa: SLF001
        assert turn_b.pending is False
        assert session_b not in coordinator._active  # noqa: SLF001
        assert coordinator._active[session_c] is turn_c  # noqa: SLF001
        assert turn_c.state == "generating"
        assert turn_c.task is not None
        assert coordinator._generating_count == 1  # noqa: SLF001
        assert await asyncio.to_thread(fake.wait_started, "gate-c", 5.0)
        runs_b = [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ]
        runs_c = [
            request for request in fake.run_requests if "gate-c" in request.prompt
        ]
        assert runs_b == []
        assert len(runs_c) == 1
        execution_turn_c = runs_c[0].turn_id
        assert turn_b.task is None
        assert _frames_for_session(broadcasts, session_b) == []
        assert coordinator._accepting == 0  # noqa: SLF001
        assert session_b not in coordinator._session_locks  # noqa: SLF001
        assert session_b not in hub._session_locks  # noqa: SLF001
        assert session_b not in hub._progress_snapshots  # noqa: SLF001
        assert session_b not in hub._activity_snapshots  # noqa: SLF001
        assert session_b not in hub._active_turn_ids  # noqa: SLF001

        row_b = await get_session_row_async(session_b)
        assert row_b["status"] == "awaiting_plan"
        assert row_b["last_error"] is None
        turns_b, messages_b = await _get_session_turns_and_messages(app, session_b)
        assert [(turn["kind"], turn["status"]) for turn in turns_b] == [
            ("planning", "completed"),
        ]
        assert turns_b[0]["plan"]["plan_id"] == plan_b
        assert turns_b[0]["plan"]["status"] == "pending"
        assert messages_b == []

        fake.release("gate-c")
        await _wait_until(
            lambda: session_c not in coordinator._active,  # noqa: SLF001
            timeout=5.0,
        )

        # Retrying B's approval after the failure succeeds exactly once.
        result_b = await coordinator.approve_plan(session_b, plan_b)
        assert result_b["status"] == "generating"
        assert await asyncio.to_thread(fake.wait_started, "gate-b", 5.0)
        runs_b = [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ]
        assert len(runs_b) == 1
        execution_turn_b = runs_b[0].turn_id
        fake.release("gate-b")
        await _wait_until(
            lambda: session_b not in coordinator._active,  # noqa: SLF001
            timeout=5.0,
        )
        assert (await get_session_row_async(session_b))["status"] == "idle"
        assert (await get_session_row_async(session_c))["status"] == "idle"
        turns_b, messages_b = await _get_session_turns_and_messages(app, session_b)
        assert [(turn["kind"], turn["status"]) for turn in turns_b] == [
            ("planning", "completed"),
            ("execution", "completed"),
        ]
        assert turns_b[0]["plan"]["status"] == "approved"
        assert [message["role"] for message in messages_b] == ["user", "assistant"]
        turns_c, messages_c = await _get_session_turns_and_messages(app, session_c)
        assert [(turn["kind"], turn["status"]) for turn in turns_c] == [
            ("planning", "completed"),
            ("execution", "completed"),
        ]
        assert [message["role"] for message in messages_c] == ["user", "assistant"]

        generating_c = [
            frame
            for frame in broadcasts
            if frame.get("type") == "session"
            and frame.get("session", {}).get("id") == session_c
            and frame["session"]["status"] == "generating"
        ]
        status_generating_c = [
            frame
            for frame in broadcasts
            if frame.get("type") == "status"
            and frame.get("session_id") == session_c
            and frame.get("status") == "generating"
        ]
        progress_c = [
            frame
            for frame in broadcasts
            if frame.get("type") == "progress"
            and frame.get("turn_id") == execution_turn_c
        ]
        progress_seqs_c = [frame["seq"] for frame in progress_c]
        assert len(generating_c) == 1
        assert len(status_generating_c) == 1
        assert len(progress_seqs_c) == len(set(progress_seqs_c))
        assert turn_finished_count(broadcasts, execution_turn_c) == 1
        assert turn_finished_count(broadcasts, execution_turn_b) == 1
    finally:
        if disarm_commit is not None:
            disarm_commit()
        if approval_b is not None and not approval_b.done():
            approval_b.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await approval_b
        fake.release("gate-a")
        fake.release("gate-b")
        fake.release("gate-c")
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_failed_reserved_approval_commit_starts_later_queued_approval(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """A failed approval that reserved a slot releases it and starts queued work."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    approval_b: asyncio.Task[dict[str, object]] | None = None
    disarm_commit: Callable[[], None] | None = None
    try:
        monkeypatch.setattr(coordinator, "_max_concurrent_turns", lambda: 2)
        broadcasts = _record_broadcasts(monkeypatch, hub)
        sessions = await _create_sessions(app, 3)
        session_a, session_b, session_c = (session["id"] for session in sessions)
        plan_a = await seed_pending_plan_async(session_a, "gate-a")
        plan_b = await seed_pending_plan_async(session_b, "gate-b")
        plan_c = await seed_pending_plan_async(session_c, "gate-c")
        await coordinator.approve_plan(session_a, plan_a)
        assert await asyncio.to_thread(fake.wait_started, "gate-a", 5.0)
        assert coordinator._generating_count == 1  # noqa: SLF001

        commit_entered, commit_release, disarm_commit = _install_commit_failure(
            monkeypatch,
        )
        approval_b = asyncio.create_task(
            coordinator.approve_plan(session_b, plan_b),
        )
        await asyncio.wait_for(commit_entered.wait(), timeout=5.0)
        assert coordinator._queue == deque()  # noqa: SLF001
        assert coordinator._generating_count == 2  # noqa: SLF001

        result_c = await coordinator.approve_plan(session_c, plan_c)
        assert result_c["status"] == "queued"
        assert [
            turn.session_id
            for turn in coordinator._queue  # noqa: SLF001
        ] == [session_c]
        turn_c = coordinator._queue[0]  # noqa: SLF001
        assert turn_c.pending is False
        assert turn_c.state == "queued"
        assert coordinator._active[session_c] is turn_c  # noqa: SLF001
        assert not await _wait_started(fake, "gate-c", timeout=0.1)

        commit_release.set()
        with pytest.raises(ApiError) as exc_info:
            await asyncio.wait_for(approval_b, timeout=5.0)
        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "internal_error"
        assert coordinator._queue == deque()  # noqa: SLF001
        assert session_b not in coordinator._active  # noqa: SLF001
        assert coordinator._active[session_c] is turn_c  # noqa: SLF001
        assert turn_c.state == "generating"
        assert turn_c.task is not None
        assert coordinator._generating_count == 2  # noqa: SLF001
        assert await asyncio.to_thread(fake.wait_started, "gate-c", 5.0)
        assert [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ] == []
        runs_c = [
            request for request in fake.run_requests if "gate-c" in request.prompt
        ]
        assert len(runs_c) == 1
        assert _frames_for_session(broadcasts, session_b) == []
        row_b = await get_session_row_async(session_b)
        assert row_b["status"] == "awaiting_plan"
        turns_b, messages_b = await _get_session_turns_and_messages(app, session_b)
        assert [(turn["kind"], turn["status"]) for turn in turns_b] == [
            ("planning", "completed"),
        ]
        assert turns_b[0]["plan"]["status"] == "pending"
        assert messages_b == []

        fake.release("gate-c")
        await _wait_until(
            lambda: session_c not in coordinator._active,  # noqa: SLF001
            timeout=5.0,
        )
        assert coordinator._generating_count == 1  # noqa: SLF001
        assert (await get_session_row_async(session_c))["status"] == "idle"
        fake.release("gate-a")
        await _wait_until(
            lambda: session_a not in coordinator._active,  # noqa: SLF001
            timeout=5.0,
        )
        assert coordinator._generating_count == 0  # noqa: SLF001
        assert (await get_session_row_async(session_a))["status"] == "idle"
        assert (
            len(
                [
                    request
                    for request in fake.run_requests
                    if "gate-c" in request.prompt
                ],
            )
            == 1
        )
        assert _frames_for_session(broadcasts, session_b) == []
        assert turn_finished_count(broadcasts, runs_c[0].turn_id) == 1
    finally:
        if disarm_commit is not None:
            disarm_commit()
        if approval_b is not None and not approval_b.done():
            approval_b.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await approval_b
        fake.release("gate-a")
        fake.release("gate-b")
        fake.release("gate-c")
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_failed_approval_commit_recovers_next_accept_and_retry(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """A failed approval with no queue successor rolls back and stays retryable."""
    app, fake, hub, coordinator, db_engine = await _build_coordinator()
    approval_b: asyncio.Task[dict[str, object]] | None = None
    disarm_commit: Callable[[], None] | None = None
    try:
        monkeypatch.setattr(coordinator, "_max_concurrent_turns", lambda: 1)
        broadcasts = _record_broadcasts(monkeypatch, hub)
        sessions = await _create_sessions(app, 3)
        session_a, session_b, session_c = (session["id"] for session in sessions)
        plan_a = await seed_pending_plan_async(session_a, "gate-a")
        plan_b = await seed_pending_plan_async(session_b, "gate-b")
        await coordinator.approve_plan(session_a, plan_a)
        assert await asyncio.to_thread(fake.wait_started, "gate-a", 5.0)

        commit_entered, commit_release, disarm_commit = _install_commit_failure(
            monkeypatch,
        )
        approval_b = asyncio.create_task(
            coordinator.approve_plan(session_b, plan_b),
        )
        await asyncio.wait_for(commit_entered.wait(), timeout=5.0)
        turn_b = coordinator._queue[0]  # noqa: SLF001
        assert turn_b.pending is True
        commit_release.set()
        with pytest.raises(ApiError) as exc_info:
            await asyncio.wait_for(approval_b, timeout=5.0)
        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "internal_error"
        assert coordinator._queue == deque()  # noqa: SLF001
        assert turn_b.pending is False
        assert session_b not in coordinator._active  # noqa: SLF001
        assert session_a in coordinator._active  # noqa: SLF001
        assert coordinator._generating_count == 1  # noqa: SLF001
        assert [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ] == []
        assert turn_b.task is None
        assert _frames_for_session(broadcasts, session_b) == []
        assert coordinator._accepting == 0  # noqa: SLF001
        assert session_b not in coordinator._session_locks  # noqa: SLF001
        assert session_b not in hub._session_locks  # noqa: SLF001
        assert session_b not in hub._progress_snapshots  # noqa: SLF001
        assert session_b not in hub._activity_snapshots  # noqa: SLF001
        assert session_b not in hub._active_turn_ids  # noqa: SLF001
        row_b = await get_session_row_async(session_b)
        assert row_b["status"] == "awaiting_plan"
        assert row_b["last_error"] is None
        turns_b, messages_b = await _get_session_turns_and_messages(app, session_b)
        assert [(turn["kind"], turn["status"]) for turn in turns_b] == [
            ("planning", "completed"),
        ]
        assert turns_b[0]["plan"]["plan_id"] == plan_b
        assert turns_b[0]["plan"]["status"] == "pending"
        assert messages_b == []

        # A next accept while A is still running queues behind the active slot.
        assert await coordinator.handle_user_message(session_c, "gate-c", None) is None
        turn_c = coordinator._active[session_c]  # noqa: SLF001
        assert turn_c.state == "queued"
        assert turn_c.pending is False
        assert [
            turn.session_id
            for turn in coordinator._queue  # noqa: SLF001
        ] == [session_c]
        assert (await get_session_row_async(session_c))["status"] == "queued"
        assert not await _wait_started(fake, "gate-c", timeout=0.1)

        fake.release("gate-a")
        await _wait_until(
            lambda: (
                session_a not in coordinator._active  # noqa: SLF001
                and turn_c.state == "generating"
            ),
            timeout=5.0,
        )
        assert await asyncio.to_thread(fake.wait_started, "gate-c", 5.0)
        runs_c = [
            request for request in fake.run_requests if "gate-c" in request.prompt
        ]
        assert len(runs_c) == 1
        fake.release("gate-c")
        await _wait_until(
            lambda: session_c not in coordinator._active,  # noqa: SLF001
            timeout=5.0,
        )
        assert (await get_session_row_async(session_c))["status"] == "awaiting_plan"
        turns_c, messages_c = await _get_session_turns_and_messages(app, session_c)
        assert [(turn["kind"], turn["status"]) for turn in turns_c] == [
            ("planning", "completed"),
        ]
        assert [message["role"] for message in messages_c] == ["user", "assistant"]

        # Retrying B's approval after the failure succeeds exactly once.
        result_b = await coordinator.approve_plan(session_b, plan_b)
        assert result_b["status"] == "generating"
        assert await asyncio.to_thread(fake.wait_started, "gate-b", 5.0)
        runs_b = [
            request for request in fake.run_requests if "gate-b" in request.prompt
        ]
        assert len(runs_b) == 1
        execution_turn_b = runs_b[0].turn_id
        fake.release("gate-b")
        await _wait_until(
            lambda: session_b not in coordinator._active,  # noqa: SLF001
            timeout=5.0,
        )
        assert (await get_session_row_async(session_b))["status"] == "idle"
        turns_b, messages_b = await _get_session_turns_and_messages(app, session_b)
        assert [(turn["kind"], turn["status"]) for turn in turns_b] == [
            ("planning", "completed"),
            ("execution", "completed"),
        ]
        assert turns_b[0]["plan"]["status"] == "approved"
        assert [message["role"] for message in messages_b] == ["user", "assistant"]
        assert turn_finished_count(broadcasts, execution_turn_b) == 1
    finally:
        if disarm_commit is not None:
            disarm_commit()
        if approval_b is not None and not approval_b.done():
            approval_b.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await approval_b
        fake.release("gate-a")
        fake.release("gate-b")
        fake.release("gate-c")
        await coordinator.shutdown()
        await db_engine.dispose()
