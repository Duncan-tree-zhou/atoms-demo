"""Session custom route configuration persistence and serialization."""

import uuid
from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import MAX_ROUTE_NAMES
from atoms_backend.db.models.session_model import SessionRouteName
from atoms_backend.services.route_names import (
    is_route_name_style,
    validate_route_names,
)


class RouteNameConflictError(Exception):
    """Raised when normalized route names repeat or are already in use."""


def build_route_config(
    session_id: str,
    route_names: list[str],
    public_origin: str,
) -> dict[str, Any]:
    """Build the frozen route configuration response object."""
    origin = public_origin.rstrip("/")
    default_url = f"{origin}/p/{session_id}/"
    routes: list[dict[str, Any]] = [
        {
            "name": name,
            "url": f"{origin}/p/{name}/",
            "is_default": False,
        }
        for name in route_names
    ]
    routes.append(
        {
            "name": session_id,
            "url": default_url,
            "is_default": True,
        },
    )
    return {
        "session_id": session_id,
        "route_names": list(route_names),
        "default_route_name": session_id,
        "default_url": default_url,
        "routes": routes,
    }


async def load_route_names(
    db_session: AsyncSession,
    session_id: uuid.UUID,
) -> list[str]:
    """Load a session's saved route names in saved order (at most max names).

    The API only writes at most ``MAX_ROUTE_NAMES`` (1) row at position 0; the
    limit on reads also keeps responses at max 1 if legacy/out-of-band rows
    ever exist in the table.
    """
    rows = await db_session.execute(
        select(SessionRouteName.route_name)
        .where(SessionRouteName.session_id == session_id)
        .order_by(SessionRouteName.position.asc())
        .limit(MAX_ROUTE_NAMES),
    )
    return [str(name) for name in rows.scalars().fetchall()]


def ensure_unique_request_names(names: list[str]) -> None:
    """Reject duplicate names after normalization within one request."""
    seen: set[str] = set()
    for name in names:
        if name in seen:
            raise RouteNameConflictError
        seen.add(name)


async def replace_route_names(
    db_session: AsyncSession,
    session_id: uuid.UUID,
    normalized_names: list[str],
) -> list[str]:
    """Atomically replace one session's route names; return previous names.

    The caller owns the transaction/commit and filesystem synchronization. On
    conflict the transaction is rolled back by the caller, preserving prior
    rows; PostgreSQL's global unique constraint on ``route_name`` guarantees
    race safety across concurrent transactions. At most ``MAX_ROUTE_NAMES``
    (1) normalized name is accepted; more raises ``ValueError``.
    """
    if len(normalized_names) > MAX_ROUTE_NAMES:
        raise ValueError("too many normalized route names")
    for name in normalized_names:
        if not is_route_name_style(name):
            raise ValueError("normalized route name is invalid")
    ensure_unique_request_names(normalized_names)
    previous_names = await load_route_names(db_session, session_id)
    if normalized_names:
        conflict_rows = await db_session.execute(
            select(SessionRouteName.route_name).where(
                SessionRouteName.session_id != session_id,
                SessionRouteName.route_name.in_(normalized_names),
            ),
        )
        if conflict_rows.scalars().first() is not None:
            raise RouteNameConflictError
    await db_session.execute(
        sa_delete(SessionRouteName).where(
            SessionRouteName.session_id == session_id,
        ),
    )
    if normalized_names:
        insert_stmt: Any = postgresql.insert(SessionRouteName).values(
            [
                {
                    "session_id": session_id,
                    "route_name": name,
                    "position": position,
                }
                for position, name in enumerate(normalized_names)
            ],
        )
        statement: Any = insert_stmt.on_conflict_do_nothing(
            index_elements=[SessionRouteName.route_name],
        ).returning(SessionRouteName.route_name)
        result: Any = await db_session.execute(statement)
        inserted: list[str] = [
            str(raw_name) for raw_name in result.scalars().fetchall()
        ]
        if len(inserted) != len(normalized_names):
            raise RouteNameConflictError
    return previous_names


def validate_config_route_names(raw: object) -> list[str]:
    """Validate/normalize a submitted route_names value (400 request errors)."""
    return validate_route_names(raw)
