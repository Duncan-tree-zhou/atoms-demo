"""Gateway and worker error-mapping tests for the fixed session token limit (#168)."""

import asyncio
import contextlib
import json
import logging
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pytest import MonkeyPatch
from sqlalchemy import select

from atoms_backend.constants import SESSION_TOKEN_LIMIT_MESSAGE
from atoms_backend.db.models.session_model import SessionUsage
from atoms_backend.services.session_limit import SESSION_TOKEN_LIMIT_CODE
from atoms_backend.services.usage import drain_usage_tasks
from atoms_backend.time_utils import utc_now
from atoms_backend.worker import harness_child
from tests.feature_helpers import (
    WORKER_TOKEN,
    ChunkedAsyncStream,
    configure_gateway,
    feature_client,
    install_upstream,
)


def _worker_headers() -> dict[str, str]:
    """Return worker-token headers for internal gateway calls."""
    return {
        "content-type": "application/json",
        "x-api-key": WORKER_TOKEN,
    }


async def _create_session(client: Any) -> str:
    """Create a session through the public API."""
    response = await client.post("/api/sessions", json={})
    assert response.status_code == 201
    return str(response.json()["id"])


async def _seed_usage(
    app: FastAPI,
    session_id: str,
    rows: list[tuple[str, int, int, int, int]],
) -> None:
    """Insert seeded persisted provider usage rows for one session."""
    async with app.state.db_session_factory() as db:
        for provider, input_tokens, output_tokens, cached, request_count in rows:
            db.add(
                SessionUsage(
                    session_id=uuid.UUID(session_id),
                    provider=provider,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_input_tokens=cached,
                    request_count=request_count,
                    last_used_at=utc_now(),
                ),
            )
        await db.commit()


@pytest.mark.parametrize(
    "rows",
    [
        [
            ("deepseek", 60_000_000, 25_000_000, 40_000_000, 4),
            ("future-provider", 10_000_000, 5_000_000, 3_000_000, 2),
        ],
        [("deepseek", 100_000_000, 0, 0, 1)],
        [("deepseek", 70_000_000, 30_000_001, 10, 1)],
    ],
)
@pytest.mark.anyio
async def test_gateway_blocks_upstream_model_calls_at_or_above_cap(
    monkeypatch: MonkeyPatch,
    rows: list[tuple[str, int, int, int, int]],
) -> None:
    """At/above 100M the gateway returns 409 and never forwards upstream."""
    configure_gateway(monkeypatch)
    async with feature_client() as (app, client, _publish):
        captured: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, content=b"unexpected-upstream-call")

        install_upstream(app, handler)
        session_id = await _create_session(client)
        await _seed_usage(app, session_id, rows)
        for path in (
            f"/internal/llm/sessions/{session_id}/v1/messages",
            f"/internal/llm/sessions/{session_id}/v1/chat/completions",
        ):
            response = await client.post(
                path,
                content=b'{"model":"deepseek-flash","stream":true}',
                headers=_worker_headers(),
            )
            assert response.status_code == 409
            assert response.json() == {
                "error": {
                    "code": SESSION_TOKEN_LIMIT_CODE,
                    "message": SESSION_TOKEN_LIMIT_MESSAGE,
                },
            }
            assert response.headers.get("cache-control") == "no-store"
            assert captured == []


@pytest.mark.anyio
async def test_gateway_allows_below_cap_then_blocks_after_recorded_usage(
    monkeypatch: MonkeyPatch,
) -> None:
    """Below 100M forwards; an in-flight call may cross the cap, then blocks."""
    configure_gateway(monkeypatch)
    async with feature_client(as_admin=True) as (app, client, _publish):
        captured: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "chatcmpl-limit",
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 5,
                            "completion_tokens": 0,
                            "prompt_cache_hit_tokens": 5,
                        },
                    },
                ).encode(),
            )

        install_upstream(app, handler)
        session_id = await _create_session(client)
        # Cached input is a subset of input and is not double counted.
        await _seed_usage(
            app,
            session_id,
            [("deepseek", 60_000_000, 39_999_999, 10_000_000, 3)],
        )
        path = f"/internal/llm/sessions/{session_id}/v1/chat/completions"
        payload = b'{"model":"deepseek-flash","stream":false}'
        first = await client.post(path, content=payload, headers=_worker_headers())
        assert first.status_code == 200
        assert len(captured) == 1
        await drain_usage_tasks(app)

        usage = (await client.get("/api/usage/sessions")).json()
        entry = next(
            item for item in usage["sessions"] if item["session_id"] == session_id
        )
        assert entry["total_tokens"] == 100_000_004
        assert usage["session_token_limit"] == 100_000_000

        second = await client.post(path, content=payload, headers=_worker_headers())
        assert second.status_code == 409
        assert second.json() == {
            "error": {
                "code": SESSION_TOKEN_LIMIT_CODE,
                "message": SESSION_TOKEN_LIMIT_MESSAGE,
            },
        }
        assert len(captured) == 1


