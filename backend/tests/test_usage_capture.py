"""Provider-aware token usage capture tests for the internal model gateway."""

import asyncio
import contextlib
import json
import logging
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from sqlalchemy import func, select

from atoms_backend.db.models.session_model import SessionUsage
from atoms_backend.services.usage import (
    TokenUsage,
    drain_usage_tasks,
    record_usage,
)
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import authenticated_async_client
from tests.feature_helpers import (
    REAL_KEY,
    WORKER_TOKEN,
    ChunkedAsyncStream,
    configure_gateway,
    install_upstream,
    make_feature_app,
)


def _sse(events: list[tuple[str | None, Any]]) -> bytes:
    """Encode named/anonymous SSE events as UTF-8 bytes."""
    parts: list[bytes] = []
    for event_name, payload in events:
        text = payload if isinstance(payload, str) else json.dumps(payload)
        prefix = f"event: {event_name}\n" if event_name else ""
        parts.append(f"{prefix}data: {text}\n\n".encode())
    return b"".join(parts)


def _split_chunks(data: bytes, sizes: list[int]) -> list[bytes]:
    """Split bytes at deterministic boundaries including mid-UTF-8 bytes."""
    chunks: list[bytes] = []
    offset = 0
    index = 0
    while offset < len(data):
        size = sizes[index % len(sizes)]
        chunks.append(data[offset : offset + size])
        offset += size
        index += 1
    return chunks


async def _create_session(client: AsyncClient) -> str:
    response = await client.post("/api/sessions", json={})
    assert response.status_code == 201
    return str(response.json()["id"])


async def _usage_entry(client: AsyncClient, session_id: str) -> dict[str, Any]:
    response = await client.get("/api/usage/sessions")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    entries = response.json()["sessions"]
    return next(item for item in entries if item["session_id"] == session_id)


async def _gateway_usage(
    app: FastAPI,
    session_id: str,
) -> dict[str, Any]:
    """Read one session's usage via GET /api/usage/sessions."""
    async with authenticated_async_client(
        transport=ASGITransport(app=app),
        base_url="http://test",
        timeout=5.0,
    ) as client:
        return await _usage_entry(client, session_id)


def _worker_headers() -> dict[str, str]:
    return {
        "content-type": "application/json",
        "x-api-key": WORKER_TOKEN,
    }


