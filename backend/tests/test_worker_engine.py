"""Tests for the backend HTTP engine client against a fake worker API."""

import json
from collections.abc import AsyncIterator

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from httpx import ASGITransport, AsyncClient

from atoms_backend.services.engine import (
    EngineCancelled,
    EngineCompleted,
    EngineDelta,
    EngineError,
    EngineEvent,
    EngineProgress,
    EngineThinkingDelta,
    EngineThinkingEnd,
    EngineToolCall,
    EngineToolResult,
    TurnRequest,
    WorkerTurnEngine,
)

INTERNAL_TOKEN = "internal-token-for-tests"  # noqa: S105


def _script_lines(prompt: str) -> list[dict[str, object]]:
    """Return the NDJSON frames the fake worker streams for a prompt."""
    scripts: dict[str, list[dict[str, object]]] = {
        "completed": [
            {"type": "delta", "text": "Hel"},
            {"type": "delta", "text": "lo"},
            {"type": "result", "outcome": "completed", "final_text": "Hello final"},
        ],
        "cancelled": [
            {"type": "delta", "text": "part"},
            {"type": "result", "outcome": "cancelled"},
        ],
        "error": [
            {
                "type": "result",
                "outcome": "error",
                "code": "model_error",
                "message": "Model failed.",
            },
        ],
        "bad-code": [
            {
                "type": "result",
                "outcome": "error",
                "code": "not_a_code",
                "message": "Odd.",
            },
        ],
        "session-token-limit": [
            {
                "type": "result",
                "outcome": "error",
                "code": "session_token_limit_reached",
                "message": (
                    "This session has reached its 100M token limit. "
                    "Start a new session to continue."
                ),
            },
        ],
        "no-result": [{"type": "delta", "text": "only"}],
        "activity": [
            {"type": "thinking_delta", "step": 1, "text": "plan "},
            {"type": "thinking_delta", "step": 1, "text": "more"},
            {"type": "thinking_end", "step": 1},
            {
                "type": "tool_call",
                "step": 1,
                "call_id": "toolu_1",
                "name": "read",
                "arguments": '{"file_path": "requirements.md"}',
            },
            {
                "type": "tool_result",
                "step": 1,
                "call_id": "toolu_1",
                "name": "read",
                "is_error": False,
                "summary": "requirements text",
            },
            {"type": "delta", "text": "Answer"},
            {
                "type": "result",
                "outcome": "completed",
                "final_text": "Answer",
            },
        ],
        "activity-malformed": [
            {"type": "thinking_delta", "step": True, "text": "bool-step"},
            {"type": "thinking_delta", "step": "1", "text": "string-step"},
            {"type": "thinking_delta", "step": 1},
            {"type": "thinking_delta", "step": 1, "text": ""},
            {"type": "thinking_end", "step": False},
            {
                "type": "tool_call",
                "step": 1,
                "call_id": "",
                "name": "read",
                "arguments": "{}",
            },
            {
                "type": "tool_call",
                "step": 1,
                "call_id": "toolu_1",
                "name": "",
                "arguments": "{}",
            },
            {
                "type": "tool_call",
                "step": 1,
                "call_id": "toolu_1",
                "name": "read",
                "arguments": 5,
            },
            {
                "type": "tool_result",
                "step": 1,
                "call_id": "toolu_1",
                "name": "read",
                "is_error": "false",
                "summary": "bad",
            },
            {"type": "thinking_delta", "step": 2, "text": "ok"},
            {"type": "thinking_end", "step": 2},
            {
                "type": "result",
                "outcome": "completed",
                "final_text": "Recovered",
            },
        ],
        "activity-no-result": [
            {"type": "thinking_delta", "step": 1, "text": "only"},
            {
                "type": "tool_call",
                "step": 1,
                "call_id": "t1",
                "name": "x",
                "arguments": "{}",
            },
        ],
        "activity-then-weird": [
            {"type": "thinking_delta", "step": 1, "text": "plan"},
            {"type": "weird"},
        ],
        "progress": [
            {
                "type": "progress",
                "stage": "planning",
                "title": "Planning the page",
                "detail": "Reviewing starter",
                "plan": [
                    {
                        "id": "a",
                        "label": "Understand request",
                        "status": "in_progress",
                        "extra": "ignored",
                    },
                ],
                "ignored": True,
            },
            {"type": "delta", "text": "x"},
            {"type": "result", "outcome": "completed", "final_text": "x"},
        ],
        "progress-malformed": [
            {
                "type": "progress",
                "stage": "planning",
                "title": "bad" + chr(0xD800) + "title",
            },
            {
                "type": "progress",
                "stage": "planning",
                "title": "Title",
                "detail": "bad" + chr(0xDC00) + "detail",
            },
            {
                "type": "progress",
                "stage": "planning",
                "title": "Title",
                "plan": [
                    {
                        "id": "a",
                        "label": "bad" + chr(0xD800) + "label",
                        "status": "pending",
                    },
                ],
            },
            {"type": "progress", "stage": 1, "title": "bad"},
            {"type": "progress", "stage": "planning"},
            {"type": "progress", "stage": "planning", "title": "T", "detail": 5},
            {"type": "progress", "stage": "planning", "title": "T", "plan": "x"},
            {
                "type": "progress",
                "stage": "planning",
                "title": "T",
                "plan": [{"id": "a", "label": "b"}],
            },
            {"type": "progress", "stage": "planning", "title": "T", "plan": [1]},
            {
                "type": "progress",
                "stage": "planning",
                "title": "T",
                "detail": None,
                "plan": [],
            },
            {"type": "result", "outcome": "completed", "final_text": "ok"},
        ],
    }
    return scripts.get(prompt, [{"type": "weird"}])


