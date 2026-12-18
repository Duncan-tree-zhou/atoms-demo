"""Tests for request body buffering and streaming-safe disconnect behavior."""

import asyncio
import json
from typing import Any

from pytest import MonkeyPatch

from atoms_backend.settings import settings
from atoms_backend.web.middleware import BodySizeLimitMiddleware


async def _run_middleware(
    messages: list[dict[str, Any]],
    inner: Any,
) -> list[dict[str, Any]]:
    """Run the middleware with a scripted ASGI receive channel."""
    sent: list[dict[str, Any]] = []
    index = 0

    async def receive() -> dict[str, Any]:
        nonlocal index
        if index < len(messages):
            message = messages[index]
            index += 1
            return message
        await asyncio.sleep(5)
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/sessions",
        "headers": [],
    }
    await BodySizeLimitMiddleware(inner)(scope, receive, send)
    return sent


async def test_middleware_delegates_receive_after_buffering_body() -> None:
    """After buffering, later receive() calls must not fabricate disconnect."""
    seen: list[dict[str, Any]] = []

    async def inner(_scope: Any, receive: Any, _send: Any) -> None:
        first = await receive()
        seen.append(first)
        second = await asyncio.wait_for(receive(), timeout=0.2)
        seen.append(second)

    messages: list[dict[str, Any]] = [
        {"type": "http.request", "body": b'{"title":"x"}', "more_body": False},
        {"type": "http.disconnect"},
    ]
    await _run_middleware(messages, inner)
    assert seen[0] == {
        "type": "http.request",
        "body": b'{"title":"x"}',
        "more_body": False,
    }
    assert seen[1] == {"type": "http.disconnect"}


async def test_middleware_returns_413_envelope_for_oversized_body(
    monkeypatch: MonkeyPatch,
) -> None:
    """Oversized buffered bodies return the 413 error envelope."""
    monkeypatch.setattr(settings, "max_request_body_bytes", 10)
    called = False

    async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal called
        called = True

    messages: list[dict[str, Any]] = [
        {"type": "http.request", "body": b"x" * 11, "more_body": False},
    ]
    sent = await _run_middleware(messages, inner)
    assert called is False
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 413
    body = sent[1]["body"]
    assert json.loads(body)["error"]["code"] == "payload_too_large"
