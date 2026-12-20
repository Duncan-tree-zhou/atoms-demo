"""Contract tests for GET/PUT /api/sessions/{id}/config."""

import asyncio
import json
import threading
import uuid
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from sqlalchemy import select

import atoms_backend.web.api.sessions.config as config_api
from atoms_backend.db.models.session_model import (
    Session,
    SessionRouteName,
    SessionStatus,
)
from atoms_backend.services.published_aliases import (
    PublishedAliasConflictError,
    PublishedAliasError,
)
from atoms_backend.settings import settings
from tests.feature_helpers import feature_client

PUBLIC_ORIGIN = "https://atoms.treezh.com"
CONFLICT_ENVELOPE = {
    "error": {
        "code": "route_name_conflict",
        "message": "Route name is already in use.",
    },
}


async def _create_session(client: AsyncClient, title: str = "config") -> str:
    response = await client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201
    return str(response.json()["id"])


async def _set_session_status(
    app: Any,
    session_id: str,
    status: SessionStatus,
    *,
    updated_at: Any = None,
    published_url: str | None = None,
    published_at: Any = None,
) -> None:
    async with app.state.db_session_factory() as db:
        row = await db.get(Session, uuid.UUID(session_id))
        assert row is not None
        row.status = status
        if updated_at is not None:
            row.updated_at = updated_at
        if published_url is not None:
            row.published_url = published_url
        if published_at is not None:
            row.published_at = published_at
        await db.commit()


async def _get_session_row(app: Any, session_id: str) -> Session:
    async with app.state.db_session_factory() as db:
        row = await db.get(Session, uuid.UUID(session_id))
        assert row is not None
        return row


async def _seed_published_snapshot(
    data_dir: Any,
    session_id: str,
    html: str = "<html><head><title>x</title></head><body>site</body></html>",
) -> None:
    root = data_dir / "published"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o755)
    snapshot = root / session_id
    snapshot.mkdir(parents=True, exist_ok=True)
    snapshot.chmod(0o755)
    (snapshot / "index.html").write_text(html, encoding="utf-8")
    (snapshot / "index.html").chmod(0o644)


@pytest.mark.anyio
async def test_config_get_default_contract_and_no_store(
    monkeypatch: MonkeyPatch,
) -> None:
    """GET config returns the frozen default object without changing session."""
    monkeypatch.setattr(settings, "public_origin", PUBLIC_ORIGIN + "/")
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client)
        before = await _get_session_row(app, session_id)
        order_before = [
            item["id"]
            for item in (await client.get("/api/sessions")).json()["sessions"]
        ]
        response = await client.get(f"/api/sessions/{session_id}/config")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-type"].startswith("application/json")
        default_url = f"{PUBLIC_ORIGIN}/p/{session_id}/"
        assert response.json() == {
            "session_id": session_id,
            "route_names": [],
            "default_route_name": session_id,
            "default_url": default_url,
            "routes": [
                {
                    "name": session_id,
                    "url": default_url,
                    "is_default": True,
                },
            ],
        }
        after = await _get_session_row(app, session_id)
        assert after.updated_at == before.updated_at
        assert after.status == before.status
        assert after.published_url == before.published_url
        assert after.published_at == before.published_at
        order_after = [
            item["id"]
            for item in (await client.get("/api/sessions")).json()["sessions"]
        ]
        assert order_after == order_before