@pytest.mark.anyio
async def test_gateway_captures_non_streaming_anthropic_and_openai_usage(
    monkeypatch: MonkeyPatch,
) -> None:
    """Non-streaming provider usage shapes are normalized and summed."""
    configure_gateway(monkeypatch)
    app, _publish = await make_feature_app()
    captured: list[httpx.Request] = []
    anthropic_body = json.dumps(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": "Hello"}],
            "usage": {
                "input_tokens": 12,
                "cache_creation_input_tokens": 3,
                "cache_read_input_tokens": 4,
                "output_tokens": 5,
            },
        },
    ).encode()
    openai_body = json.dumps(
        {
            "id": "chatcmpl_1",
            "choices": [{"message": {"content": "Hi"}}],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "prompt_cache_hit_tokens": 40,
            },
        },
    ).encode()

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path.endswith("/anthropic/v1/messages"):
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=anthropic_body,
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=openai_body,
        )

    install_upstream(app, handler)
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = await _create_session(client)
        messages_payload = json.dumps(
            {
                "model": "deepseek-flash",
                "messages": [{"role": "user", "content": "secret prompt"}],
                "stream": False,
            },
        ).encode()
        response = await client.post(
            f"/internal/llm/sessions/{session_id}/v1/messages",
            content=messages_payload,
            headers=_worker_headers(),
        )
        assert response.status_code == 200
        assert response.content == anthropic_body
        assert response.headers["content-type"].startswith("application/json")
        assert REAL_KEY not in response.text
        assert WORKER_TOKEN not in response.text
        upstream = captured[0]
        assert str(upstream.url) == ("http://upstream.test/anthropic/v1/messages")
        assert upstream.headers["x-api-key"] == REAL_KEY
        assert WORKER_TOKEN not in upstream.headers.values()
        assert upstream.content == messages_payload
        await drain_usage_tasks(app)
        usage = await _usage_entry(client, session_id)
        assert usage["input_tokens"] == 19
        assert usage["output_tokens"] == 5
        assert usage["cached_input_tokens"] == 4
        assert usage["total_tokens"] == 24
        assert usage["request_count"] == 1
        assert usage["last_used_at"].endswith("Z")
        assert usage["by_provider"] == [
            {
                "provider": "deepseek",
                "input_tokens": 19,
                "output_tokens": 5,
                "cached_input_tokens": 4,
                "total_tokens": 24,
                "request_count": 1,
                "last_used_at": usage["last_used_at"],
            },
        ]

        chat_payload = json.dumps(
            {
                "model": "deepseek-flash",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": False,
            },
        ).encode()
        chat = await client.post(
            f"/internal/llm/sessions/{session_id}/v1/chat/completions",
            content=chat_payload,
            headers=_worker_headers(),
        )
        assert chat.status_code == 200
        assert chat.content == openai_body
        assert captured[1].headers["authorization"] == f"Bearer {REAL_KEY}"
        assert captured[1].content == chat_payload
        await drain_usage_tasks(app)
        usage2 = await _usage_entry(client, session_id)
        assert usage2["input_tokens"] == 119
        assert usage2["output_tokens"] == 25
        assert usage2["cached_input_tokens"] == 44
        assert usage2["total_tokens"] == 144
        assert usage2["request_count"] == 2
        assert len(usage2["by_provider"]) == 1


@pytest.mark.anyio
async def test_gateway_streaming_anthropic_chunk_splits_and_no_double_count(
    monkeypatch: MonkeyPatch,
) -> None:
    """Anthropic SSE usage passes through unchanged across arbitrary chunks."""
    configure_gateway(monkeypatch)
    app, _publish = await make_feature_app()
    sse_body = _sse(
        [
            (
                "message_start",
                {
                    "type": "message_start",
                    "message": {
                        "id": "msg_stream",
                        "type": "message",
                        "role": "assistant",
                        "content": [],
                        "usage": {
                            "input_tokens": 12,
                            "cache_creation_input_tokens": 3,
                            "cache_read_input_tokens": 4,
                            "output_tokens": 0,
                        },
                    },
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "héllo"},
                },
            ),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn"},
                    "usage": {
                        "input_tokens": 12,
                        "cache_creation_input_tokens": 3,
                        "cache_read_input_tokens": 4,
                        "output_tokens": 9,
                    },
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ],
    )
    chunks = _split_chunks(sse_body, [1, 2, 3, 5, 1, 13, 2, 7])
    captured: list[httpx.Request] = []
    stream = ChunkedAsyncStream(chunks)

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=stream,
        )

    install_upstream(app, handler)
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = await _create_session(client)
        payload = b'{"model":"deepseek-flash","stream":true,"messages":[]}'
        response = await client.post(
            f"/internal/llm/sessions/{session_id}/v1/messages",
            content=payload,
            headers=_worker_headers(),
        )
        assert response.status_code == 200
        assert response.content == sse_body
        assert response.headers["content-type"].startswith("text/event-stream")
        assert REAL_KEY not in response.text
        assert captured[0].content == payload
        await drain_usage_tasks(app)
        usage = await _usage_entry(client, session_id)
        assert usage["input_tokens"] == 19
        assert usage["output_tokens"] == 9
        assert usage["cached_input_tokens"] == 4
        assert usage["total_tokens"] == 28
        assert usage["request_count"] == 1
        assert stream.closed


