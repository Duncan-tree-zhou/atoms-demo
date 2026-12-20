"""Integration tests for HTML-entity decoding across model-authored surfaces (#72)."""

import asyncio
import json
import uuid
from typing import Any

from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from atoms_backend.db.models.session_model import (
    Message,
    Plan,
    Turn,
    TurnProgress,
)
from atoms_backend.services.task_context import TASK_DATA_END, TASK_DATA_FENCE
from atoms_backend.settings import settings
from tests.auth_helpers import authenticated_test_client
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    make_ws_app,
    prepare_test_database,
    recv_status,
    recv_until,
    seed_pending_plan,
    start_pending_execution,
)

PLAN_ENTITY_TITLE = "Chapter & Chat neighborhood book club page"
PLAN_ENTITY_SUMMARY = "A cozy page for 'Chapter & Chat' <script>alert(1)</script>."
PLAN_ENTITY_STEPS = [
    {
        "id": "inspect",
        "title": "Review Chapter & Chat notes",
        "detail": 'Check <img src=x onerror="alert(1)"> and \u2019quotes\u2019',
    },
    {
        "id": "build",
        "title": "Build & verify & page",
        "detail": "Use plain 'characters'",
    },
]
RAW_PLAN_ENTITIES = (
    "&amp;",
    "&lt;",
    "&gt;",
    "&quot;",
    "&#39;",
    "&#x2019;",
    "&#x26;",
)
RAW_PROGRESS_ENTITIES = (
    "&amp;",
    "&lt;",
    "&gt;",
    "&#39;",
    "&#8212;",
    "&#x2019;",
    "&#x27;",
    "&#x26;",
)


def _get_turns(client: TestClient, session_id: str) -> list[dict[str, Any]]:
    """Fetch persisted turns via the public endpoint."""
    response = client.get(f"/api/sessions/{session_id}/turns")
    assert response.status_code == 200
    turns: list[dict[str, Any]] = response.json()["turns"]
    return turns


def _task_data(prompt: str) -> dict[str, Any]:
    """Extract the JSON task data block from a composed prompt."""
    assert TASK_DATA_FENCE in prompt
    assert TASK_DATA_END in prompt
    start = prompt.index(TASK_DATA_FENCE) + len(TASK_DATA_FENCE)
    end = prompt.index(TASK_DATA_END, start)
    data: dict[str, Any] = json.loads(prompt[start:end].strip())
    return data


