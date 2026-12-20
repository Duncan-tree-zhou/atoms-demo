"""Tests for the dedicated bounded internal LLM gateway body limit (#93)."""

import asyncio
import gc
import json
import logging
import tracemalloc
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from pytest import MonkeyPatch

from atoms_backend.errors import is_internal_llm_path
from atoms_backend.settings import Settings, settings
from atoms_backend.web.middleware import BodySizeLimitMiddleware
from tests.auth_helpers import current_test_session_token

WORKER_TOKEN = "worker-gateway-token-for-tests"  # noqa: S105
_SESSION_LLM_V1 = "/internal/llm/sessions/11111111-1111-4111-8111-111111111111/v1"
REAL_KEY = "real-provider-key-for-tests-only"
RAW_TOO_LARGE_MESSAGE = "The request body is too large."


def _configure_gateway(monkeypatch: MonkeyPatch) -> None:
    """Set non-secret test values for gateway settings."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    monkeypatch.setattr(settings, "deepseek_api_key", REAL_KEY)
    monkeypatch.setattr(settings, "deepseek_base_url", "http://upstream.test")
    monkeypatch.setattr(settings, "deepseek_anthropic_base_url", None)


def _install_upstream(
    fastapi_app: FastAPI,
    handler: object,
) -> None:
    """Install a mock httpx transport into the app state."""
    fastapi_app.state.llm_transport = httpx.MockTransport(handler)  # type: ignore[arg-type]


async def _run_middleware(
    messages: list[dict[str, Any]],
    inner: Any,
    *,
    path: str = "/api/sessions",
    method: str = "POST",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Run the middleware with scripted ASGI messages and a receive counter."""
    sent: list[dict[str, Any]] = []
    index = 0
    calls = 0

    async def receive() -> dict[str, Any]:
        nonlocal index, calls
        calls += 1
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
        "method": method,
        "path": path,
        "headers": headers or [],
    }
    await BodySizeLimitMiddleware(inner)(scope, receive, send)
    return sent, calls


def _response_payload(sent: list[dict[str, Any]]) -> dict[str, Any]:
    """Decode the JSON body from recorded ASGI response messages."""
    body = b"".join(
        message.get("body", b"")
        for message in sent
        if message.get("type") == "http.response.body"
    )
    payload: dict[str, Any] = json.loads(body)
    return payload