@pytest.mark.anyio
async def test_config_get_auth_unknown_and_malformed() -> None:
    """Config GET requires auth and returns exact 404 for unknown ids."""
    async with feature_client() as (app, client, _publish):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=2.0,
        ) as anonymous:
            unauth = await anonymous.get(f"/api/sessions/{uuid.uuid4()}/config")
            unauth_put = await anonymous.put(
                f"/api/sessions/{uuid.uuid4()}/config",
                json={"route_names": ["my-shop"]},
            )
        for response in (unauth, unauth_put):
            assert response.status_code == 401
            assert response.json() == {
                "error": {
                    "code": "not_authenticated",
                    "message": "Authentication required.",
                },
            }
            assert response.headers["cache-control"] == "no-store"
        for session_id in (str(uuid.uuid4()), "not-a-uuid"):
            missing = await client.get(f"/api/sessions/{session_id}/config")
            assert missing.status_code == 404
            assert missing.json() == {
                "error": {
                    "code": "session_not_found",
                    "message": "Session not found.",
                },
            }
            assert missing.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_config_get_works_all_statuses_and_put_rejects_deleting() -> None:
    """Config reads work in every status; deletion statuses reject PUT."""
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client)
        put = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["my-shop"]},
        )
        assert put.status_code == 200
        for status in (
            SessionStatus.IDLE,
            SessionStatus.FAILED,
            SessionStatus.AWAITING_PLAN,
            SessionStatus.DELETING,
            SessionStatus.DELETE_READY,
            SessionStatus.DELETE_FAILED,
        ):
            await _set_session_status(app, session_id, status)
            got = await client.get(f"/api/sessions/{session_id}/config")
            assert got.status_code == 200
            assert got.json()["route_names"] == ["my-shop"]
            if status in {
                SessionStatus.DELETING,
                SessionStatus.DELETE_READY,
                SessionStatus.DELETE_FAILED,
            }:
                put_cases: list[dict[str, Any]] = [
                    {"json": {"route_names": []}},
                    {"json": {"route_names": ["Bad_Name"]}},
                    {"content": b"{", "headers": {"content-type": "text/plain"}},
                ]
                for kwargs in put_cases:
                    rejected = await client.put(
                        f"/api/sessions/{session_id}/config",
                        **kwargs,
                    )
                    assert rejected.status_code == 409
                    assert rejected.json()["error"]["code"] == "session_deleting"
                    assert rejected.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_config_put_normalization_order_idempotence_and_metadata(
    monkeypatch: MonkeyPatch,
) -> None:
    """PUT normalizes ASCII-lowercase, preserves order, and leaves session alone."""
    monkeypatch.setattr(settings, "public_origin", "https://example.test/")
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client)
        before = await _get_session_row(app, session_id)
        long_name = "a" + "b" * 62 + "9"
        assert len(long_name) == 64
        response = await client.put(
            f"/api/sessions/{session_id}/config",
            json={
                "route_names": [
                    " My-Shop ",
                    "LANDING",
                    "a",
                    "a--b",
                    long_name,
                ],
                "ignored_extra": {"x": 1},
            },
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        expected_names = ["my-shop", "landing", "a", "a--b", long_name]
        origin = "https://example.test"
        expected_body = {
            "session_id": session_id,
            "route_names": expected_names,
            "default_route_name": session_id,
            "default_url": f"{origin}/p/{session_id}/",
            "routes": [
                {
                    "name": name,
                    "url": f"{origin}/p/{name}/",
                    "is_default": False,
                }
                for name in expected_names
            ]
            + [
                {
                    "name": session_id,
                    "url": f"{origin}/p/{session_id}/",
                    "is_default": True,
                },
            ],
        }
        assert response.json() == expected_body
        got = await client.get(f"/api/sessions/{session_id}/config")
        assert got.json() == expected_body

        after = await _get_session_row(app, session_id)
        assert after.updated_at == before.updated_at
        assert after.status == before.status
        assert after.published_url == before.published_url
        assert after.published_at == before.published_at

        # Idempotent identical save returns the same object.
        same = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": expected_names},
        )
        assert same.status_code == 200
        assert same.json() == expected_body

        # Reorder preserves submitted order.
        reordered = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["landing", "my-shop"]},
        )
        assert reordered.status_code == 200
        assert reordered.json()["route_names"] == ["landing", "my-shop"]
        assert [r["name"] for r in reordered.json()["routes"]] == [
            "landing",
            "my-shop",
            session_id,
        ]

        # Empty list clears aliases and keeps the default route.
        cleared = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": []},
        )
        assert cleared.status_code == 200
        assert cleared.json()["route_names"] == []
        assert cleared.json()["routes"] == [
            {
                "name": session_id,
                "url": f"{origin}/p/{session_id}/",
                "is_default": True,
            },
        ]
        async with app.state.db_session_factory() as db:
            rows = (
                (
                    await db.execute(
                        select(SessionRouteName).where(
                            SessionRouteName.session_id == uuid.UUID(session_id),
                        ),
                    )
                )
                .scalars()
                .all()
            )
            assert rows == []


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b'{"route_names":[]}', {"content-type": "text/plain"}),
        (b'{"route_names":[]}', {}),
        (b"{", {"content-type": "application/json"}),
        (b"[]", {"content-type": "application/json"}),
        (b'"x"', {"content-type": "application/json"}),
        (b"null", {"content-type": "application/json"}),
        (b"1", {"content-type": "application/json"}),
        (b"{}", {"content-type": "application/json"}),
        (
            b'{"route_names":"my-shop"}',
            {"content-type": "application/json"},
        ),
        (b'{"route_names":[1]}', {"content-type": "application/json"}),
        (b'{"route_names":[null]}', {"content-type": "application/json"}),
        (b'{"route_names":[["a"]]}', {"content-type": "application/json"}),
        (
            b'{"route_names":["a","b","c","d","e","f"]}',
            {"content-type": "application/json"},
        ),
        (b'{"route_names":[""]}', {"content-type": "application/json"}),
        (b'{"route_names":["   "]}', {"content-type": "application/json"}),
        (b'{"route_names":["-abc"]}', {"content-type": "application/json"}),
        (b'{"route_names":["abc-"]}', {"content-type": "application/json"}),
        (
            b'{"route_names":["Bad_Name"]}',
            {"content-type": "application/json"},
        ),
        (
            b'{"route_names":["has space"]}',
            {"content-type": "application/json"},
        ),
        (
            '{"route_names":["ümlaut"]}'.encode(),
            {"content-type": "application/json"},
        ),
        (
            json.dumps({"route_names": ["a" * 65]}).encode(),
            {"content-type": "application/json"},
        ),
        (b'{"route_names":["a/b"]}', {"content-type": "application/json"}),
        (b'{"route_names":[".."]}', {"content-type": "application/json"}),
        (b'{"route_names":["%2e"]}', {"content-type": "application/json"}),
        (
            b'{"route_names":["11111111-1111-4111-8111-111111111111"]}',
            {"content-type": "application/json"},
        ),
        (
            b'{"route_names":["11111111-1111-4111-8111-111111111111"]}'.replace(
                b"1111-4111",
                b"1111-4111",
            ).upper(),
            {"content-type": "application/json"},
        ),
        (
            b'{"route_names":["aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"]}',
            {"content-type": "application/json"},
        ),
        (
            b'{"route_names":["not_valid"]}',
            {"content-type": "application/json"},
        ),
        (
            b'{"route_names":[1], "extra": NaN}',
            {"content-type": "application/json"},
        ),
    ],
)
@pytest.mark.anyio
async def test_config_put_400_validation_field_reasons(
    body: bytes,
    headers: dict[str, str],
) -> None:
    """Invalid bodies/names return 400 invalid_request with field-level message."""
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client)
        initial = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["keep-me"]},
        )
        assert initial.status_code == 200
        response = await client.put(
            f"/api/sessions/{session_id}/config",
            content=body,
            headers=headers,
        )
        assert response.status_code == 400
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-type"].startswith("application/json")
        payload = response.json()
        assert payload["error"]["code"] == "invalid_request"
        message = payload["error"]["message"]
        assert isinstance(message, str) and message
        if headers.get("content-type") == "application/json":
            if b"NaN" in body:
                assert "route_names" in message or "JSON" in message
            elif body not in {b"{", b"[]", b'"x"', b"null", b"1"}:
                assert "route_names" in message
        got = await client.get(f"/api/sessions/{session_id}/config")
        assert got.json()["route_names"] == ["keep-me"]