def _make_fake_worker() -> tuple[FastAPI, list[dict[str, object]]]:
    """Create a fake worker app that records calls and streams NDJSON."""
    app = FastAPI()
    calls: list[dict[str, object]] = []

    @app.post("/internal/worker/turns", response_model=None)
    async def start_turn(request: Request) -> Response:
        body = await request.json()
        calls.append(
            {
                "path": request.url.path,
                "auth": request.headers.get("authorization"),
                "body": body,
            },
        )
        if request.headers.get("authorization") != f"Bearer {INTERNAL_TOKEN}":
            return JSONResponse(
                status_code=401,
                content={"error": {"code": "unauthorized"}},
            )

        async def stream() -> AsyncIterator[bytes]:
            for line in _script_lines(body["prompt"]):
                yield (json.dumps(line) + "\n").encode()

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    @app.post("/internal/worker/turns/{turn_id}/cancel")
    async def cancel_turn(turn_id: str, request: Request) -> dict[str, bool]:
        calls.append(
            {
                "path": request.url.path,
                "auth": request.headers.get("authorization"),
                "turn_id": turn_id,
            },
        )
        return {"cancelled": True}

    return app, calls


async def _collect(engine: WorkerTurnEngine, request: TurnRequest) -> list[EngineEvent]:
    """Collect all engine events for one turn."""
    return [event async for event in engine.run_turn(request)]


async def test_worker_engine_streams_completed_turn_and_auth_header() -> None:
    """The engine sends the internal token and maps NDJSON to events."""
    app, calls = _make_fake_worker()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        engine = WorkerTurnEngine(
            base_url="http://worker.test",
            token=INTERNAL_TOKEN,
            http_client=client,
        )
        events = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t1", prompt="completed"),
        )
        assert events == [
            EngineDelta("Hel"),
            EngineDelta("lo"),
            EngineCompleted("Hello final"),
        ]
        assert calls[0]["path"] == "/internal/worker/turns"
        assert calls[0]["auth"] == f"Bearer {INTERNAL_TOKEN}"
        assert calls[0]["body"] == {
            "session_id": "s1",
            "turn_id": "t1",
            "prompt": "completed",
            "turn_kind": "planning",
        }

        cancelled = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t2", prompt="cancelled"),
        )
        assert cancelled == [EngineDelta("part"), EngineCancelled()]

        errored = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t3", prompt="error"),
        )
        assert errored == [EngineError("model_error", "Model failed.")]

        bad_code = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t4", prompt="bad-code"),
        )
        assert bad_code == [EngineError("internal_error", "Odd.")]

        token_limit = await _collect(
            engine,
            TurnRequest(
                session_id="s1",
                turn_id="t4b",
                prompt="session-token-limit",
            ),
        )
        assert token_limit == [
            EngineError(
                "session_token_limit_reached",
                (
                    "This session has reached its 100M token limit. "
                    "Start a new session to continue."
                ),
            ),
        ]

        missing = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t5", prompt="no-result"),
        )
        assert missing[0] == EngineDelta("only")
        assert isinstance(missing[1], EngineError)
        assert missing[1].code == "internal_error"

        unknown = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t6", prompt="weird"),
        )
        assert len(unknown) == 1
        assert isinstance(unknown[0], EngineError)

        await engine.cancel("t1")
        assert calls[-1]["path"] == "/internal/worker/turns/t1/cancel"
        assert calls[-1]["auth"] == f"Bearer {INTERNAL_TOKEN}"