def _response_start(sent: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the recorded http.response.start message."""
    return next(
        message for message in sent if message.get("type") == "http.response.start"
    )


def _capturing_inner(target: list[bytes]) -> Any:
    """Return an ASGI app that records the single delivered body chunk."""

    async def inner(_scope: Any, receive: Any, _send: Any) -> None:
        message = await receive()
        target.append(message.get("body", b""))

    return inner


def test_llm_body_limit_default_bounded_and_env_override(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Default is 16 MiB, env override works, and invalid bounds are rejected."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ATOMS_BACKEND_MAX_LLM_REQUEST_BODY_BYTES", raising=False)
    default = Settings()
    assert default.max_llm_request_body_bytes == 16_777_216
    assert default.max_request_body_bytes == 1_048_576

    monkeypatch.setenv("ATOMS_BACKEND_MAX_LLM_REQUEST_BODY_BYTES", "2097152")
    overridden = Settings()
    assert overridden.max_llm_request_body_bytes == 2_097_152
    assert overridden.max_request_body_bytes == 1_048_576

    for invalid in ("0", "-1", "67108865"):
        monkeypatch.setenv("ATOMS_BACKEND_MAX_LLM_REQUEST_BODY_BYTES", invalid)
        with pytest.raises(ValidationError):
            Settings()


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/internal/llm", True),
        ("/internal/llm/", True),
        ("/internal/llm/v1/messages", True),
        ("/internal/llm/v1/chat/completions", True),
        (f"{_SESSION_LLM_V1}/messages", True),
        (f"{_SESSION_LLM_V1}/chat/completions", True),
        ("/internal//llm/v1/messages", False),
        ("/internal/llm//v1/messages", False),
        ("/internal/llm/../worker/turns", False),
        ("/internal/llm/./v1/messages", False),
        ("/internal/llm/v1/messages/", False),
        ("/internal/llm/v1%2Fmessages", False),
        ("/internal/llm\\v1\\messages", False),
        ("/internal/llm-evil", False),
        ("/internal/llm-evil/v1/messages", False),
        ("/internal/llm_extra", False),
        ("/internal/llmx/v1/messages", False),
        ("/api/internal/llm/v1/messages", False),
        ("/internal/worker/turns", False),
        ("/api/sessions", False),
    ],
)
def test_internal_llm_path_helper_boundaries(path: str, expected: bool) -> None:
    """Only exact canonical /internal/llm and /internal/llm/<segments> match."""
    assert is_internal_llm_path(path) is expected


async def test_public_general_path_keeps_exact_1mib_envelope(
    monkeypatch: MonkeyPatch,
) -> None:
    """Public paths still use max_request_body_bytes and the frozen envelope."""
    monkeypatch.setattr(settings, "max_request_body_bytes", 16)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 1024)
    called = False

    async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal called
        called = True

    sent, _ = await _run_middleware(
        [{"type": "http.request", "body": b"x" * 17, "more_body": False}],
        inner,
    )
    assert called is False
    assert len(sent) == 2
    start = _response_start(sent)
    assert start["status"] == 413
    assert _response_payload(sent) == {
        "error": {
            "code": "payload_too_large",
            "message": RAW_TOO_LARGE_MESSAGE,
        },
    }
    headers = {name.lower(): value for name, value in start["headers"]}
    assert b"cache-control" not in headers


async def test_public_data_post_still_uses_16k_streaming_path(
    monkeypatch: MonkeyPatch,
) -> None:
    """Public data POSTs are not buffered by the global middleware limit."""
    monkeypatch.setattr(settings, "max_request_body_bytes", 10)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 1024)
    seen: list[dict[str, Any]] = []

    async def inner(_scope: Any, receive: Any, _send: Any) -> None:
        seen.append(await receive())

    payload = b'{"a":1,"b":2}'
    path = f"/api/public/sessions/{uuid.uuid4()}/data/submissions"
    sent, _ = await _run_middleware(
        [{"type": "http.request", "body": payload, "more_body": False}],
        inner,
        path=path,
    )
    assert sent == []
    assert seen == [
        {"type": "http.request", "body": payload, "more_body": False},
    ]


async def test_internal_llm_path_uses_dedicated_limit(
    monkeypatch: MonkeyPatch,
) -> None:
    """LLM paths use max_llm_request_body_bytes instead of the 1 MiB cap."""
    monkeypatch.setattr(settings, "max_request_body_bytes", 16)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 64)
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    seen: list[bytes] = []

    async def inner(_scope: Any, receive: Any, _send: Any) -> None:
        message = await receive()
        seen.append(message.get("body", b""))
        assert message.get("more_body") is False

    headers = [
        (b"content-type", b"application/json"),
        (b"x-api-key", WORKER_TOKEN.encode()),
    ]
    body = b"x" * 50
    sent, _ = await _run_middleware(
        [{"type": "http.request", "body": body, "more_body": False}],
        inner,
        path="/internal/llm/v1/messages",
        headers=headers,
    )
    assert sent == []
    assert seen == [body]

    oversized = b"x" * 65
    sent, _ = await _run_middleware(
        [{"type": "http.request", "body": oversized, "more_body": False}],
        inner,
        path="/internal/llm/v1/messages",
        headers=headers,
    )
    assert len(seen) == 1
    start = _response_start(sent)
    assert start["status"] == 413
    assert _response_payload(sent)["error"]["code"] == "payload_too_large"
    response_headers = {name.lower(): value for name, value in start["headers"]}
    assert b"cache-control" not in response_headers


async def test_internal_llm_lookalike_paths_keep_public_limit(
    monkeypatch: MonkeyPatch,
) -> None:
    """Lookalike paths keep the public 1 MiB cap; exact/prefix paths use LLM."""
    monkeypatch.setattr(settings, "max_request_body_bytes", 10)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 100)
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)

    for path in (
        "/internal/llm-evil",
        "/internal/llm-evil/v1/messages",
        "/internal/llm_extra",
        "/internal/llmx/v1/messages",
        "/api/internal/llm/v1/messages",
        "/internal//llm/v1/messages",
        "/internal/llm//v1/messages",
        "/internal/llm/../worker/turns",
        "/internal/llm/./v1/messages",
        "/internal/llm/v1/messages/",
    ):
        called = False

        async def inner_reject(_scope: Any, _receive: Any, _send: Any) -> None:
            nonlocal called
            called = True

        sent, _ = await _run_middleware(
            [{"type": "http.request", "body": b"x" * 11, "more_body": False}],
            inner_reject,
            path=path,
        )
        assert called is False
        assert _response_start(sent)["status"] == 413

    headers = [
        (b"content-type", b"application/json"),
        (b"x-api-key", WORKER_TOKEN.encode()),
    ]
    for path in ("/internal/llm", "/internal/llm/", "/internal/llm/v1/messages"):
        seen: list[bytes] = []

        body = b"x" * 50
        sent, _ = await _run_middleware(
            [{"type": "http.request", "body": body, "more_body": False}],
            _capturing_inner(seen),
            path=path,
            headers=headers,
        )
        assert sent == []
        assert seen == [body]


async def test_internal_llm_requires_worker_token_before_reading_body(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unauthenticated callers get 401 without any body read or buffering."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    caplog.set_level(logging.DEBUG)
    received = 0
    called = False
    sent: list[dict[str, Any]] = []
    wrong_auth_header = "wrong-secret-token-marker"

    async def receive() -> dict[str, Any]:
        nonlocal received
        received += 1
        raise AssertionError("body must not be read for unauthenticated requests")

    async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal called
        called = True

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/internal/llm/v1/messages",
        "headers": [
            (b"content-type", b"application/json"),
            (b"x-api-key", wrong_auth_header.encode()),
            (b"content-length", b"999999999"),
            (b"cookie", b"atoms_session=COOKIE_SECRET_93"),
        ],
    }
    await BodySizeLimitMiddleware(inner)(scope, receive, send)
    assert received == 0
    assert called is False
    assert _response_start(sent)["status"] == 401
    assert _response_payload(sent) == {
        "error": {
            "code": "unauthorized",
            "message": "Invalid or missing internal token.",
        },
    }
    assert wrong_auth_header not in caplog.text
    assert WORKER_TOKEN not in caplog.text
    assert "COOKIE_SECRET_93" not in caplog.text


async def test_internal_llm_content_length_over_default_limit_not_read(
    monkeypatch: MonkeyPatch,
) -> None:
    """Default 16 MiB limit rejects 16 MiB+1 Content-Length before reading."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    received = 0
    called = False
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal received
        received += 1
        raise AssertionError("body must not be read when Content-Length is over")

    async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal called
        called = True

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/internal/llm/v1/messages",
        "headers": [
            (b"content-type", b"application/json"),
            (b"x-api-key", WORKER_TOKEN.encode()),
            (b"content-length", str(16_777_216 + 1).encode()),
        ],
    }
    await BodySizeLimitMiddleware(inner)(scope, receive, send)
    assert received == 0
    assert called is False
    assert _response_start(sent)["status"] == 413
    assert _response_payload(sent) == {
        "error": {
            "code": "payload_too_large",
            "message": RAW_TOO_LARGE_MESSAGE,
        },
    }