@pytest.mark.anyio
async def test_gateway_streaming_openai_injects_include_usage_transparently(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """OpenAI streams request final usage without changing visible chunks."""
    configure_gateway(monkeypatch)
    app, _publish = await make_feature_app()
    sse_body = _sse(
        [
            (
                None,
                {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "choices": [{"delta": {"content": "Hi"}}],
                    "usage": None,
                },
            ),
            (
                None,
                {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "choices": [{"delta": {}, "finish_reason": "stop"}],
                    "usage": {
                        "prompt_tokens": 80,
                        "completion_tokens": 7,
                        "prompt_cache_hit_tokens": 30,
                    },
                },
            ),
            (None, "[DONE]"),
        ],
    )
    chunks = _split_chunks(sse_body, [1, 4, 2, 11, 3])
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        request_json = json.loads(request.content) if request.content else {}
        if request_json.get("stream") is False:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "c2",
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 80,
                            "completion_tokens": 7,
                            "prompt_cache_hit_tokens": 30,
                        },
                    },
                ).encode(),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=ChunkedAsyncStream(chunks),
        )

    install_upstream(app, handler)
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = await _create_session(client)
        payload = json.dumps(
            {
                "model": "deepseek-flash",
                "stream": True,
                "messages": [{"role": "user", "content": "hi"}],
                "extra": {"keep": True},
            },
        ).encode()
        response = await client.post(
            f"/internal/llm/sessions/{session_id}/v1/chat/completions",
            content=payload,
            headers=_worker_headers(),
        )
        assert response.status_code == 200
        assert response.content == sse_body
        upstream_json = json.loads(captured[0].content)
        assert upstream_json["stream_options"] == {"include_usage": True}
        assert upstream_json["extra"] == {"keep": True}
        assert upstream_json["messages"] == [
            {"role": "user", "content": "hi"},
        ]
        assert upstream_json["model"] == "deepseek-flash"
        await drain_usage_tasks(app)
        usage = await _usage_entry(client, session_id)
        assert usage["input_tokens"] == 80
        assert usage["output_tokens"] == 7
        assert usage["cached_input_tokens"] == 30
        assert usage["total_tokens"] == 87
        assert usage["request_count"] == 1

        # Already-requested include_usage keeps the exact upstream body bytes.
        already = json.dumps(
            {
                "model": "deepseek-flash",
                "stream": True,
                "stream_options": {"include_usage": True, "x": 1},
                "messages": [{"role": "user", "content": "hi"}],
            },
        ).encode()
        second = await client.post(
            f"/internal/llm/sessions/{session_id}/v1/chat/completions",
            content=already,
            headers=_worker_headers(),
        )
        assert second.status_code == 200
        assert captured[1].content == already
        await drain_usage_tasks(app)
        usage2 = await _usage_entry(client, session_id)
        assert usage2["request_count"] == 2
        assert usage2["input_tokens"] == 160

        # include_usage false is overridden true while preserving other keys.
        forced = json.dumps(
            {
                "model": "deepseek-flash",
                "stream": True,
                "stream_options": {"include_usage": False, "keep": "yes"},
                "messages": [],
            },
        ).encode()
        third = await client.post(
            f"/internal/llm/sessions/{session_id}/v1/chat/completions",
            content=forced,
            headers=_worker_headers(),
        )
        assert third.status_code == 200
        forced_json = json.loads(captured[2].content)
        assert forced_json["stream_options"] == {
            "include_usage": True,
            "keep": "yes",
        }
        await drain_usage_tasks(app)
        usage3 = await _usage_entry(client, session_id)
        assert usage3["request_count"] == 3

        # Non-streaming and malformed bodies are forwarded unchanged.
        non_stream = json.dumps(
            {"model": "deepseek-flash", "stream": False, "messages": []},
        ).encode()
        fourth = await client.post(
            f"/internal/llm/sessions/{session_id}/v1/chat/completions",
            content=non_stream,
            headers=_worker_headers(),
        )
        assert fourth.status_code == 200
        assert captured[3].content == non_stream
        await drain_usage_tasks(app)
        usage_non_stream = await _usage_entry(client, session_id)
        assert usage_non_stream["request_count"] == 4

        # Unscoped legacy OpenAI streaming route is not modified.
        legacy = json.dumps(
            {"model": "deepseek-flash", "stream": True, "messages": []},
        ).encode()
        fifth = await client.post(
            "/internal/llm/v1/chat/completions",
            content=legacy,
            headers=_worker_headers(),
        )
        assert fifth.status_code == 200
        assert captured[4].content == legacy
        await drain_usage_tasks(app)
        usage4 = await _usage_entry(client, session_id)
        assert usage4["request_count"] == 4


