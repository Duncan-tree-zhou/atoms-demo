"""Internal OpenAI/Anthropic-compatible model gateway used only by the worker."""

import hmac
from collections.abc import AsyncIterator

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.settings import settings

router = APIRouter()

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    },
)
_DROP_REQUEST_HEADERS = (
    frozenset(
        {
            "host",
            "content-length",
            "x-api-key",
            "authorization",
            "connection",
        },
    )
    | _HOP_BY_HOP_HEADERS
)
_DROP_RESPONSE_HEADERS = (
    frozenset(
        {
            "content-length",
            "content-encoding",
            "transfer-encoding",
            "connection",
            "keep-alive",
        },
    )
    | _HOP_BY_HOP_HEADERS
)


def extract_internal_token(request: Request) -> str | None:
    """Extract the worker token from supported internal auth headers."""
    for header in ("x-api-key", "x-internal-token"):
        value = request.headers.get(header)
        if value:
            return value.strip()
    authorization = request.headers.get("authorization")
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def require_worker_token(request: Request) -> None:
    """Require the worker-scoped gateway token, failing closed when unset."""
    expected = settings.worker_token
    provided = extract_internal_token(request)
    if not expected or provided is None or not hmac.compare_digest(provided, expected):
        raise ApiError(
            401,
            ErrorCode.UNAUTHORIZED,
            "Invalid or missing internal token.",
        )


def _real_api_key() -> str:
    """Return the real provider key or fail closed when it is not configured."""
    key = settings.deepseek_api_key
    if not key:
        raise ApiError(
            503,
            ErrorCode.MODEL_GATEWAY_NOT_CONFIGURED,
            "Model gateway is not configured.",
        )
    return key


def _filtered_request_headers(request: Request) -> dict[str, str]:
    """Copy client headers while stripping credentials and hop-by-hop headers."""
    headers: dict[str, str] = {}
    for name, value in request.headers.items():
        lower = name.lower()
        if lower in _DROP_REQUEST_HEADERS:
            continue
        headers[name] = value
    return headers


def _filtered_response_headers(response: httpx.Response) -> dict[str, str]:
    """Copy upstream headers while stripping framing and encoding headers."""
    headers: dict[str, str] = {}
    for name, value in response.headers.items():
        if name.lower() in _DROP_RESPONSE_HEADERS or name.lower() == "content-type":
            continue
        headers[name] = value
    return headers


async def _proxy(
    request: Request,
    *,
    method: str,
    upstream_url: str,
    provider_headers: dict[str, str],
) -> StreamingResponse:
    """Forward a request to the configured provider with the real API key."""
    api_key = _real_api_key()
    body = await request.body()
    headers = _filtered_request_headers(request)
    headers.update(provider_headers)
    for key, value in list(headers.items()):
        headers[key] = value.replace("__REAL_KEY__", api_key)

    transport: httpx.AsyncBaseTransport | None = getattr(
        request.app.state,
        "llm_transport",
        None,
    )
    client = httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0),
        follow_redirects=False,
        trust_env=False,
    )
    try:
        upstream_request = client.build_request(
            method,
            upstream_url,
            headers=headers,
            content=body if body else None,
        )
        upstream_response = await client.send(upstream_request, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            "The model provider is unavailable.",
        ) from exc

    async def stream_body() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream_response.aiter_bytes():
                if chunk:
                    yield chunk
        finally:
            await upstream_response.aclose()
            await client.aclose()

    response_headers = _filtered_response_headers(upstream_response)
    return StreamingResponse(
        stream_body(),
        status_code=upstream_response.status_code,
        headers=response_headers,
        media_type=upstream_response.headers.get("content-type"),
    )


@router.post("/v1/messages")
async def proxy_messages(
    request: Request,
    _: None = Depends(require_worker_token),
) -> StreamingResponse:
    """Proxy Anthropic-compatible Messages API requests with the real key."""
    return await _proxy(
        request,
        method="POST",
        upstream_url=settings.deepseek_messages_url,
        provider_headers={"x-api-key": "__REAL_KEY__"},
    )


@router.post("/v1/chat/completions")
async def proxy_chat_completions(
    request: Request,
    _: None = Depends(require_worker_token),
) -> StreamingResponse:
    """Proxy OpenAI-compatible chat completion requests with the real key."""
    return await _proxy(
        request,
        method="POST",
        upstream_url=settings.deepseek_chat_completions_url,
        provider_headers={"Authorization": "Bearer __REAL_KEY__"},
    )


@router.get("/v1/models")
async def proxy_models(
    request: Request,
    _: None = Depends(require_worker_token),
) -> StreamingResponse:
    """Proxy OpenAI-compatible model listing requests with the real key."""
    return await _proxy(
        request,
        method="GET",
        upstream_url=settings.deepseek_models_url,
        provider_headers={"Authorization": "Bearer __REAL_KEY__"},
    )