async def test_internal_llm_chunked_oversize_aborts_at_limit(
    monkeypatch: MonkeyPatch,
) -> None:
    """Chunked bodies stop at the first over-limit chunk and never read more."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 10)
    monkeypatch.setattr(settings, "max_request_body_bytes", 10)
    chunks = [b"x" * 4, b"y" * 4, b"z" * 4, b"NEVER_READ"]
    state = {"index": 0, "calls": 0}
    called = False

    async def receive() -> dict[str, Any]:
        state["calls"] += 1
        if state["index"] < len(chunks):
            chunk = chunks[state["index"]]
            state["index"] += 1
            return {
                "type": "http.request",
                "body": chunk,
                "more_body": True,
            }
        return {"type": "http.request", "body": b"", "more_body": False}

    async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal called
        called = True

    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/internal/llm/v1/messages",
        "headers": [
            (b"content-type", b"application/json"),
            (b"x-api-key", WORKER_TOKEN.encode()),
        ],
    }
    await BodySizeLimitMiddleware(inner)(scope, receive, send)
    assert called is False
    assert state["calls"] == 3
    assert state["index"] == 3
    assert _response_start(sent)["status"] == 413
    assert _response_payload(sent)["error"]["code"] == "payload_too_large"


async def test_internal_llm_chunked_body_at_limit_accepted(
    monkeypatch: MonkeyPatch,
) -> None:
    """A chunked body exactly at the limit is delivered as one buffered chunk."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 10)
    messages = [
        {"type": "http.request", "body": b"x" * 4, "more_body": True},
        {"type": "http.request", "body": b"y" * 3, "more_body": True},
        {"type": "http.request", "body": b"z" * 3, "more_body": True},
        {"type": "http.request", "body": b"", "more_body": False},
    ]
    seen: list[dict[str, Any]] = []

    async def inner(_scope: Any, receive: Any, _send: Any) -> None:
        seen.append(await receive())

    headers = [
        (b"content-type", b"application/json"),
        (b"x-api-key", WORKER_TOKEN.encode()),
    ]
    sent, _ = await _run_middleware(
        messages,
        inner,
        path="/internal/llm/v1/messages",
        headers=headers,
    )
    assert sent == []
    assert seen == [
        {"type": "http.request", "body": b"xxxxyyyzzz", "more_body": False},
    ]