@pytest.mark.anyio
async def test_config_put_conflicts_exact_envelope_and_validation_precedence(
    monkeypatch: MonkeyPatch,
) -> None:
    """Duplicate/other-session conflicts return the exact 409 envelope."""
    monkeypatch.setattr(settings, "public_origin", PUBLIC_ORIGIN)
    async with feature_client() as (app, client, _publish):
        session_a = await _create_session(client, "A")
        session_b = await _create_session(client, "B")
        assert (
            await client.put(
                f"/api/sessions/{session_a}/config",
                json={"route_names": ["my-shop", "landing"]},
            )
        ).status_code == 200
        conflict = await client.put(
            f"/api/sessions/{session_b}/config",
            json={"route_names": ["my-shop"]},
        )
        assert conflict.status_code == 409
        assert conflict.headers["cache-control"] == "no-store"
        assert conflict.json() == CONFLICT_ENVELOPE
        assert (await client.get(f"/api/sessions/{session_b}/config")).json()[
            "route_names"
        ] == []

        assert (
            await client.put(
                f"/api/sessions/{session_b}/config",
                json={"route_names": ["stable"]},
            )
        ).status_code == 200
        conflict_again = await client.put(
            f"/api/sessions/{session_b}/config",
            json={"route_names": [" LANDING "]},
        )
        assert conflict_again.status_code == 409
        assert conflict_again.json() == CONFLICT_ENVELOPE
        assert (await client.get(f"/api/sessions/{session_b}/config")).json()[
            "route_names"
        ] == ["stable"]

        duplicate = await client.put(
            f"/api/sessions/{session_a}/config",
            json={"route_names": ["MY-SHOP", "my-shop"]},
        )
        assert duplicate.status_code == 409
        assert duplicate.json() == CONFLICT_ENVELOPE
        assert (await client.get(f"/api/sessions/{session_a}/config")).json()[
            "route_names"
        ] == ["my-shop", "landing"]

        # Validation (step 3) wins over conflict (step 4).
        invalid_and_conflict = await client.put(
            f"/api/sessions/{session_b}/config",
            json={"route_names": ["LANDING", "Bad_Name"]},
        )
        assert invalid_and_conflict.status_code == 400
        assert invalid_and_conflict.json()["error"]["code"] == "invalid_request"
        assert (await client.get(f"/api/sessions/{session_b}/config")).json()[
            "route_names"
        ] == ["stable"]

        # Precedence (1) session existence, (2) deletion status, before body.
        unknown = await client.put(
            f"/api/sessions/{uuid.uuid4()}/config",
            content=b"{",
            headers={"content-type": "application/json"},
        )
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "session_not_found"
        malformed = await client.put(
            "/api/sessions/not-a-uuid/config",
            json={"route_names": ["x"]},
        )
        assert malformed.status_code == 404
        assert malformed.json()["error"]["code"] == "session_not_found"

        await _set_session_status(app, session_a, SessionStatus.DELETE_READY)
        deleting_invalid = await client.put(
            f"/api/sessions/{session_a}/config",
            content=b"{",
            headers={"content-type": "text/plain"},
        )
        assert deleting_invalid.status_code == 409
        assert deleting_invalid.json()["error"]["code"] == "session_deleting"
        assert (await client.get(f"/api/sessions/{session_a}/config")).json()[
            "route_names"
        ] == ["my-shop", "landing"]


