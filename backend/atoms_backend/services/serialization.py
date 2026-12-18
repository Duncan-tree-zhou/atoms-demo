"""Serialization helpers for session and message API objects."""

from typing import Any

from atoms_backend.db.models.session_model import Message, Session
from atoms_backend.time_utils import format_iso_utc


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


def serialize_message(message: Message) -> dict[str, Any]:
    """Serialize a Message model to the frozen API contract shape."""
    return {
        "id": str(message.id),
        "role": message.role.value,
        "content": message.content,
        "created_at": format_iso_utc(message.created_at),
    }