@pytest.mark.parametrize(
    "auth_header",
    [
        (b"x-api-key", WORKER_TOKEN.encode()),
        (b"x-internal-token", WORKER_TOKEN.encode()),
        (b"authorization", f"Bearer {WORKER_TOKEN}".encode()),
    ],
)
async def test_internal_llm_supported_auth_headers(
    monkeypatch: MonkeyPatch,
    auth_header: tuple[bytes, bytes],
) -> None:
    """All supported worker token header forms are accepted by the middleware."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 100)
    seen: list[bytes] = []

    async def inner(_scope: Any, receive: Any, _send: Any) -> None:
        message = await receive()
        seen.append(message.get("body", b""))

    headers = [(b"content-type", b"application/json"), auth_header]
    sent, _ = await _run_middleware(
        [{"type": "http.request", "body": b"{}", "more_body": False}],
        inner,
        path="/internal/llm/v1/chat/completions",
        headers=headers,
    )
    assert sent == []
    assert seen == [b"{}"]


@pytest.mark.parametrize(
    "auth_headers",
    [
        [],
        [(b"x-api-key", b"anything")],
        [(b"x-internal-token", b"")],
        [(b"authorization", b"Bearer anything")],
    ],
)
async def test_internal_llm_unset_worker_token_fails_closed(
    monkeypatch: MonkeyPatch,
    auth_headers: list[tuple[bytes, bytes]],
) -> None:
    """An empty configured worker token fails closed before reading any body."""
    monkeypatch.setattr(settings, "worker_token", "")
    received = 0
    called = False
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal received
        received += 1
        raise AssertionError("body must not be read for unset worker token")

    async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal called
        called = True

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/internal/llm/v1/messages",
        "headers": [(b"content-length", b"100"), *auth_headers],
    }
    await BodySizeLimitMiddleware(inner)(scope, receive, send)
    assert received == 0
    assert called is False
    assert _response_start(sent)["status"] == 401
    assert _response_payload(sent)["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    ("auth_headers", "accepted"),
    [
        ([(b"x-api-key", f"  {WORKER_TOKEN}  ".encode())], True),
        (
            [
                (b"x-api-key", b""),
                (b"x-internal-token", WORKER_TOKEN.encode()),
            ],
            True,
        ),
        (
            [
                (b"x-api-key", b"wrong-first"),
                (b"x-api-key", WORKER_TOKEN.encode()),
            ],
            False,
        ),
        (
            [
                (b"x-api-key", WORKER_TOKEN.encode()),
                (b"x-api-key", b"wrong-second"),
            ],
            True,
        ),
        (
            [
                (b"x-api-key", b"   "),
                (b"x-internal-token", WORKER_TOKEN.encode()),
            ],
            False,
        ),
        ([(b"authorization", f"bearer   {WORKER_TOKEN}  ".encode())], True),
        ([(b"authorization", b"Basic dXNlcjpwYXNz")], False),
    ],
)
async def test_internal_llm_token_header_precedence_whitespace_and_fallback(
    monkeypatch: MonkeyPatch,
    auth_headers: list[tuple[bytes, bytes]],
    accepted: bool,
) -> None:
    """Header precedence/whitespace/empty fallback matches route dependency."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 100)
    seen: list[bytes] = []

    async def inner(_scope: Any, receive: Any, _send: Any) -> None:
        message = await receive()
        seen.append(message.get("body", b""))

    headers = [(b"content-type", b"application/json"), *auth_headers]
    sent, _ = await _run_middleware(
        [{"type": "http.request", "body": b"{}", "more_body": False}],
        inner,
        path="/internal/llm/v1/messages",
        headers=headers,
    )
    if accepted:
        assert sent == []
        assert seen == [b"{}"]
    else:
        assert seen == []
        assert _response_start(sent)["status"] == 401
        assert _response_payload(sent)["error"]["code"] == "unauthorized"