@pytest.mark.anyio
async def test_gateway_failed_aborted_and_no_usage_calls_not_counted(  # noqa: C901
    monkeypatch: MonkeyPatch,
) -> None:
    """Upstream errors, incomplete streams, and missing usage are not stored."""
    configure_gateway(monkeypatch)
    app, _publish = await make_feature_app()
    mode = {"value": "error"}

    async def handler(_request: httpx.Request) -> httpx.Response:  # noqa: PLR0911
        current = mode["value"]
        if current == "error":
            return httpx.Response(
                500,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "error": {"message": "boom"},
                        "usage": {"prompt_tokens": 9, "completion_tokens": 9},
                    },
                ).encode(),
            )
        if current == "no_usage":
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=b'{"id":"x","choices":[]}',
            )
        if current == "anthropic_incomplete":
            sse = _sse(
                [
                    (
                        "message_start",
                        {
                            "type": "message_start",
                            "message": {
                                "usage": {
                                    "input_tokens": 5,
                                    "output_tokens": 0,
                                    "cache_read_input_tokens": 1,
                                },
                            },
                        },
                    ),
                ],
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=ChunkedAsyncStream([sse]),
            )
        if current == "openai_incomplete":
            sse = _sse(
                [
                    (
                        None,
                        {
                            "choices": [],
                            "usage": {
                                "prompt_tokens": 5,
                                "completion_tokens": 2,
                                "prompt_cache_hit_tokens": 1,
                            },
                        },
                    ),
                ],
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=ChunkedAsyncStream([sse]),
            )
        if current == "sse_error":
            sse = _sse(
                [
                    (
                        "message_start",
                        {
                            "type": "message_start",
                            "message": {
                                "usage": {
                                    "input_tokens": 5,
                                    "output_tokens": 0,
                                },
                            },
                        },
                    ),
                    (
                        "error",
                        {"type": "error", "error": {"type": "api_error"}},
                    ),
                    ("message_stop", {"type": "message_stop"}),
                ],
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=ChunkedAsyncStream([sse]),
            )
        if current == "stream_raise":
            partial = _sse(
                [
                    (
                        None,
                        {
                            "choices": [],
                            "usage": {
                                "prompt_tokens": 5,
                                "completion_tokens": 2,
                            },
                        },
                    ),
                ],
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=ChunkedAsyncStream([partial], fail_after=0),
            )
        if current == "stop_no_usage":
            sse = _sse([("message_stop", {"type": "message_stop"})])
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=ChunkedAsyncStream([sse]),
            )
        raise AssertionError(current)

    install_upstream(app, handler)
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = await _create_session(client)

        async def post(mode_name: str, *, path: str = "messages") -> Any:
            mode["value"] = mode_name
            return await client.post(
                f"/internal/llm/sessions/{session_id}/v1/{path}",
                content=b'{"model":"deepseek-flash","stream":true}',
                headers=_worker_headers(),
            )

        error_response = await post("error")
        assert error_response.status_code == 500
        assert b"boom" in error_response.content
        no_usage = await post("no_usage")
        assert no_usage.status_code == 200
        assert no_usage.json() == {"id": "x", "choices": []}
        for name in (
            "anthropic_incomplete",
            "openai_incomplete",
            "sse_error",
            "stream_raise",
            "stop_no_usage",
        ):
            response = None
            with contextlib.suppress(httpx.HTTPError):
                response = await post(name)
            if response is not None:
                assert response.status_code == 200
        await drain_usage_tasks(app)
        usage = await _usage_entry(client, session_id)
        assert usage["input_tokens"] == 0
        assert usage["output_tokens"] == 0
        assert usage["cached_input_tokens"] == 0
        assert usage["total_tokens"] == 0
        assert usage["request_count"] == 0
        assert usage["last_used_at"] is None
        assert usage["by_provider"] == []