async def test_worker_engine_handles_non_200_and_transport_errors() -> None:
    """Non-200 responses and transport failures map to internal_error."""

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/worker/turns":
            return httpx.Response(
                503,
                content=b'{"error":{"code":"worker_busy","message":"Busy"}}',
            )
        raise httpx.ConnectError("worker down detail")

    async with AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://worker.test",
    ) as client:
        engine = WorkerTurnEngine(
            base_url="http://worker.test",
            token=INTERNAL_TOKEN,
            http_client=client,
        )
        rejected = await _collect(
            engine,
            TurnRequest(session_id="s", turn_id="t", prompt="x"),
        )
        assert len(rejected) == 1
        assert isinstance(rejected[0], EngineError)
        assert rejected[0].code == "internal_error"
        assert "Busy" not in rejected[0].message

        # Cancel swallows transport failures.
        await engine.cancel("t")

    async def failing_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("worker down detail")

    async with AsyncClient(
        transport=httpx.MockTransport(failing_handler),
        base_url="http://worker.test",
    ) as client:
        engine = WorkerTurnEngine(
            base_url="http://worker.test",
            token=INTERNAL_TOKEN,
            http_client=client,
        )
        failed = await _collect(
            engine,
            TurnRequest(session_id="s", turn_id="t", prompt="x"),
        )
        assert len(failed) == 1
        assert isinstance(failed[0], EngineError)
        assert failed[0].code == "internal_error"
        assert "worker down detail" not in failed[0].message


async def test_worker_engine_parses_activity_and_skips_malformed_lines() -> None:
    """Engine parses activity lines, keeps streaming, and skips malformed ones."""
    app, _calls = _make_fake_worker()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        engine = WorkerTurnEngine(
            base_url="http://worker.test",
            token=INTERNAL_TOKEN,
            http_client=client,
        )
        activity = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t1", prompt="activity"),
        )
        assert activity == [
            EngineThinkingDelta(1, "plan "),
            EngineThinkingDelta(1, "more"),
            EngineThinkingEnd(1),
            EngineToolCall(
                1,
                "toolu_1",
                "read",
                '{"file_path": "requirements.md"}',
            ),
            EngineToolResult(1, "toolu_1", "read", False, "requirements text"),
            EngineDelta("Answer"),
            EngineCompleted("Answer"),
        ]

        malformed = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t2", prompt="activity-malformed"),
        )
        assert malformed == [
            EngineThinkingDelta(2, "ok"),
            EngineThinkingEnd(2),
            EngineCompleted("Recovered"),
        ]

        no_result = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t3", prompt="activity-no-result"),
        )
        assert no_result[0] == EngineThinkingDelta(1, "only")
        assert no_result[1] == EngineToolCall(1, "t1", "x", "{}")
        assert isinstance(no_result[2], EngineError)
        assert no_result[2].code == "internal_error"
        assert no_result[2].message == (
            "The generation worker ended the turn without a result."
        )

        weird = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t4", prompt="activity-then-weird"),
        )
        assert weird[0] == EngineThinkingDelta(1, "plan")
        assert len(weird) == 2
        assert isinstance(weird[1], EngineError)
        assert weird[1].code == "internal_error"


async def test_worker_engine_parses_progress_and_skips_malformed_lines() -> None:
    """Progress lines become EngineProgress; malformed progress lines are skipped."""
    app, _calls = _make_fake_worker()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        engine = WorkerTurnEngine(
            base_url="http://worker.test",
            token=INTERNAL_TOKEN,
            http_client=client,
        )
        progress = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t1", prompt="progress"),
        )
        assert progress == [
            EngineProgress(
                stage="planning",
                title="Planning the page",
                detail="Reviewing starter",
                plan=[
                    {
                        "id": "a",
                        "label": "Understand request",
                        "status": "in_progress",
                    },
                ],
            ),
            EngineDelta("x"),
            EngineCompleted("x"),
        ]

        malformed = await _collect(
            engine,
            TurnRequest(session_id="s1", turn_id="t2", prompt="progress-malformed"),
        )
        assert malformed == [
            EngineProgress(stage="planning", title="T", detail=None, plan=[]),
            EngineCompleted("ok"),
        ]