async def test_rejection_logging_is_structured_and_safe(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """413 logs include safe fields and never body/PII/secret/token/cookies."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 64)
    caplog.set_level(logging.WARNING, logger="atoms_backend.web.middleware")
    body_marker = "PROMPT_BODY_MARKER_93"
    email = "ada@example.com"
    credential_marker = "SECRET_CREDENTIAL_93"
    cookie_marker = "COOKIE_SECRET_93"
    payload = (
        f'{{"prompt":"{body_marker}","email":"{email}","api_key":"{credential_marker}"}}'
    ).encode()
    assert len(payload) > 64
    headers = [
        (b"content-type", b"application/json"),
        (b"x-api-key", WORKER_TOKEN.encode()),
        (b"authorization", f"Bearer {WORKER_TOKEN}".encode()),
        (b"cookie", f"atoms_session={cookie_marker}".encode()),
    ]
    called = False

    async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal called
        called = True

    sent, _ = await _run_middleware(
        [{"type": "http.request", "body": payload, "more_body": False}],
        inner,
        path="/internal/llm/v1/messages",
        headers=headers,
    )
    assert called is False
    assert _response_start(sent)["status"] == 413
    records = [
        record
        for record in caplog.records
        if record.name == "atoms_backend.web.middleware"
    ]
    assert len(records) == 1
    record = records[0]
    text = record.getMessage()
    assert "event=request_body_rejected" in text
    assert "status=413" in text
    assert "method=POST" in text
    assert "path=/internal/llm/v1/messages" in text
    assert "scope=internal_llm" in text
    assert "limit=64" in text
    assert f"observed_bytes={len(payload)}" in text
    assert f"size={len(payload)}" in text
    assert "reason=stream_limit" in text
    assert record.status == 413  # type: ignore[attr-defined]
    assert record.path == "/internal/llm/v1/messages"  # type: ignore[attr-defined]
    assert record.limit == 64  # type: ignore[attr-defined]
    assert record.size == len(payload)  # type: ignore[attr-defined]
    for value in (
        body_marker,
        email,
        credential_marker,
        cookie_marker,
        WORKER_TOKEN,
    ):
        assert value not in caplog.text
    assert "x-api-key" not in caplog.text
    assert "authorization" not in text.lower()
    assert "cookie" not in text.lower()


async def test_public_rejection_logging_includes_public_scope(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Public/other-path 413 logs use the public limit and scope."""
    monkeypatch.setattr(settings, "max_request_body_bytes", 5)
    caplog.set_level(logging.WARNING, logger="atoms_backend.web.middleware")
    called = False

    async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal called
        called = True

    sent, _ = await _run_middleware(
        [{"type": "http.request", "body": b"x" * 6, "more_body": False}],
        inner,
        path="/api/sessions",
    )
    assert called is False
    assert _response_start(sent)["status"] == 413
    assert "event=request_body_rejected" in caplog.text
    assert "scope=public" in caplog.text
    assert "limit=5" in caplog.text
    assert "size=6" in caplog.text


async def test_three_concurrent_near_limit_requests_memory_bounded(
    monkeypatch: MonkeyPatch,
) -> None:
    """Three concurrent near-limit requests stay bounded by the configured cap."""
    limit = 256 * 1024
    chunk_size = 16 * 1024
    chunk_count = limit // chunk_size
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", limit)
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    received_lengths: list[int] = []

    async def run_one() -> list[dict[str, Any]]:
        index = 0
        sent: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            nonlocal index
            if index < chunk_count:
                index += 1
                # Allocate a fresh chunk per ASGI message (no object reuse).
                return {
                    "type": "http.request",
                    "body": bytes([index % 256]) * chunk_size,
                    "more_body": True,
                }
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        async def inner(_scope: Any, receive: Any, _send: Any) -> None:
            message = await receive()
            received_lengths.append(len(message.get("body", b"")))
            assert message.get("more_body") is False

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/internal/llm/v1/messages",
            "headers": [
                (b"content-type", b"application/json"),
                (b"x-api-key", WORKER_TOKEN.encode()),
            ],
        }
        await BodySizeLimitMiddleware(inner)(scope, receive, send)
        return sent

    gc.collect()
    tracemalloc.start()
    current, _peak = tracemalloc.get_traced_memory()
    try:
        results = await asyncio.gather(run_one(), run_one(), run_one())
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(results) == 3
    assert all(sent == [] for sent in results)
    assert received_lengths == [limit, limit, limit]
    assert peak < current + 4 * 1024 * 1024