@pytest.mark.anyio
async def test_config_put_db_and_alias_failures_rollback_with_safe_500(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
    isolated_data_dir: Any,
) -> None:
    """DB/sync failures return generic 500s and preserve prior DB/fs state."""
    configure_origin = PUBLIC_ORIGIN
    monkeypatch.setattr(settings, "public_origin", configure_origin)
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client)
        await _seed_published_snapshot(isolated_data_dir, session_id)
        assert (
            await client.put(
                f"/api/sessions/{session_id}/config",
                json={"route_names": ["keep"]},
            )
        ).status_code == 200
        published_root = isolated_data_dir / "published"
        assert (published_root / "keep").is_symlink()
        assert not (published_root / "next").exists()

        original_replace = config_api.replace_route_names

        async def _fail_replace(*_args: object, **_kwargs: object) -> list[str]:
            raise RuntimeError("db-secret-detail")

        monkeypatch.setattr(config_api, "replace_route_names", _fail_replace)
        failed_db = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["next"]},
        )
        assert failed_db.status_code == 500
        assert failed_db.json() == {
            "error": {
                "code": "internal_error",
                "message": "Internal server error.",
            },
        }
        assert failed_db.headers["cache-control"] == "no-store"
        assert "db-secret-detail" not in failed_db.text
        assert (await client.get(f"/api/sessions/{session_id}/config")).json()[
            "route_names"
        ] == ["keep"]
        assert (published_root / "keep").is_symlink()
        assert not (published_root / "next").exists()
        monkeypatch.setattr(config_api, "replace_route_names", original_replace)

        original_sync = config_api.sync_alias_mappings

        def _fail_sync(*_args: object, **_kwargs: object) -> Any:
            raise PublishedAliasError("alias-secret-detail")

        monkeypatch.setattr(config_api, "sync_alias_mappings", _fail_sync)
        failed_sync = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["next"]},
        )
        assert failed_sync.status_code == 500
        assert failed_sync.json()["error"]["code"] == "internal_error"
        assert "alias-secret-detail" not in failed_sync.text
        assert (await client.get(f"/api/sessions/{session_id}/config")).json()[
            "route_names"
        ] == ["keep"]
        assert (published_root / "keep").is_symlink()
        assert not (published_root / "next").exists()

        def _conflict_sync(*_args: object, **_kwargs: object) -> Any:
            raise PublishedAliasConflictError("occupied")

        monkeypatch.setattr(config_api, "sync_alias_mappings", _conflict_sync)
        conflict = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["next"]},
        )
        assert conflict.status_code == 409
        assert conflict.json() == CONFLICT_ENVELOPE
        assert conflict.headers["cache-control"] == "no-store"
        assert (await client.get(f"/api/sessions/{session_id}/config")).json()[
            "route_names"
        ] == ["keep"]
        assert (published_root / "keep").is_symlink()
        assert not (published_root / "next").exists()
        monkeypatch.setattr(config_api, "sync_alias_mappings", original_sync)

        async def _fail_load(*_args: object, **_kwargs: object) -> list[str]:
            raise RuntimeError("load-secret-detail")

        monkeypatch.setattr(config_api, "load_route_names", _fail_load)
        failed_get = await client.get(f"/api/sessions/{session_id}/config")
        assert failed_get.status_code == 500
        assert failed_get.json() == {
            "error": {
                "code": "internal_error",
                "message": "Internal server error.",
            },
        }
        assert failed_get.headers["cache-control"] == "no-store"
        assert "load-secret-detail" not in failed_get.text


