"""Serialization helpers for session, message, plan, and turn API objects."""

from datetime import datetime
from typing import Any

from atoms_backend.db.models.session_model import (
    Message,
    MessageRole,
    Plan,
    Session,
    Turn,
    TurnStatus,
)
from atoms_backend.services.path_sanitizer import AssistantPathSanitizer
from atoms_backend.services.progress import derived_final_fallback_text
from atoms_backend.time_utils import format_iso_utc, utc_now


def serialize_session(session: Session) -> dict[str, Any]:
    """Serialize a Session model to the frozen API contract shape."""
    return {
        "id": str(session.id),
        "title": session.title,
        "status": session.status.value,
        "published_url": session.published_url,
        "published_at": (
            format_iso_utc(session.published_at)
            if session.published_at is not None
            else None
        ),
        "last_error": session.last_error,
        "created_at": format_iso_utc(session.created_at),
        "updated_at": format_iso_utc(session.updated_at),
    }


def serialize_message(
    message: Message,
    *,
    assistant_path_sanitizer: AssistantPathSanitizer | None = None,
) -> dict[str, Any]:
    """Serialize a Message model to the frozen API contract shape."""
    content = message.content
    if assistant_path_sanitizer is not None and message.role == MessageRole.ASSISTANT:
        content = assistant_path_sanitizer.sanitize(content)
    return {
        "id": str(message.id),
        "role": message.role.value,
        "content": content,
        "turn_id": str(message.turn_id) if message.turn_id is not None else None,
        "created_at": format_iso_utc(message.created_at),
    }


def serialize_plan(plan: Plan) -> dict[str, Any]:
    """Serialize a Plan model to the frozen API contract shape."""
    raw_steps = plan.steps if isinstance(plan.steps, list) else []
    steps = [
        {
            "id": step.get("id"),
            "title": step.get("title"),
            "detail": step.get("detail"),
        }
        for step in raw_steps
        if isinstance(step, dict)
    ]
    return {
        "plan_id": str(plan.plan_id),
        "turn_id": str(plan.turn_id),
        "title": plan.title,
        "summary": plan.summary,
        "steps": steps,
        "status": plan.status.value,
        "created_at": format_iso_utc(plan.created_at),
        "decided_at": (
            format_iso_utc(plan.decided_at) if plan.decided_at is not None else None
        ),
    }


_TERMINAL_PROGRESS_STATUS = {
    TurnStatus.COMPLETED: "done",
    TurnStatus.CANCELLED: "cancelled",
    TurnStatus.ERROR: "error",
}


def _synthesize_terminal_progress(
    progress: dict[str, Any],
    turn_status: TurnStatus,
    now: datetime,
) -> dict[str, Any]:
    """Return a terminal progress snapshot for a terminal turn."""
    final_status = _TERMINAL_PROGRESS_STATUS[turn_status]
    synthesized = {
        "stage": progress.get("stage", "analyzing"),
        "title": progress.get("title"),
        "detail": progress.get("detail"),
        "plan": progress.get("plan", []),
        "status": final_status,
        "source": progress.get("source", "derived"),
        "updated_at": format_iso_utc(now),
    }
    fallback_title, fallback_detail = derived_final_fallback_text(final_status)
    if not isinstance(synthesized["title"], str) or not synthesized["title"]:
        synthesized["title"] = fallback_title
        if synthesized["detail"] is None:
            synthesized["detail"] = fallback_detail
    if not isinstance(synthesized["plan"], list):
        synthesized["plan"] = []
    return synthesized


def serialize_turn(
    turn: Turn,
    *,
    plan: Plan | None = None,
    progress: dict[str, Any] | None = None,
    activity: list[dict[str, Any]] | None = None,
    truncated: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Serialize a Turn model plus its plan/progress/activity history."""
    serialized_progress: dict[str, Any] | None = None
    if isinstance(progress, dict):
        if (
            turn.status in _TERMINAL_PROGRESS_STATUS
            and progress.get("status") == "running"
        ):
            serialized_progress = _synthesize_terminal_progress(
                progress,
                turn.status,
                now if now is not None else utc_now(),
            )
        else:
            serialized_progress = dict(progress)
    return {
        "turn_id": str(turn.turn_id),
        "kind": turn.kind.value,
        "status": turn.status.value,
        "plan": (
            serialize_plan(plan)
            if plan is not None and turn.kind.value == "planning"
            else None
        ),
        "progress": serialized_progress,
        "activity": list(activity) if activity is not None else [],
        "truncated": bool(truncated),
        "created_at": format_iso_utc(turn.created_at),
        "updated_at": format_iso_utc(turn.updated_at),
    }