async def test_three_concurrent_oversized_streams_memory_bounded(
    monkeypatch: MonkeyPatch,
) -> None:
    """Three concurrent infinite-ish streams abort early with bounded memory."""
    limit = 256 * 1024
    chunk_size = 16 * 1024
    max_chunks = 200
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", limit)
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    consumed: list[int] = []

    async def run_one() -> list[dict[str, Any]]:
        index = 0
        calls = 0
        sent: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            nonlocal index, calls
            calls += 1
            if index < max_chunks:
                index += 1
                return {
                    "type": "http.request",
                    "body": bytes([index % 256]) * chunk_size,
                    "more_body": True,
                }
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
            raise AssertionError("oversized stream must not reach the app")

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/internal/llm/v1/messages",
            "headers": [
                (b"content-type", b"application/json"),
                (b"x-api-key", WORKER_TOKEN.encode()),
            ],
        }
        await BodySizeLimitMiddleware(inner)(scope, receive, send)
        consumed.append(calls)
        return sent

    gc.collect()
    tracemalloc.start()
    current, _peak = tracemalloc.get_traced_memory()
    try:
        results = await asyncio.gather(run_one(), run_one(), run_one())
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert all(_response_start(sent)["status"] == 413 for sent in results)
    assert all(count <= 18 for count in consumed)
    assert peak < current + 4 * 1024 * 1024


