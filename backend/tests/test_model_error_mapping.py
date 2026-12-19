"""Tests for friendly oversized model request error mapping (#93)."""

import json
import logging

import pytest

from atoms_backend.services.model_errors import (
    MODEL_REQUEST_TOO_LARGE_MESSAGE,
    normalize_model_failure,
)
from atoms_backend.worker import harness_child
from tests.auth_helpers import authenticated_test_client
from tests.ws_helpers import (
    create_ws_session,
    get_session,
    make_ws_app,
    prepare_test_database,
    recv_status,
    start_pending_execution,
)

RAW_TOO_LARGE = "The request body is too large."


def _turn_end_error(
    message: str,
    *,
    code: str | None = None,
    status: object = None,
) -> dict[str, object]:
    """Build one Harness turn/end error event."""
    error: dict[str, object] = {"message": message}
    if code is not None:
        error["code"] = code
    if status is not None:
        error["status"] = status
    return {
        "type": "turn/end",
        "data": {
            "turn": 1,
            "reason": {"kind": "error", "error": error},
        },
    }


@pytest.mark.parametrize(
    ("message", "code", "status"),
    [
        (RAW_TOO_LARGE, "HTTP_413", 413),
        (RAW_TOO_LARGE, None, None),
        ("Upstream model response: request too large", "HTTP_413", 413),
        (RAW_TOO_LARGE, "payload_too_large", None),
        ("provider error The request body is too large.", None, "413"),
    ],
)
def test_result_from_run_maps_oversized_model_errors(
    message: str,
    code: str | None,
    status: object,
) -> None:
    """Model-gateway/provider 413s map to the friendly model_error constant."""
    mapped = harness_child.result_from_run(
        "",
        "error",
        [_turn_end_error(message, code=code, status=status)],
    )
    assert mapped == {
        "type": "result",
        "outcome": "error",
        "code": "model_error",
        "message": MODEL_REQUEST_TOO_LARGE_MESSAGE,
    }
    assert RAW_TOO_LARGE not in str(mapped)


def test_result_from_run_preserves_other_error_mappings() -> None:
    """Non-oversize errors keep their existing codes/messages."""
    http_404 = harness_child.result_from_run(
        "",
        "error",
        [_turn_end_error("not found", code="HTTP_404", status=404)],
    )
    assert http_404 == {
        "type": "result",
        "outcome": "error",
        "code": "model_error",
        "message": "not found",
    }
    agent = harness_child.result_from_run(
        "",
        "error",
        [_turn_end_error("Tool refused", code="TOOL_ERROR")],
    )
    assert agent["code"] == "agent_error"
    timeout = harness_child.result_from_run(
        "",
        "error",
        [_turn_end_error("timeout waiting", code="TIMEOUT")],
    )
    assert timeout["code"] == "timeout"


def test_result_from_run_redacts_secrets_even_with_too_large_status() -> None:
    """Mapped too-large results never expose raw message secrets."""
    worker_credential = "worker-token-xyz"
    mapped = harness_child.result_from_run(
        "",
        "error",
        [
            _turn_end_error(
                f"failed with {worker_credential}: {RAW_TOO_LARGE}", status=413
            )
        ],
        secrets=(worker_credential,),
    )
    assert mapped["code"] == "model_error"
    assert mapped["message"] == MODEL_REQUEST_TOO_LARGE_MESSAGE
    assert worker_credential not in str(mapped)


def test_result_from_exception_maps_oversized_model_errors() -> None:
    """Exception paths map status 413/raw phrase without leaking raw details."""

    class HttpTooLargeError(Exception):
        def __init__(self, message: str) -> None:
            super().__init__(message)
            self.status_code = 413

    mapped = harness_child.result_from_exception(
        HttpTooLargeError(RAW_TOO_LARGE),
    )
    assert mapped == {
        "type": "result",
        "outcome": "error",
        "code": "model_error",
        "message": MODEL_REQUEST_TOO_LARGE_MESSAGE,
    }

    rpc = type("JsonRpcError", (Exception,), {})(
        f"provider error: {RAW_TOO_LARGE}",
    )
    rpc_mapped = harness_child.result_from_exception(rpc)
    assert rpc_mapped["code"] == "model_error"
    assert rpc_mapped["message"] == MODEL_REQUEST_TOO_LARGE_MESSAGE
    assert RAW_TOO_LARGE not in str(rpc_mapped)

    timeout = harness_child.result_from_exception(TimeoutError("slow"))
    assert timeout == {
        "type": "result",
        "outcome": "error",
        "code": "timeout",
        "message": "The model request timed out.",
    }