class _BlockingFailingFactory:
    """Async session factory context manager that blocks then raises."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    def __call__(self) -> "_BlockingFailingFactory":
        return self

    async def __aenter__(self) -> Any:
        self.entered.set()
        await self.release.wait()
        raise RuntimeError("db-secret-detail-do-not-log")

    async def __aexit__(self, *_args: object) -> bool:
        return False


@pytest.mark.anyio
async def test_gateway_usage_persistence_failure_never_affects_response(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A slow/failing DB write does not delay or alter the model response."""
    configure_gateway(monkeypatch)
    app, _publish = await make_feature_app()
    sse_body = _sse(
        [
            (
                "message_start",
                {
                    "type": "message_start",
                    "message": {
                        "usage": {
                            "input_tokens": 10,
                            "output_tokens": 0,
                            "cache_read_input_tokens": 2,
                        },
                    },
                },
            ),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 4,
                        "cache_read_input_tokens": 2,
                    },
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ],
    )
    fail_mode = {"value": False}

    async def handler(_request: httpx.Request) -> httpx.Response:
        if fail_mode["value"]:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=b'{"usage":{"prompt_tokens":1,"completion_tokens":1}}',
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=ChunkedAsyncStream(_split_chunks(sse_body, [3, 5, 2])),
        )

    install_upstream(app, handler)
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = await _create_session(client)
        blocking_factory = _BlockingFailingFactory()
        original_factory = app.state.db_session_factory
        app.state.db_session_factory = blocking_factory
        with caplog.at_level(logging.WARNING):
            streamed = await client.post(
                f"/internal/llm/sessions/{session_id}/v1/messages",
                content=(
                    b'{"model":"deepseek-flash","stream":true,'
                    b'"messages":[{"role":"user","content":"secret prompt"}]}'
                ),
                headers=_worker_headers(),
            )
            assert streamed.status_code == 200
            assert streamed.content == sse_body
            assert await asyncio.wait_for(
                blocking_factory.entered.wait(),
                timeout=1.0,
            )
            assert not blocking_factory.release.is_set()
            blocking_factory.release.set()
            await drain_usage_tasks(app)
            fail_mode["value"] = True
            non_streamed = await client.post(
                f"/internal/llm/sessions/{session_id}/v1/chat/completions",
                content=b'{"model":"deepseek-flash","stream":false}',
                headers=_worker_headers(),
            )
            assert non_streamed.status_code == 200
            assert non_streamed.content == (
                b'{"usage":{"prompt_tokens":1,"completion_tokens":1}}'
            )
            await drain_usage_tasks(app)
        app.state.db_session_factory = original_factory
        combined_logs = caplog.text
        assert "db-secret-detail-do-not-log" not in combined_logs
        assert REAL_KEY not in combined_logs
        assert WORKER_TOKEN not in combined_logs
        assert "secret prompt" not in combined_logs
        # The failed persistence never created a row.
        usage = await _usage_entry(client, session_id)
        assert usage["request_count"] == 0
        assert usage["by_provider"] == []