async def test_many_tiny_one_byte_chunks_memory_bounded(
    monkeypatch: MonkeyPatch,
) -> None:
    """256 KiB as 262,144 one-byte ASGI chunks stays bounded by the limit."""
    limit = 256 * 1024
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", limit)
    monkeypatch.setattr(settings, "max_request_body_bytes", limit)
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    received_lengths: list[int] = []
    state = {"index": 0, "calls": 0}

    async def receive() -> dict[str, Any]:
        state["calls"] += 1
        if state["index"] < limit:
            state["index"] += 1
            return {
                "type": "http.request",
                "body": bytes([state["index"] % 256]),
                "more_body": True,
            }
        return {"type": "http.request", "body": b"", "more_body": False}

    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def inner(_scope: Any, receive: Any, _send: Any) -> None:
        message = await receive()
        received_lengths.append(len(message.get("body", b"")))
        assert message.get("more_body") is False

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/internal/llm/v1/messages",
        "headers": [
            (b"content-type", b"application/json"),
            (b"x-api-key", WORKER_TOKEN.encode()),
        ],
    }
    gc.collect()
    tracemalloc.start()
    current, _peak = tracemalloc.get_traced_memory()
    try:
        await BodySizeLimitMiddleware(inner)(scope, receive, send)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert sent == []
    assert state["index"] == limit
    assert state["calls"] == limit + 1
    assert received_lengths == [limit]
    assert peak >= current + limit
    assert peak < current + 4 * 1024 * 1024