def test_result_from_run_does_not_reclassify_generic_tool_text() -> None:
    """Generic too-large wording in unrelated agent/tool errors stays unchanged."""
    agent_message = "User wrote: my tool said content too large"
    mapped = harness_child.result_from_run(
        "",
        "error",
        [_turn_end_error(agent_message, code="AGENT")],
    )
    assert mapped == {
        "type": "result",
        "outcome": "error",
        "code": "agent_error",
        "message": agent_message,
    }

    rpc = type("JsonRpcError", (Exception,), {})(
        "tool failed: content too large for disk",
    )
    rpc_mapped = harness_child.result_from_exception(rpc)
    assert rpc_mapped == {
        "type": "result",
        "outcome": "error",
        "code": "internal_error",
        "message": "The agent runtime rejected the request.",
    }

    explicit = harness_child.result_from_run(
        "",
        "error",
        [_turn_end_error("Provider reported request too large", code="AGENT")],
    )
    assert explicit["code"] == "model_error"
    assert explicit["message"] == MODEL_REQUEST_TOO_LARGE_MESSAGE

    numbered = harness_child.result_from_run(
        "",
        "error",
        [_turn_end_error("HTTP error 413: content too large", code="AGENT")],
    )
    assert numbered["code"] == "model_error"
    assert numbered["message"] == MODEL_REQUEST_TOO_LARGE_MESSAGE


def test_normalize_model_failure_preserves_other_errors() -> None:
    """The shared normalizer only rewrites oversized-model failures."""
    assert normalize_model_failure("model_error", "Rate limited") == (
        "model_error",
        "Rate limited",
    )
    assert normalize_model_failure(
        "agent_error",
        "The request body is too large.",
    ) == ("model_error", MODEL_REQUEST_TOO_LARGE_MESSAGE)
    assert normalize_model_failure(
        "agent_error",
        "User wrote: my tool said request too large",
    ) == ("agent_error", "User wrote: my tool said request too large")
    assert normalize_model_failure(
        "agent_error",
        "Model provider reported request too large",
    ) == ("model_error", MODEL_REQUEST_TOO_LARGE_MESSAGE)
    assert normalize_model_failure(
        "model_error",
        "content too large",
    ) == ("model_error", MODEL_REQUEST_TOO_LARGE_MESSAGE)
    assert normalize_model_failure(
        "model_error",
        "Provider returned 413 with a custom message",
        status=413,
    ) == ("model_error", MODEL_REQUEST_TOO_LARGE_MESSAGE)


def test_ws_oversized_model_errors_map_friendly_and_log_safely(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WS/DB/session last_error and turn error never show the raw 413 phrase."""
    caplog.set_level(logging.WARNING, logger="atoms_backend.services.turn_coordinator")
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            prompts = [
                f"error:model_error:{RAW_TOO_LARGE}",
                "error:agent_error:Upstream request too large from provider",
            ]
            for index, prompt in enumerate(prompts):
                start_pending_execution(
                    client,
                    session["id"],
                    prompt,
                    title=f"Safe plan {index}",
                )
                frames = recv_status(ws, "failed")
                serialized = json.dumps(frames)
                assert RAW_TOO_LARGE not in serialized
                assert "Upstream request too large" not in serialized
                finished = next(
                    frame for frame in frames if frame["type"] == "turn_finished"
                )
                assert finished["finish_reason"] == "error"
                assert finished["error"] == {
                    "code": "model_error",
                    "message": MODEL_REQUEST_TOO_LARGE_MESSAGE,
                }
                session_failed = next(
                    frame["session"]
                    for frame in frames
                    if frame["type"] == "session"
                    and frame["session"]["status"] == "failed"
                )
                assert session_failed["last_error"] == MODEL_REQUEST_TOO_LARGE_MESSAGE
                stored = get_session(client, session["id"])
                assert stored["status"] == "failed"
                assert stored["last_error"] == MODEL_REQUEST_TOO_LARGE_MESSAGE

                mapping_logs = [
                    record.getMessage()
                    for record in caplog.records
                    if "event=model_error_mapped" in record.getMessage()
                ]
                assert len(mapping_logs) == index + 1
                latest = mapping_logs[-1]
                assert f"session_id={session['id']}" in latest
                assert f"turn_id={finished['turn_id']}" in latest
                assert "status=413" in latest
                assert "error_code=model_error" in latest
                assert RAW_TOO_LARGE not in latest
                assert "Upstream request too large" not in latest
            assert RAW_TOO_LARGE not in caplog.text
            assert "Upstream request too large" not in caplog.text
