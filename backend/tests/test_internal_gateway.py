"""Tests for the internal model gateway token gate and real-key injection."""

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pytest import MonkeyPatch

from atoms_backend.settings import settings

REAL_KEY = "real-provider-key-for-tests-only"
WORKER_TOKEN = "worker-gateway-token-for-tests"  # noqa: S105


def _install_upstream(
    fastapi_app: FastAPI,
    handler: object,
) -> None:
    """Install a mock httpx transport into the app state."""
    fastapi_app.state.llm_transport = httpx.MockTransport(handler)  # type: ignore[arg-type]


def _configure_gateway(monkeypatch: MonkeyPatch) -> None:
    """Set non-secret test values for gateway settings."""
    monkeypatch.setattr(settings, "worker_token", WORKER_TOKEN)
    monkeypatch.setattr(settings, "deepseek_api_key", REAL_KEY)
    monkeypatch.setattr(settings, "deepseek_base_url", "http://upstream.test")
    monkeypatch.setattr(settings, "deepseek_anthropic_base_url", None)


async def test_gateway_rejects_missing_or_wrong_worker_token(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """The model gateway fails closed without the worker-scoped token."""
    _configure_gateway(monkeypatch)
    _install_upstream(
        fastapi_app,
        lambda _request: httpx.Response(200, content=b"upstream"),
    )

    missing = await client.post(
        "/internal/llm/v1/messages",
        content=b"{}",
        headers={"content-type": "application/json"},
    )
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "unauthorized"

    wrong = await client.post(
        "/internal/llm/v1/messages",
        content=b"{}",
        headers={"content-type": "application/json", "x-api-key": "wrong-token"},
    )
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "unauthorized"

    unset = await client.post(
        "/internal/llm/v1/chat/completions",
        content=b"{}",
        headers={"content-type": "application/json"},
    )
    assert unset.status_code == 401


async def test_gateway_messages_injects_real_key_and_forwards_stream(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """Messages route forwards to the Anthropic upstream with the real key."""
    _configure_gateway(monkeypatch)
    captured: list[httpx.Request] = []
    sse_body = b'event: message_start\ndata: {"type":"message_start"}\n\n'

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream", "cache-control": "no-cache"},
            content=sse_body,
        )

    _install_upstream(fastapi_app, handler)
    payload = b'{"model":"deepseek-v4-flash","stream":true}'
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
    assert response.content == sse_body
    assert response.headers["content-type"].startswith("text/event-stream")
    assert REAL_KEY not in response.text
    assert len(captured) == 1
    upstream = captured[0]
    assert str(upstream.url) == "http://upstream.test/anthropic/v1/messages"
    assert upstream.headers["x-api-key"] == REAL_KEY
    assert upstream.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in upstream.headers
    assert WORKER_TOKEN not in upstream.headers.values()
    assert upstream.content == payload

    captured.clear()
    bearer = await client.post(
        "/internal/llm/v1/messages",
        content=payload,
        headers={
            "content-type": "application/json",
            "authorization": f"Bearer {WORKER_TOKEN}",
        },
    )
    assert bearer.status_code == 200
    assert captured[0].headers["x-api-key"] == REAL_KEY


async def test_gateway_chat_completions_and_models_inject_bearer_key(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """OpenAI-compatible routes forward with Authorization: Bearer real key."""
    _configure_gateway(monkeypatch)
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b"data: [DONE]\n\n",
        )

    _install_upstream(fastapi_app, handler)
    response = await client.post(
        "/internal/llm/v1/chat/completions",
        content=b'{"model":"deepseek-v4-flash","stream":true}',
        headers={
            "content-type": "application/json",
            "authorization": f"Bearer {WORKER_TOKEN}",
        },
    )
    assert response.status_code == 200
    assert response.content == b"data: [DONE]\n\n"
    upstream = captured[0]
    assert str(upstream.url) == "http://upstream.test/chat/completions"
    assert upstream.headers["authorization"] == f"Bearer {REAL_KEY}"
    assert "x-api-key" not in upstream.headers
    assert WORKER_TOKEN not in upstream.headers.values()

    models = await client.get(
        "/internal/llm/v1/models",
        headers={"authorization": f"Bearer {WORKER_TOKEN}"},
    )
    assert models.status_code == 200
    assert str(captured[1].url) == "http://upstream.test/models"
    assert captured[1].headers["authorization"] == f"Bearer {REAL_KEY}"


async def test_gateway_fails_closed_without_real_key(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """The gateway returns 503 when the real provider key is not configured."""
    _configure_gateway(monkeypatch)
    monkeypatch.setattr(settings, "deepseek_api_key", "")
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=b"unexpected")

    _install_upstream(fastapi_app, handler)
    response = await client.post(
        "/internal/llm/v1/messages",
        content=b"{}",
        headers={"content-type": "application/json", "x-api-key": WORKER_TOKEN},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "model_gateway_not_configured"
    assert captured == []


async def test_gateway_upstream_failure_is_sanitized(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """Upstream transport failures return a generic 502 without details."""
    _configure_gateway(monkeypatch)

    async def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("upstream-detail-do-not-leak")

    _install_upstream(fastapi_app, handler)
    response = await client.post(
        "/internal/llm/v1/messages",
        content=b"{}",
        headers={"content-type": "application/json", "x-api-key": WORKER_TOKEN},
    )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"
    assert "upstream-detail-do-not-leak" not in response.text
    assert REAL_KEY not in response.text


async def test_gateway_strips_internal_token_and_only_sets_provider_key_header(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """X-Internal-Token is not forwarded and client headers are not rewritten."""
    _configure_gateway(monkeypatch)
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=b"ok")

    _install_upstream(fastapi_app, handler)
    response = await client.post(
        "/internal/llm/v1/messages",
        content=b"{}",
        headers={
            "content-type": "application/json",
            "x-internal-token": WORKER_TOKEN,
            "x-custom-placeholder": "__REAL_KEY__",
        },
    )
    assert response.status_code == 200
    upstream = captured[0]
    assert upstream.headers["x-api-key"] == REAL_KEY
    assert "x-internal-token" not in upstream.headers
    assert upstream.headers["x-custom-placeholder"] == "__REAL_KEY__"
    assert WORKER_TOKEN not in upstream.headers.values()


@pytest.mark.parametrize(
    "header",
    [
        {b"x-api-key": "tökén-value".encode("latin-1")},
        {b"x-internal-token": "tökén-value".encode("latin-1")},
        {b"authorization": "Bearer tökén-value".encode("latin-1")},
    ],
)
async def test_gateway_non_ascii_token_is_unauthorized_not_500(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
    header: dict[bytes, bytes],
) -> None:
    """Malformed non-ASCII token headers fail closed with 401."""
    _configure_gateway(monkeypatch)
    _install_upstream(
        fastapi_app,
        lambda _request: httpx.Response(200, content=b"unexpected"),
    )
    response = await client.post(
        "/internal/llm/v1/messages",
        content=b"{}",
        headers=header,
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    ("base_url", "anthropic_override", "expected"),
    [
        (
            "https://api.deepseek.com",
            None,
            "https://api.deepseek.com/anthropic/v1/messages",
        ),
        (
            "https://api.deepseek.com/anthropic",
            None,
            "https://api.deepseek.com/anthropic/v1/messages",
        ),
        (
            "http://upstream.test",
            "http://upstream.test/custom",
            "http://upstream.test/custom/v1/messages",
        ),
    ],
)
def test_deepseek_messages_url_derivation(
    monkeypatch: MonkeyPatch,
    base_url: str,
    anthropic_override: str | None,
    expected: str,
) -> None:
    """The upstream Messages URL derives from settings without secrets."""
    monkeypatch.setattr(settings, "deepseek_base_url", base_url)
    monkeypatch.setattr(settings, "deepseek_anthropic_base_url", anthropic_override)
    assert settings.deepseek_messages_url == expected