@pytest.mark.anyio
async def test_config_put_concurrent_claim_exactly_one_wins_and_keeps_state(
    monkeypatch: MonkeyPatch,
    isolated_data_dir: Any,
) -> None:
    """Concurrent claims of one route name use the DB unique constraint."""
    monkeypatch.setattr(settings, "public_origin", PUBLIC_ORIGIN)
    async with feature_client() as (app, client, _publish):
        session_a = await _create_session(client, "A")
        session_b = await _create_session(client, "B")
        session_c = await _create_session(client, "C")
        initial = {
            session_a: ["alpha"],
            session_b: ["beta"],
            session_c: ["gamma"],
        }
        # Published snapshots exist before the initial configs so mappings sync.
        for session_id in initial:
            await _seed_published_snapshot(isolated_data_dir, session_id)
        for session_id, names in initial.items():
            response = await client.put(
                f"/api/sessions/{session_id}/config",
                json={"route_names": names},
            )
            assert response.status_code == 200

        barrier = asyncio.Barrier(3)
        original_replace = config_api.replace_route_names

        async def gated_replace(*args: Any, **kwargs: Any) -> list[str]:
            await barrier.wait()
            result: list[str] = await original_replace(*args, **kwargs)
            return result

        monkeypatch.setattr(config_api, "replace_route_names", gated_replace)
        responses = await asyncio.gather(
            *[
                client.put(
                    f"/api/sessions/{session_id}/config",
                    json={"route_names": ["race-name"]},
                )
                for session_id in initial
            ],
        )
        statuses = [response.status_code for response in responses]
        assert statuses.count(200) == 1
        assert statuses.count(409) == 2
        winner_index = statuses.index(200)
        winner = list(initial)[winner_index]
        for response in responses:
            if response.status_code == 409:
                assert response.json() == CONFLICT_ENVELOPE
        async with app.state.db_session_factory() as db:
            race_rows = (
                (
                    await db.execute(
                        select(SessionRouteName).where(
                            SessionRouteName.route_name == "race-name",
                        ),
                    )
                )
                .scalars()
                .all()
            )
            assert len(race_rows) == 1
            assert str(race_rows[0].session_id) == winner
        for session_id, initial_names in initial.items():
            got = (await client.get(f"/api/sessions/{session_id}/config")).json()
            expected = ["race-name"] if session_id == winner else initial_names
            assert got["route_names"] == expected
        published_root = isolated_data_dir / "published"
        race_alias = published_root / "race-name"
        assert race_alias.is_symlink()
        assert race_alias.readlink().as_posix() == winner
        for session_id, old_names in initial.items():
            for old_name in old_names:
                old_alias = published_root / old_name
                if session_id == winner:
                    assert not old_alias.exists()
                else:
                    assert old_alias.is_symlink()
                    assert old_alias.readlink().as_posix() == session_id


