"""Lifespan shutdown tests for best-effort usage persistence tasks."""

import asyncio
import gc

import pytest
from pytest import MonkeyPatch

import atoms_backend.services.usage as usage_module
import atoms_backend.web.lifespan as lifespan_module
from atoms_backend.web.lifespan import lifespan_setup
from tests.feature_helpers import make_feature_app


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