@pytest.mark.anyio
async def test_gateway_limit_check_unavailable_fails_closed(
    monkeypatch: MonkeyPatch,
) -> None:
    """A failing limit check never forwards upstream and hides internals."""
    import atoms_backend.web.api.internal.llm as llm_api

    configure_gateway(monkeypatch)
    async with feature_client() as (app, client, _publish):
        captured: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, content=b"unexpected")

        install_upstream(app, handler)
        session_id = await _create_session(client)

        async def boom(*_args: object, **_kwargs: object) -> int:
            raise RuntimeError("db-secret-limit-detail")

        monkeypatch.setattr(llm_api, "get_session_total_tokens", boom)
        response = await client.post(
            f"/internal/llm/sessions/{session_id}/v1/messages",
            content=b'{"model":"deepseek-flash","stream":false}',
            headers=_worker_headers(),
        )
        assert response.status_code == 503
        assert response.json() == {
            "error": {
                "code": "service_unavailable",
                "message": "The model gateway is unavailable.",
            },
        }
        assert "db-secret-limit-detail" not in response.text
        assert captured == []


@pytest.mark.anyio
async def test_gateway_serializes_session_calls_under_delayed_persistence(
    monkeypatch: MonkeyPatch,
) -> None:
    """Delayed usage write never lets a second upstream call forward.

    Holds a row lock to keep the first call's best-effort usage persistence
    pending while two gateway calls race. The first call returns 200 without
    waiting for the DB write; the second waits for the per-session gate, sees
    the in-process usage floor, and is rejected 409 with no second upstream
    hit. Releasing the lock yields the documented single-call overshoot total.
    """
    configure_gateway(monkeypatch)
    async with feature_client(as_admin=True) as (app, client, _publish):
        captured: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "chatcmpl-delayed",
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 3,
                            "completion_tokens": 2,
                            "prompt_cache_hit_tokens": 0,
                        },
                    },
                ).encode(),
            )

        install_upstream(app, handler)
        session_id = await _create_session(client)
        # Cached input is a subset and not double counted: total 99,999,998.
        await _seed_usage(
            app,
            session_id,
            [("deepseek", 60_000_000, 39_999_998, 10_000_000, 3)],
        )
        path = f"/internal/llm/sessions/{session_id}/v1/chat/completions"
        payload = b'{"model":"deepseek-flash","stream":false}'
        async with app.state.db_session_factory() as lock_db:
            locked = await lock_db.scalar(
                select(SessionUsage)
                .where(SessionUsage.session_id == uuid.UUID(session_id))
                .with_for_update(),
            )
            assert locked is not None
            first, second = await asyncio.gather(
                client.post(path, content=payload, headers=_worker_headers()),
                client.post(path, content=payload, headers=_worker_headers()),
            )
            assert sorted([first.status_code, second.status_code]) == [200, 409]
            assert len(captured) == 1
            rejected = first if first.status_code == 409 else second
            assert rejected.json() == {
                "error": {
                    "code": SESSION_TOKEN_LIMIT_CODE,
                    "message": SESSION_TOKEN_LIMIT_MESSAGE,
                },
            }
            # Persistence is still blocked on the row lock: the first response
            # already completed and the persisted total is still the old value.
            assert app.state.usage_tasks
            current = (await client.get("/api/usage/sessions")).json()
            entry = next(
                item for item in current["sessions"] if item["session_id"] == session_id
            )
            assert entry["total_tokens"] == 99_999_998
            await lock_db.rollback()
        await drain_usage_tasks(app)
        usage = (await client.get("/api/usage/sessions")).json()
        entry = next(
            item for item in usage["sessions"] if item["session_id"] == session_id
        )
        assert entry["total_tokens"] == 100_000_003
        assert len(captured) == 1