@pytest.mark.anyio
async def test_config_put_route_name_trim_matches_frontend_js_trim() -> None:
    """Backend trims the same whitespace set as frontend String.trim()."""
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client)
        valid_cases = [
            (" \u00a0My-Shop\u00a0 ", "my-shop"),
            ("\u3000landing\u3000", "landing"),
            ("\ufeffshop\ufeff", "shop"),
            ("\t\n\r\v\fother-site\t\n", "other-site"),
        ]
        for raw_name, expected in valid_cases:
            response = await client.put(
                f"/api/sessions/{session_id}/config",
                json={"route_names": [raw_name]},
            )
            assert response.status_code == 200, raw_name
            assert response.json()["route_names"] == [expected]
        assert (
            await client.put(
                f"/api/sessions/{session_id}/config",
                json={"route_names": ["keep-me"]},
            )
        ).status_code == 200
        invalid_cases = [
            "\u0085my-shop",
            "my-shop\u0085",
            "\u001cmy-shop",
            "my-shop\u001f",
            "\u00a0",
            "\u0085",
        ]
        for raw_name in invalid_cases:
            response = await client.put(
                f"/api/sessions/{session_id}/config",
                json={"route_names": [raw_name]},
            )
            assert response.status_code == 400, repr(raw_name)
            body = response.json()
            assert body["error"]["code"] == "invalid_request"
            assert "route_names[0]" in body["error"]["message"]
            assert (await client.get(f"/api/sessions/{session_id}/config")).json()[
                "route_names"
            ] == ["keep-me"]


@pytest.mark.anyio
async def test_config_put_cancellation_rolls_back_inflight_alias_sync(
    isolated_data_dir: Any,
    monkeypatch: MonkeyPatch,
) -> None:
    """Cancelling PUT during alias sync leaves DB and filesystem consistent."""
    state: dict[str, Any] = {
        "enabled": False,
        "started": threading.Event(),
        "release": threading.Event(),
        "cancel_wait": threading.Event(),
    }
    original_sync = config_api.sync_alias_mappings

    def _gated_sync(*args: Any, **kwargs: Any) -> Any:
        if state["enabled"]:
            state["started"].set()
            assert state["release"].wait(timeout=10.0)
        return original_sync(*args, **kwargs)

    original_wait = config_api.await_task_cancellation_safe

    async def _marked_wait(task: Any, **kwargs: Any) -> Any:
        state["cancel_wait"].set()
        return await original_wait(task, **kwargs)

    monkeypatch.setattr(config_api, "sync_alias_mappings", _gated_sync)
    monkeypatch.setattr(
        config_api,
        "await_task_cancellation_safe",
        _marked_wait,
    )
    async with feature_client() as (_app, client, _publish):
        for index, remove_mode in enumerate((False, True)):
            shop_name = f"shop-{index}"
            fresh_name = f"fresh-{index}"
            new_names = [] if remove_mode else [fresh_name]
            session_id = await _create_session(client)
            await _seed_published_snapshot(isolated_data_dir, session_id)
            initial = await client.put(
                f"/api/sessions/{session_id}/config",
                json={"route_names": [shop_name]},
            )
            assert initial.status_code == 200
            root = isolated_data_dir / "published"
            shop = root / shop_name
            fresh = root / fresh_name
            assert shop.is_symlink()
            assert shop.readlink().as_posix() == session_id
            assert not fresh.exists()

            state["started"] = threading.Event()
            state["release"] = threading.Event()
            state["cancel_wait"] = threading.Event()
            state["enabled"] = True
            put_task = asyncio.create_task(
                client.put(
                    f"/api/sessions/{session_id}/config",
                    json={"route_names": new_names},
                ),
            )
            assert await asyncio.to_thread(state["started"].wait, 5.0)

            def _release_after_cancel() -> None:
                assert state["cancel_wait"].wait(timeout=5.0)
                state["release"].set()

            release_thread = threading.Thread(
                target=_release_after_cancel,
                daemon=True,
            )
            release_thread.start()
            put_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await put_task
            release_thread.join(timeout=5.0)
            assert not release_thread.is_alive()
            assert state["cancel_wait"].is_set()
            state["enabled"] = False

            config = await client.get(f"/api/sessions/{session_id}/config")
            assert config.status_code == 200
            assert config.json()["route_names"] == [shop_name]
            assert shop.is_symlink()
            assert shop.readlink().as_posix() == session_id
            assert not fresh.exists()