@pytest.mark.anyio
async def test_gateway_session_attribution_and_spoof_protection(
    monkeypatch: MonkeyPatch,
) -> None:
    """Calls attribute only to the session whose token path was used."""
    configure_gateway(monkeypatch)
    app, _publish = await make_feature_app()
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path.endswith("/messages"):
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=(
                    b'{"type":"message","usage":{"input_tokens":1,'
                    b'"output_tokens":2,"cache_read_input_tokens":0}}'
                ),
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=(
                b'{"choices":[],"usage":{"prompt_tokens":3,'
                b'"completion_tokens":4,"prompt_cache_hit_tokens":1}}'
            ),
        )

    install_upstream(app, handler)
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_a = await _create_session(client)
        session_b = await _create_session(client)
        response_a = await client.post(
            f"/internal/llm/sessions/{session_a}/v1/messages",
            content=b'{"model":"deepseek-flash","stream":false}',
            headers=_worker_headers(),
        )
        assert response_a.status_code == 200
        response_b = await client.post(
            f"/internal/llm/sessions/{session_b}/v1/chat/completions",
            content=b'{"model":"deepseek-flash","stream":false}',
            headers=_worker_headers(),
        )
        assert response_b.status_code == 200
        await drain_usage_tasks(app)
        usage_a = await _usage_entry(client, session_a)
        usage_b = await _usage_entry(client, session_b)
        assert usage_a["input_tokens"] == 1
        assert usage_a["output_tokens"] == 2
        assert usage_a["request_count"] == 1
        assert usage_b["input_tokens"] == 3
        assert usage_b["output_tokens"] == 4
        assert usage_b["request_count"] == 1

        # Session-scoped gateway without/with wrong worker token is denied
        # before upstream contact, even with a logged-in console cookie.
        before = len(captured)
        no_token = await client.post(
            f"/internal/llm/sessions/{session_a}/v1/messages",
            content=b"{}",
            headers={"content-type": "application/json"},
        )
        assert no_token.status_code == 401
        assert no_token.json()["error"]["code"] == "unauthorized"
        wrong = await client.post(
            f"/internal/llm/sessions/{session_a}/v1/messages",
            content=b"{}",
            headers={
                "content-type": "application/json",
                "x-api-key": "wrong-token",
            },
        )
        assert wrong.status_code == 401
        malformed = await client.post(
            "/internal/llm/sessions/not-a-uuid/v1/messages",
            content=b"{}",
            headers=_worker_headers(),
        )
        assert malformed.status_code == 400
        assert malformed.json()["error"]["code"] == "invalid_request"
        uppercase = await client.post(
            f"/internal/llm/sessions/{session_a.upper()}/v1/messages",
            content=b"{}",
            headers=_worker_headers(),
        )
        assert uppercase.status_code == 400
        assert len(captured) == before

        # Unscoped legacy calls never attribute usage to any session.
        legacy = await client.post(
            "/internal/llm/v1/messages",
            content=b'{"model":"deepseek-flash"}',
            headers=_worker_headers(),
        )
        assert legacy.status_code == 200
        await drain_usage_tasks(app)
        assert (await _usage_entry(client, session_a))["request_count"] == 1
        assert (await _usage_entry(client, session_b))["request_count"] == 1

        # Unknown but valid session id still proxies; FK failure is swallowed.
        unknown = str(uuid.uuid4())
        unknown_response = await client.post(
            f"/internal/llm/sessions/{unknown}/v1/messages",
            content=b'{"model":"deepseek-flash"}',
            headers=_worker_headers(),
        )
        assert unknown_response.status_code == 200
        await drain_usage_tasks(app)
        all_usage = (await client.get("/api/usage/sessions")).json()
        assert all(
            uid != unknown
            for uid in (item["session_id"] for item in all_usage["sessions"])
        )


