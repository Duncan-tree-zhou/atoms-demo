"""Shared helpers for issue #121 usage, route config, and alias tests."""

import asyncio
import contextlib
import socket
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import DEFAULT_TEMPLATE_DIR, settings
from atoms_backend.web.application import get_app
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import (
    authenticated_async_client,
    current_admin_account,
    mint_session_for_user,
)
from tests.fakes import FakeEngine
from tests.test_publish import FakePublishClient
from tests.ws_helpers import prepare_test_database_async

WORKER_TOKEN = "worker-gateway-token-for-tests-121"  # noqa: S105
REAL_KEY = "real-provider-key-for-tests-only-121"


class ChunkedAsyncStream(httpx.AsyncByteStream):
    """Async response stream yielding exact byte chunks with scripted events."""

    def __init__(
        self,
        chunks: list[bytes],
        *,
        fail_after: int | None = None,
        delay_seconds: float = 0.0,
        gate: asyncio.Event | None = None,
    ) -> None:
        self._chunks = chunks
        self._fail_after = fail_after
        self._delay = delay_seconds
        self._gate = gate
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Yield the scripted chunks in order."""
        for index, chunk in enumerate(self._chunks):
            if self._gate is not None and index == 0:
                await self._gate.wait()
            if self._delay:
                await asyncio.sleep(self._delay)
            if self._fail_after is not None and index >= self._fail_after:
                raise httpx.ReadError("simulated stream abort")
            yield chunk

    async def aclose(self) -> None:
        """Mark the simulated stream closed."""
        self.closed = True


def configure_gateway(monkeypatch: MonkeyPatch) -> None:
    """Configure deterministic gateway settings without real secrets."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    monkeypatch.setattr(settings, "deepseek_api_key", REAL_KEY)
    monkeypatch.setattr(settings, "deepseek_base_url", "http://upstream.test")
    monkeypatch.setattr(settings, "deepseek_anthropic_base_url", None)
    monkeypatch.setattr(settings, "public_origin", "https://atoms.treezh.com")


def install_upstream(app: FastAPI, handler: Any) -> None:
    """Install a mock upstream transport into the app state."""
    app.state.llm_transport = httpx.MockTransport(handler)


async def make_feature_app() -> tuple[FastAPI, FakePublishClient]:
    """Build an app prepared for real committed database tests."""
    await prepare_test_database_async()
    app = get_app()
    app.state.turn_engine = FakeEngine()
    publish_client = FakePublishClient(app.state.workspace_service)
    app.state.publish_client = publish_client
    return app, publish_client


@contextlib.asynccontextmanager
async def feature_client(
    *,
    timeout: float = 5.0,
    as_admin: bool = False,
) -> AsyncIterator[tuple[FastAPI, AsyncClient, FakePublishClient]]:
    """Yield a real-lifespan app, authenticated client, and fake publish client."""
    app, publish_client = await make_feature_app()
    token = mint_session_for_user(current_admin_account()) if as_admin else None
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            token=token,
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=timeout,
        ) as client,
    ):
        yield app, client, publish_client


async def poll_until_async(
    predicate: Any,
    *,
    timeout: float = 5.0,
    interval: float = 0.02,
) -> Any:
    """Poll an async predicate until truthy or timeout."""
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = await predicate()
        if last:
            return last
        await asyncio.sleep(interval)
    raise AssertionError(f"Condition not met before timeout; last={last!r}")


def free_port() -> int:
    """Return a currently-free loopback TCP port (diagnostic helper)."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def make_workspace_service(data_dir: Any) -> WorkspaceService:
    """Build a workspace service using the real starter template."""
    return WorkspaceService(data_dir=data_dir, template_dir=DEFAULT_TEMPLATE_DIR)