def _progress_frames(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return progress frames from a frame list."""
    return [frame for frame in frames if frame.get("type") == "progress"]


def _model_progress(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return model-sourced progress payloads from a frame list."""
    return [
        frame["progress"]
        for frame in _progress_frames(frames)
        if frame["progress"].get("source") == "model"
    ]


def _pending_plan(frames: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the pending plan payload from a frame list."""
    for frame in frames:
        if frame.get("type") != "plan":
            continue
        plan = frame["plan"]
        if plan.get("status") == "pending":
            return plan
    raise AssertionError("pending plan frame not found")


async def _raw_rows(session_id: str) -> dict[str, list[dict[str, Any]]]:
    """Read raw ORM rows to prove the database stores decoded plain text."""
    engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            sid = uuid.UUID(session_id)
            messages = list(
                (
                    await db.execute(
                        select(Message)
                        .where(Message.session_id == sid)
                        .order_by(Message.created_at.asc(), Message.id.asc()),
                    )
                )
                .scalars()
                .all(),
            )
            plans = list(
                (
                    await db.execute(
                        select(Plan)
                        .where(Plan.session_id == sid)
                        .order_by(Plan.created_at.asc(), Plan.plan_id.asc()),
                    )
                )
                .scalars()
                .all(),
            )
            turns = list(
                (
                    await db.execute(
                        select(Turn)
                        .where(Turn.session_id == sid)
                        .order_by(Turn.created_at.asc(), Turn.turn_id.asc()),
                    )
                )
                .scalars()
                .all(),
            )
            progress_rows = list(
                (
                    await db.execute(
                        select(TurnProgress).where(
                            TurnProgress.turn_id.in_(
                                [turn.turn_id for turn in turns],
                            ),
                        ),
                    )
                )
                .scalars()
                .all(),
            )
            return {
                "messages": [
                    {
                        "role": message.role.value,
                        "content": message.content,
                        "turn_id": (
                            str(message.turn_id)
                            if message.turn_id is not None
                            else None
                        ),
                    }
                    for message in messages
                ],
                "plans": [
                    {
                        "plan_id": str(plan.plan_id),
                        "turn_id": str(plan.turn_id),
                        "title": plan.title,
                        "summary": plan.summary,
                        "steps": plan.steps,
                        "status": plan.status.value,
                    }
                    for plan in plans
                ],
                "turns": [
                    {
                        "turn_id": str(turn.turn_id),
                        "kind": turn.kind.value,
                        "status": turn.status.value,
                        "requirement_history": turn.requirement_history,
                    }
                    for turn in turns
                ],
                "progress": [
                    {
                        "turn_id": str(row.turn_id),
                        "progress": row.progress,
                    }
                    for row in progress_rows
                ],
            }
    finally:
        await engine.dispose()


def test_progress_model_entities_decoded_across_ws_db_and_turns_api() -> None:  # noqa: PLR0915
    """report_progress entities decode to plain chars in WS frames, DB, API."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, sid, "progress-entities")
            frames = recv_status(ws, "idle")

        expected_title = "Building Chapter & Chat <script>alert(1)</script>"
        expected_detail = "Linking 'Petal & Pine' \u2014 \u2019shop'"
        expected_plan = [
            {
                "id": "review",
                "label": "Review & polish Chapter & Chat",
                "status": "done",
            },
            {
                "id": "verify",
                "label": "Verify <b>safe</b> & numeric",
                "status": "in_progress",
            },
        ]
        model_progress = _model_progress(frames)
        assert len(model_progress) == 2
        for progress in model_progress:
            assert progress["title"] == expected_title
            assert progress["detail"] == expected_detail
            assert progress["plan"] == expected_plan
            assert progress["stage"] == "building"
            assert len(progress["title"]) <= 80
            assert len(progress["detail"]) <= 240
            assert all(len(item["label"]) <= 60 for item in progress["plan"])
        final_model = model_progress[-1]
        assert final_model["status"] == "done"
        assert final_model["source"] == "model"

        progress_serialized = json.dumps(
            _progress_frames(frames),
            ensure_ascii=False,
        )
        for raw_entity in RAW_PROGRESS_ENTITIES:
            assert raw_entity not in progress_serialized
        assert expected_title in progress_serialized
        assert expected_detail in progress_serialized

        assistant_frame = next(
            frame for frame in frames if frame.get("type") == "assistant_message"
        )
        assert assistant_frame["message"]["content"] == (
            "Assistant says &amp; stays untouched"
        )

        turns = _get_turns(client, sid)
        execution_turn = next(turn for turn in turns if turn["kind"] == "execution")
        turn_progress = execution_turn["progress"]
        assert turn_progress["title"] == expected_title
        assert turn_progress["detail"] == expected_detail
        assert turn_progress["plan"] == expected_plan
        assert turn_progress["status"] == "done"
        assert turn_progress["source"] == "model"

        raw = asyncio.run(_raw_rows(sid))
        raw_progress = [
            row
            for row in raw["progress"]
            if row["turn_id"] == execution_turn["turn_id"]
        ]
        assert len(raw_progress) == 1
        stored = raw_progress[0]["progress"]
        assert stored["title"] == expected_title
        assert stored["detail"] == expected_detail
        assert stored["plan"] == expected_plan
        raw_stored = json.dumps(raw_progress, ensure_ascii=False)
        for raw_entity in RAW_PROGRESS_ENTITIES:
            assert raw_entity not in raw_stored

        messages = get_messages(client, sid)
        assistant = next(
            message for message in messages if message["role"] == "assistant"
        )
        assert assistant["content"] == "Assistant says &amp; stays untouched"
        raw_assistant = next(
            message for message in raw["messages"] if message["role"] == "assistant"
        )
        assert raw_assistant["content"] == "Assistant says &amp; stays untouched"


def test_plan_and_approval_message_entities_decoded_across_ws_db_and_api() -> None:  # noqa: PLR0915
    """propose_plan + derived approval decode entities in every exposed surface."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-entities"})
            planning_frames = recv_status(ws, "awaiting_plan")
            plan = _pending_plan(planning_frames)
            assert plan["status"] == "pending"
            assert plan["title"] == PLAN_ENTITY_TITLE
            assert plan["summary"] == PLAN_ENTITY_SUMMARY
            assert plan["steps"] == PLAN_ENTITY_STEPS

            planning_model_progress = _model_progress(planning_frames)
            assert planning_model_progress
            planning_progress = planning_model_progress[0]
            assert planning_progress["title"] == "Planning Chapter & Chat"
            assert planning_progress["detail"] == ("Drafting <script>alert(1)</script>")
            assert planning_progress["plan"] == [
                {
                    "id": "draft",
                    "label": "Review & plan",
                    "status": "in_progress",
                },
            ]

            plan_serialized = json.dumps(plan, ensure_ascii=False)
            for raw_entity in RAW_PLAN_ENTITIES:
                assert raw_entity not in plan_serialized
            assert PLAN_ENTITY_SUMMARY in plan_serialized
            assert 'onerror=\\"alert(1)\\"' in plan_serialized

            assistant_frame = next(
                frame
                for frame in planning_frames
                if frame.get("type") == "assistant_message"
            )
            assert assistant_frame["message"]["content"] == (
                "Plan says &amp; untouched in assistant"
            )

            turns = _get_turns(client, sid)
            assert turns[0]["kind"] == "planning"
            assert turns[0]["plan"]["title"] == PLAN_ENTITY_TITLE
            assert turns[0]["plan"]["summary"] == PLAN_ENTITY_SUMMARY
            assert turns[0]["plan"]["steps"] == PLAN_ENTITY_STEPS
            assert turns[0]["progress"]["title"] == "Planning Chapter & Chat"
            assert turns[0]["progress"]["detail"] == (
                "Drafting <script>alert(1)</script>"
            )

            raw = asyncio.run(_raw_rows(sid))
            assert len(raw["plans"]) == 1
            raw_plan = raw["plans"][0]
            assert raw_plan["title"] == PLAN_ENTITY_TITLE
            assert raw_plan["summary"] == PLAN_ENTITY_SUMMARY
            assert raw_plan["steps"] == PLAN_ENTITY_STEPS
            raw_plan_json = json.dumps(raw_plan, ensure_ascii=False)
            for raw_entity in RAW_PLAN_ENTITIES:
                assert raw_entity not in raw_plan_json
            raw_assistant = next(
                message for message in raw["messages"] if message["role"] == "assistant"
            )
            assert raw_assistant["content"] == (
                "Plan says &amp; untouched in assistant"
            )

            approval = client.post(
                f"/api/sessions/{sid}/plans/{plan['plan_id']}/approve",
            )
            assert approval.status_code == 202
            execution_frames = recv_status(ws, "idle")

        approved_plan = next(
            frame["plan"] for frame in execution_frames if frame.get("type") == "plan"
        )
        assert approved_plan["status"] == "approved"
        assert approved_plan["title"] == PLAN_ENTITY_TITLE
        assert approved_plan["summary"] == PLAN_ENTITY_SUMMARY
        assert approved_plan["steps"] == PLAN_ENTITY_STEPS

        approval_user_frame = next(
            frame for frame in execution_frames if frame.get("type") == "user_message"
        )
        expected_approval = f"Approve plan: {PLAN_ENTITY_TITLE}"
        assert approval_user_frame["turn_kind"] == "execution"
        assert approval_user_frame["message"]["role"] == "user"
        assert approval_user_frame["message"]["content"] == expected_approval
        assert approval_user_frame["message"]["content"].startswith(
            "Approve plan: ",
        )

        turns = _get_turns(client, sid)
        assert turns[0]["plan"]["status"] == "approved"
        assert turns[0]["plan"]["title"] == PLAN_ENTITY_TITLE
        assert turns[1]["kind"] == "execution"
        assert turns[1]["plan"] is None

        messages = get_messages(client, sid)
        approval_message = next(
            message
            for message in messages
            if message["role"] == "user"
            and message["content"].startswith("Approve plan:")
        )
        assert approval_message["content"] == expected_approval
        assistant = next(
            message for message in messages if message["role"] == "assistant"
        )
        assert assistant["content"] == "Plan says &amp; untouched in assistant"

        raw = asyncio.run(_raw_rows(sid))
        raw_approval = next(
            message
            for message in raw["messages"]
            if message["role"] == "user"
            and message["content"].startswith("Approve plan:")
        )
        assert raw_approval["content"] == expected_approval
        assert "&amp;" not in raw_approval["content"]
        raw_assistant = next(
            message for message in raw["messages"] if message["role"] == "assistant"
        )
        assert raw_assistant["content"] == ("Plan says &amp; untouched in assistant")

        execution_data = _task_data(fake.run_requests[1].prompt)
        assert execution_data["turn_kind"] == "execution"
        assert execution_data["approved_plan"]["title"] == PLAN_ENTITY_TITLE
        assert execution_data["approved_plan"]["summary"] == PLAN_ENTITY_SUMMARY
        assert execution_data["approved_plan"]["steps"] == PLAN_ENTITY_STEPS


def test_connect_pending_plan_snapshot_uses_decoded_stored_plan() -> None:
    """A second connection's awaiting_plan snapshot exposes decoded plan text."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as first_ws:
            first_ws.receive_json()
            first_ws.send_json({"type": "user_message", "text": "plan-entities"})
            recv_status(first_ws, "awaiting_plan")
            with client.websocket_connect(f"/api/sessions/{sid}/ws") as snapshot_ws:
                snapshot_frames = recv_until(
                    snapshot_ws,
                    lambda frame: frame.get("type") == "plan",
                )
    ready = snapshot_frames[0]
    assert ready["type"] == "ready"
    assert ready["session"]["status"] == "awaiting_plan"
    plan = _pending_plan(snapshot_frames)
    assert plan["status"] == "pending"
    assert plan["title"] == PLAN_ENTITY_TITLE
    assert plan["summary"] == PLAN_ENTITY_SUMMARY
    assert plan["steps"] == PLAN_ENTITY_STEPS
    snapshot_json = json.dumps(plan, ensure_ascii=False)
    for raw_entity in RAW_PLAN_ENTITIES:
        assert raw_entity not in snapshot_json
    assert "&amp;" not in plan["title"]
    assert "&lt;script&gt;" not in plan["summary"]


def test_legacy_plan_row_is_not_redecoded_on_read_or_approval() -> None:  # noqa: PLR0915
    """Pre-existing entity-looking Plan rows stay literal on read/approval."""
    prepare_test_database()
    app, fake = make_ws_app()
    legacy_title = "Legacy &amp; Plan"
    legacy_summary = "Legacy &lt;summary&gt; &amp; more"
    legacy_steps = [
        {
            "id": "step",
            "title": "Keep &amp; literal &quot;title&quot;",
            "detail": "Detail &#39;as stored&#39;",
        },
    ]
    with authenticated_test_client(app) as client:
        sid = create_ws_session(client)["id"]
        legacy_requirement = "legacy &amp; requirement"
        plan_id = seed_pending_plan(
            sid,
            legacy_requirement,
            title=legacy_title,
            summary=legacy_summary,
            steps=legacy_steps,
        )
        turns = _get_turns(client, sid)
        assert turns[0]["kind"] == "planning"
        assert turns[0]["plan"]["title"] == legacy_title
        assert turns[0]["plan"]["summary"] == legacy_summary
        assert turns[0]["plan"]["steps"] == legacy_steps
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            approval = client.post(f"/api/sessions/{sid}/plans/{plan_id}/approve")
            assert approval.status_code == 202
            execution_frames = recv_status(ws, "idle")
        plan_frames = [
            frame["plan"] for frame in execution_frames if frame.get("type") == "plan"
        ]
        assert plan_frames[0]["status"] == "pending"
        assert plan_frames[0]["title"] == legacy_title
        assert plan_frames[0]["summary"] == legacy_summary
        assert plan_frames[0]["steps"] == legacy_steps
        approved_plan = next(
            plan_frame
            for plan_frame in plan_frames
            if plan_frame["status"] == "approved"
        )
        assert approved_plan["title"] == legacy_title
        assert approved_plan["summary"] == legacy_summary
        assert approved_plan["steps"] == legacy_steps
        approval_user_frame = next(
            frame for frame in execution_frames if frame.get("type") == "user_message"
        )
        expected_approval = f"Approve plan: {legacy_title}"
        assert expected_approval == "Approve plan: Legacy &amp; Plan"
        assert approval_user_frame["message"]["content"] == expected_approval

        turns = _get_turns(client, sid)
        assert turns[0]["plan"]["status"] == "approved"
        assert turns[0]["plan"]["title"] == legacy_title
        assert turns[0]["plan"]["summary"] == legacy_summary
        assert turns[0]["plan"]["steps"] == legacy_steps
        messages = get_messages(client, sid)
        approval_message = next(
            message
            for message in messages
            if message["role"] == "user"
            and message["content"].startswith("Approve plan:")
        )
        assert approval_message["content"] == expected_approval
        assert "&amp;" in approval_message["content"]
        assert len(fake.run_requests) == 1
        execution_data = _task_data(fake.run_requests[0].prompt)
        assert execution_data["turn_kind"] == "execution"
        assert execution_data["approved_plan"]["title"] == legacy_title
        assert execution_data["approved_plan"]["summary"] == legacy_summary
        assert execution_data["approved_plan"]["steps"] == legacy_steps
        assert execution_data["requirement_history"] == [
            {"index": 0, "text": legacy_requirement},
        ]

        raw = asyncio.run(_raw_rows(sid))
        assert raw["plans"][0]["title"] == legacy_title
        assert raw["plans"][0]["summary"] == legacy_summary
        assert raw["plans"][0]["steps"] == legacy_steps
        raw_approval = next(
            message
            for message in raw["messages"]
            if message["role"] == "user"
            and message["content"].startswith("Approve plan:")
        )
        assert raw_approval["content"] == expected_approval


def test_raw_execution_turn_requirement_history_plan_fields_are_decoded() -> None:
    """Raw DB execution Turn.requirement_history embeds the decoded plan."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid = create_ws_session(client)["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-entities"})
            planning_frames = recv_status(ws, "awaiting_plan")
            plan = _pending_plan(planning_frames)
            approval = client.post(
                f"/api/sessions/{sid}/plans/{plan['plan_id']}/approve",
            )
            assert approval.status_code == 202
            recv_status(ws, "idle")
        raw = asyncio.run(_raw_rows(sid))
        execution_turn = next(
            turn for turn in raw["turns"] if turn["kind"] == "execution"
        )
        history = execution_turn["requirement_history"]
        assert isinstance(history, dict)
        assert history["requirement_history"] == ["plan-entities"]
        stored_plan = history["plan"]
        assert stored_plan["title"] == PLAN_ENTITY_TITLE
        assert stored_plan["summary"] == PLAN_ENTITY_SUMMARY
        assert stored_plan["steps"] == PLAN_ENTITY_STEPS
        raw_history_json = json.dumps(history, ensure_ascii=False)
        for raw_entity in RAW_PLAN_ENTITIES:
            assert raw_entity not in raw_history_json
        assert "&amp;" not in raw_history_json


def test_revision_supersedes_decoded_plan_and_uses_plain_pending_plan() -> None:
    """Revision superseded frames/prompt/turns expose the decoded prior plan."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid = create_ws_session(client)["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-entities"})
            first_frames = recv_status(ws, "awaiting_plan")
            first_plan = _pending_plan(first_frames)
            assert first_plan["title"] == PLAN_ENTITY_TITLE

            ws.send_json({"type": "user_message", "text": "revise the plan"})
            revision_frames = recv_status(ws, "awaiting_plan")
            assert revision_frames[0]["type"] == "plan"
            superseded = revision_frames[0]["plan"]
            assert superseded["plan_id"] == first_plan["plan_id"]
            assert superseded["status"] == "superseded"
            assert superseded["title"] == PLAN_ENTITY_TITLE
            assert superseded["summary"] == PLAN_ENTITY_SUMMARY
            assert superseded["steps"] == PLAN_ENTITY_STEPS

        revision_data = _task_data(fake.run_requests[1].prompt)
        assert revision_data["mode"] == "revision"
        assert revision_data["pending_plan"]["title"] == PLAN_ENTITY_TITLE
        assert revision_data["pending_plan"]["summary"] == PLAN_ENTITY_SUMMARY
        assert revision_data["pending_plan"]["steps"] == PLAN_ENTITY_STEPS

        turns = _get_turns(client, sid)
        assert turns[0]["plan"]["status"] == "superseded"
        assert turns[0]["plan"]["title"] == PLAN_ENTITY_TITLE
        assert turns[0]["plan"]["summary"] == PLAN_ENTITY_SUMMARY
        assert turns[0]["plan"]["steps"] == PLAN_ENTITY_STEPS
        assert turns[1]["plan"]["status"] == "pending"

        raw = asyncio.run(_raw_rows(sid))
        superseded_raw = next(
            plan for plan in raw["plans"] if plan["status"] == "superseded"
        )
        assert superseded_raw["title"] == PLAN_ENTITY_TITLE
        assert superseded_raw["summary"] == PLAN_ENTITY_SUMMARY
        assert superseded_raw["steps"] == PLAN_ENTITY_STEPS


def test_double_encoded_plan_and_approval_message_stay_consistent_one_pass() -> None:
    """Double-encoded entities decode once in plan; approval title matches."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid = create_ws_session(client)["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-double-entity"})
            frames = recv_status(ws, "awaiting_plan")
            plan = _pending_plan(frames)
            assert plan["title"] == "Double &amp; entity plan"
            assert plan["summary"] == "Stored once-decoded & kept literal."
            assert plan["steps"] == [
                {
                    "id": "step",
                    "title": "Keep &amp; literal",
                    "detail": "One pass only: &amp;.",
                },
            ]

            approval = client.post(
                f"/api/sessions/{sid}/plans/{plan['plan_id']}/approve",
            )
            assert approval.status_code == 202
            execution_frames = recv_status(ws, "idle")

        expected_approval = f"Approve plan: {plan['title']}"
        assert expected_approval == "Approve plan: Double &amp; entity plan"
        approval_user_frame = next(
            frame for frame in execution_frames if frame.get("type") == "user_message"
        )
        assert approval_user_frame["message"]["content"] == expected_approval

        turns = _get_turns(client, sid)
        assert turns[0]["plan"]["title"] == plan["title"]
        assert turns[0]["plan"]["summary"] == plan["summary"]
        assert turns[0]["plan"]["steps"] == plan["steps"]

        messages = get_messages(client, sid)
        approval_message = next(
            message
            for message in messages
            if message["role"] == "user"
            and message["content"].startswith("Approve plan:")
        )
        assert approval_message["content"] == expected_approval

        raw = asyncio.run(_raw_rows(sid))
        raw_plan = raw["plans"][0]
        assert raw_plan["title"] == plan["title"]
        assert raw_plan["summary"] == plan["summary"]
        assert raw_plan["steps"] == plan["steps"]
        raw_approval = next(
            message
            for message in raw["messages"]
            if message["role"] == "user"
            and message["content"].startswith("Approve plan:")
        )
        assert raw_approval["content"] == expected_approval


def test_entity_encoded_secret_and_path_redacted_across_surfaces(
    monkeypatch: MonkeyPatch,
) -> None:
    """Entity-encoded secrets/paths are redacted after decode in frames and DB."""
    secret = "S3CR3T"  # noqa: S105
    monkeypatch.setattr(settings, "deepseek_api_key", secret)
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid = create_ws_session(client)["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, sid, "progress-entities-sensitive")
            frames = recv_status(ws, "idle")

        model_progress = _model_progress(frames)
        assert len(model_progress) == 2
        running = model_progress[0]
        assert running["title"] == "Use [redacted] and <[redacted]>"
        assert running["detail"] == f"Open workspaces/{sid}/app"
        assert running["plan"] == [
            {
                "id": "clean",
                "label": "Remove [redacted]",
                "status": "in_progress",
            },
        ]
        assert model_progress[-1]["title"] == running["title"]

        frames_json = json.dumps(frames, ensure_ascii=False)
        assert secret not in frames_json
        assert "/opt/atoms-demo" not in frames_json
        assert "[redacted]" in frames_json

        turns = _get_turns(client, sid)
        turns_json = json.dumps(turns, ensure_ascii=False)
        assert secret not in turns_json
        assert "/opt/atoms-demo" not in turns_json
        assert "[redacted]" in turns_json

        raw = asyncio.run(_raw_rows(sid))
        raw_json = json.dumps(raw, ensure_ascii=False)
        assert secret not in raw_json
        assert "/opt/atoms-demo" not in raw_json
        assert "[redacted]" in raw_json
        assert f"workspaces/{sid}/app" in raw_json