@pytest.mark.anyio
async def test_usage_atomic_increments_under_concurrency_and_provider_dimension(
    monkeypatch: MonkeyPatch,
) -> None:
    """Concurrent increments are atomic and provider rows stay separate."""
    configure_gateway(monkeypatch)
    app, _publish = await make_feature_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = await _create_session(client)
        factory = app.state.db_session_factory
        parsed = uuid.UUID(session_id)

        async def record_one(index: int) -> None:
            async with factory() as db:
                await record_usage(
                    db,
                    session_id=parsed,
                    provider="deepseek",
                    usage=TokenUsage(
                        input_tokens=100 + index,
                        output_tokens=10,
                        cached_input_tokens=5,
                    ),
                )

        await asyncio.gather(*(record_one(index) for index in range(10)))
        async with factory() as db:
            await record_usage(
                db,
                session_id=parsed,
                provider="future-provider",
                usage=TokenUsage(
                    input_tokens=7,
                    output_tokens=3,
                    cached_input_tokens=1,
                ),
            )
            row_count = await db.scalar(
                select(func.count())
                .select_from(SessionUsage)
                .where(SessionUsage.session_id == parsed),
            )
            assert row_count == 2
        await drain_usage_tasks(app)
        usage = await _usage_entry(client, session_id)
        expected_input = sum(100 + index for index in range(10)) + 7
        assert usage["input_tokens"] == expected_input
        assert usage["output_tokens"] == 103
        assert usage["cached_input_tokens"] == 51
        assert usage["total_tokens"] == expected_input + 103
        assert usage["request_count"] == 11
        providers = [entry["provider"] for entry in usage["by_provider"]]
        assert providers == ["deepseek", "future-provider"]
        assert usage["by_provider"][0]["request_count"] == 10
        assert usage["by_provider"][1]["request_count"] == 1
        assert (
            sum(entry["input_tokens"] for entry in usage["by_provider"])
            == usage["input_tokens"]
        )


def test_real_harness_uses_session_scoped_messages_request_path(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """The actual DeepSeek Harness client calls the session-scoped path."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from deepseek_harness import DeepSeekHarness

    from tests.test_report_progress_sdk import (
        FAKE_MODEL,
        FAKE_TOKEN,
        _clear_proxy_env,
        _text_chunks,
    )

    _clear_proxy_env(monkeypatch)
    captured: list[tuple[str, dict[str, Any]]] = []
    session_id = str(uuid.uuid4())

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            body = json.loads(self.rfile.read(length))
            captured.append((self.path, body))
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for chunk in _text_chunks("ok"):
                self.wfile.write(
                    f"event: {chunk['type']}\ndata: {json.dumps(chunk)}\n\n".encode(),
                )
            self.wfile.flush()

        def log_message(self, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        raw_host, raw_port = server.server_address[0], server.server_address[1]
        host = raw_host.decode() if isinstance(raw_host, bytes) else raw_host
        port = int(raw_port)
        base_url = f"http://{host}:{port}/internal/llm/sessions/{session_id}/v1"
        home = tmp_path / "runtime-home"
        (home / "tmp").mkdir(parents=True)
        (home / ".cache").mkdir()
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        env = {
            "DSH_HOME": str(home),
            "HOME": str(home),
            "TMPDIR": str(home / "tmp"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "DSH_TELEMETRY_DISABLED": "1",
            "DSH_PERMISSION_MODE": "danger-full-access",
            "DEEPSEEK_BASE_URL": base_url,
            "DEEPSEEK_API_KEY": FAKE_TOKEN,
        }
        with DeepSeekHarness(
            provider="deepseek-official",
            model=FAKE_MODEL,
            cwd=str(workspace),
            dsh_home=env["DSH_HOME"],
            env=env,
            api_key=FAKE_TOKEN,
            base_url=base_url,
            request_timeout_seconds=60,
        ) as harness:
            result = harness.run("Say hi", session_id=session_id)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert result.finish_reason == "completed"
    assert result.final_response == "ok"
    assert len(captured) == 1
    path, body = captured[0]
    assert path == f"/internal/llm/sessions/{session_id}/v1/messages"
    assert body["stream"] is True
    assert body["model"] == FAKE_MODEL
    assert isinstance(body["messages"], list) and body["messages"]