async def test_public_api_over_one_mib_returns_exact_413_envelope(
    client: AsyncClient,
) -> None:
    """Public API >1 MiB still returns the exact raw 413 envelope."""
    payload = b"x" * (1_048_576 + 1)
    response = await client.post(
        "/api/sessions",
        content=payload,
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json() == {
        "error": {
            "code": "payload_too_large",
            "message": RAW_TOO_LARGE_MESSAGE,
        },
    }
    assert "cache-control" not in response.headers


async def test_internal_llm_accepts_over_one_mib_and_forwards_unchanged(
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """2 MiB model request passes the LLM cap and forwards unchanged upstream."""
    _configure_gateway(monkeypatch)
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=b"ok")

    _install_upstream(fastapi_app, handler)
    payload = b'{"model":"deepseek-flash","pad":"' + b"a" * (2 * 1024 * 1024) + b'"}'
    assert len(payload) > settings.max_request_body_bytes
    async with AsyncClient(
        transport=ASGITransport(fastapi_app),
        base_url="http://test",
        timeout=10.0,
    ) as client:
        response = await client.post(
            "/internal/llm/v1/messages",
            content=payload,
            headers={
                "content-type": "application/json",
                "x-api-key": WORKER_TOKEN,
                "anthropic-version": "2023-06-01",
            },
        )
    assert response.status_code == 200
    assert len(captured) == 1
    upstream = captured[0]
    assert upstream.content == payload
    assert str(upstream.url) == "http://upstream.test/anthropic/v1/messages"
    assert upstream.headers["x-api-key"] == REAL_KEY
    assert WORKER_TOKEN not in upstream.headers.values()


async def test_internal_llm_full_app_default_16mib_boundary(
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """Default limit accepts exactly 16 MiB and rejects 16 MiB+1 before upstream."""
    _configure_gateway(monkeypatch)
    assert settings.max_llm_request_body_bytes == 16_777_216
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=b"ok")

    _install_upstream(fastapi_app, handler)
    prefix = b'{"model":"deepseek-flash","pad":"'
    suffix = b'"}'
    payload = prefix + b"a" * (16_777_216 - len(prefix) - len(suffix)) + suffix
    assert len(payload) == 16_777_216
    headers = {
        "content-type": "application/json",
        "x-api-key": WORKER_TOKEN,
        "anthropic-version": "2023-06-01",
    }
    async with AsyncClient(
        transport=ASGITransport(fastapi_app),
        base_url="http://test",
        timeout=30.0,
    ) as client:
        accepted = await client.post(
            "/internal/llm/v1/messages",
            content=payload,
            headers=headers,
        )
        assert accepted.status_code == 200
        assert len(captured) == 1
        assert captured[0].content == payload
        assert captured[0].headers["x-api-key"] == REAL_KEY
        captured.clear()

        rejected = await client.post(
            "/internal/llm/v1/messages",
            content=payload + b" ",
            headers=headers,
        )
    assert rejected.status_code == 413
    assert rejected.json() == {
        "error": {
            "code": "payload_too_large",
            "message": RAW_TOO_LARGE_MESSAGE,
        },
    }
    assert captured == []


@pytest.mark.parametrize(
    "path",
    [
        "/internal/llm-evil",
        "/internal/llm-evil/v1/messages",
        "/internal/llm_extra",
        "/internal/llmx/v1/messages",
        "/api/internal/llm/v1/messages",
        "/internal//llm/v1/messages",
        "/internal/llm//v1/messages",
        "/internal/llm/../worker/turns",
        "/internal/llm/./v1/messages",
        "/internal/llm/v1/messages/",
    ],
)
async def test_full_app_lookalike_paths_keep_public_cap_no_upstream(
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
    path: str,
) -> None:
    """Full app classifies noncanonical/lookalike paths as public and 413s."""
    _configure_gateway(monkeypatch)
    monkeypatch.setattr(settings, "max_request_body_bytes", 64)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 1024)
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=b"unexpected")

    _install_upstream(fastapi_app, handler)
    payload = b"x" * 65
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"test"),
            (b"content-type", b"application/json"),
            (b"x-api-key", WORKER_TOKEN.encode()),
            (b"cookie", f"atoms_session={current_test_session_token()}".encode()),
            (b"content-length", str(len(payload)).encode()),
        ],
        "client": ("127.0.0.1", 45678),
        "server": ("test", 80),
        "state": {},
    }
    sent: list[dict[str, Any]] = []
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": payload, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Any) -> None:
        sent.append(message)

    await fastapi_app(scope, receive, send)
    assert _response_start(sent)["status"] == 413
    assert _response_payload(sent) == {
        "error": {
            "code": "payload_too_large",
            "message": RAW_TOO_LARGE_MESSAGE,
        },
    }
    assert captured == []


async def test_internal_llm_over_limit_rejected_before_upstream(
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """Oversized valid-token LLM request gets 413 and never reaches upstream."""
    _configure_gateway(monkeypatch)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 1024)
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=b"unexpected")

    _install_upstream(fastapi_app, handler)
    async with AsyncClient(
        transport=ASGITransport(fastapi_app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/internal/llm/v1/messages",
            content=b"x" * 1025,
            headers={"content-type": "application/json", "x-api-key": WORKER_TOKEN},
        )
    assert response.status_code == 413
    assert response.json() == {
        "error": {
            "code": "payload_too_large",
            "message": RAW_TOO_LARGE_MESSAGE,
        },
    }
    assert captured == []


async def test_internal_llm_oversized_without_token_is_401_before_body(
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """Unauthenticated oversized LLM request fails closed 401 before upstream."""
    _configure_gateway(monkeypatch)
    monkeypatch.setattr(settings, "max_llm_request_body_bytes", 1024)
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=b"unexpected")

    _install_upstream(fastapi_app, handler)
    async with AsyncClient(
        transport=ASGITransport(fastapi_app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/internal/llm/v1/messages",
            content=b"x" * 1025,
            headers={"content-type": "application/json"},
        )
    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "code": "unauthorized",
            "message": "Invalid or missing internal token.",
        },
    }
    assert captured == []