@pytest.mark.anyio
async def test_gateway_write_failure_keeps_in_process_usage_floor(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A swallowed usage write still blocks further upstream calls in-process."""
    import atoms_backend.services.usage as usage_service

    configure_gateway(monkeypatch)
    async with feature_client(as_admin=True) as (app, client, _publish):
        captured: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=(
                    b'{"id":"chatcmpl-write-fail","choices":[],"usage":'
                    b'{"prompt_tokens":3,"completion_tokens":2}}'
                ),
            )

        install_upstream(app, handler)
        session_id = await _create_session(client)
        await _seed_usage(
            app,
            session_id,
            [("deepseek", 60_000_000, 39_999_998, 10_000_000, 3)],
        )

        async def failing_record_usage(
            *_args: object,
            **_kwargs: object,
        ) -> None:
            raise RuntimeError("db-write-secret-detail")

        monkeypatch.setattr(usage_service, "record_usage", failing_record_usage)
        path = f"/internal/llm/sessions/{session_id}/v1/chat/completions"
        payload = b'{"model":"deepseek-flash","stream":false}'
        with caplog.at_level(logging.WARNING):
            first = await client.post(
                path,
                content=payload,
                headers=_worker_headers(),
            )
            assert first.status_code == 200
            assert len(captured) == 1
            await drain_usage_tasks(app)
            second = await client.post(
                path,
                content=payload,
                headers=_worker_headers(),
            )
            third = await client.post(
                path,
                content=payload,
                headers=_worker_headers(),
            )
        assert second.status_code == 409
        assert third.status_code == 409
        assert second.json() == {
            "error": {
                "code": SESSION_TOKEN_LIMIT_CODE,
                "message": SESSION_TOKEN_LIMIT_MESSAGE,
            },
        }
        assert len(captured) == 1
        assert "db-write-secret-detail" not in caplog.text
        assert "event=usage_persist_failed" in caplog.text
        usage = (await client.get("/api/usage/sessions")).json()
        entry = next(
            item for item in usage["sessions"] if item["session_id"] == session_id
        )
        # Persisted rows remain best-effort/undercounted, while the in-process
        # floor still prevents any further upstream spend.
        assert entry["total_tokens"] == 99_999_998


@pytest.mark.anyio
async def test_gateway_releases_session_gate_after_errors_and_cancellation(
    monkeypatch: MonkeyPatch,
) -> None:
    """Failed, aborted, or cancelled calls never deadlock later calls."""
    configure_gateway(monkeypatch)
    async with feature_client() as (app, client, _publish):
        mode = {"value": "connect_error"}
        captured: list[httpx.Request] = []
        partial_sse = (
            b'event: message_start\ndata: {"type":"message_start",'
            b'"message":{"usage":{"input_tokens":5,"output_tokens":0}}}\n\n'
        )
        stream_gate = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            if mode["value"] == "connect_error":
                raise httpx.ConnectError("upstream-detail")
            if mode["value"] == "stream_abort":
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=ChunkedAsyncStream([partial_sse], fail_after=0),
                )
            if mode["value"] == "cancel":
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=ChunkedAsyncStream([partial_sse], gate=stream_gate),
                )
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=b'{"id":"ok","choices":[]}',
            )

        install_upstream(app, handler)
        session_id = await _create_session(client)
        path = f"/internal/llm/sessions/{session_id}/v1/messages"
        stream_payload = b'{"model":"deepseek-flash","stream":true}'

        failed = await client.post(
            path,
            content=stream_payload,
            headers=_worker_headers(),
        )
        assert failed.status_code == 502
        assert len(captured) == 1

        mode["value"] = "stream_abort"
        with contextlib.suppress(httpx.HTTPError):
            await client.post(path, content=stream_payload, headers=_worker_headers())
        assert len(captured) == 2

        mode["value"] = "cancel"
        cancelled_task = asyncio.create_task(
            client.post(path, content=stream_payload, headers=_worker_headers()),
        )
        await asyncio.sleep(0.05)
        cancelled_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cancelled_task
        stream_gate.set()
        assert len(captured) == 3

        mode["value"] = "ok"
        ok = await client.post(
            path,
            content=b'{"model":"deepseek-flash","stream":false}',
            headers=_worker_headers(),
        )
        assert ok.status_code == 200
        assert len(captured) == 4


def _turn_end_event(
    *,
    code: str,
    message: str,
    status: int,
) -> dict[str, object]:
    """Build the Harness turn/end error event shape from the SDK."""
    return {
        "type": "turn/end",
        "data": {
            "turn": 1,
            "reason": {
                "kind": "error",
                "error": {
                    "message": message,
                    "code": code,
                    "status": status,
                },
            },
        },
    }


def test_harness_child_maps_gateway_limit_failure_to_contract_error() -> None:
    """Harness failure/exceptions map deterministically to the limit code."""
    mapped = harness_child.result_from_run(
        "",
        "error",
        [
            _turn_end_event(
                code="HTTP_409",
                message=SESSION_TOKEN_LIMIT_MESSAGE,
                status=409,
            ),
        ],
        secrets=("worker-secret",),
    )
    assert mapped == {
        "type": "result",
        "outcome": "error",
        "code": SESSION_TOKEN_LIMIT_CODE,
        "message": SESSION_TOKEN_LIMIT_MESSAGE,
    }

    wrapped = harness_child.result_from_run(
        "",
        "error",
        [
            _turn_end_event(
                code="model_error",
                message="worker-secret HTTP_409 session_token_limit_reached",
                status=409,
            ),
        ],
        secrets=("worker-secret",),
    )
    assert wrapped == {
        "type": "result",
        "outcome": "error",
        "code": SESSION_TOKEN_LIMIT_CODE,
        "message": SESSION_TOKEN_LIMIT_MESSAGE,
    }
    assert "worker-secret" not in str(wrapped)

    class GatewayLimitError(Exception):
        code = "HTTP_409"

    exc = GatewayLimitError(f"gateway rejected: {SESSION_TOKEN_LIMIT_MESSAGE}")
    assert harness_child.result_from_exception(exc) == {
        "type": "result",
        "outcome": "error",
        "code": SESSION_TOKEN_LIMIT_CODE,
        "message": SESSION_TOKEN_LIMIT_MESSAGE,
    }


def test_real_harness_sdk_limit_response_maps_to_contract_error(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """The real Harness SDK's 409 envelope maps to the exact contract error."""
    from deepseek_harness import DeepSeekHarness

    from tests.test_report_progress_sdk import (
        FAKE_MODEL,
        FAKE_TOKEN,
        _clear_proxy_env,
    )

    _clear_proxy_env(monkeypatch)
    session_id = str(uuid.uuid4())
    captured_bodies: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            captured_bodies.append(self.rfile.read(length))
            body = json.dumps(
                {
                    "error": {
                        "code": SESSION_TOKEN_LIMIT_CODE,
                        "message": SESSION_TOKEN_LIMIT_MESSAGE,
                    },
                },
            ).encode()
            self.send_response(409)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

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

    assert len(captured_bodies) == 1
    assert result.finish_reason == "error"
    mapped = harness_child.result_from_run(
        result.final_response,
        result.finish_reason,
        result.events,
    )
    assert mapped == {
        "type": "result",
        "outcome": "error",
        "code": SESSION_TOKEN_LIMIT_CODE,
        "message": SESSION_TOKEN_LIMIT_MESSAGE,
    }


@pytest.mark.anyio
async def test_gateway_usage_rows_stay_persisted_per_provider_at_cap(
    monkeypatch: MonkeyPatch,
) -> None:
    """Seeded multi-provider rows sum to the exact cap boundary."""
    configure_gateway(monkeypatch)
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client)
        await _seed_usage(
            app,
            session_id,
            [
                ("deepseek", 60_000_000, 25_000_000, 40_000_000, 4),
                ("future-provider", 10_000_000, 5_000_000, 3_000_000, 2),
            ],
        )
        async with app.state.db_session_factory() as db:
            rows = (
                (
                    await db.execute(
                        select(SessionUsage).where(
                            SessionUsage.session_id == uuid.UUID(session_id),
                        ),
                    )
                )
                .scalars()
                .all()
            )
        assert sum(row.input_tokens + row.output_tokens for row in rows) == (
            100_000_000
        )
        assert sum(row.cached_input_tokens for row in rows) == 43_000_000
