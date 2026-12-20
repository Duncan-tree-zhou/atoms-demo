"""Contract tests for GET /api/sessions/{id}/share (issue #138)."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services.publish_meta import (
    SHARE_INDEX_READ_CAP_BYTES,
    normalize_publish_file,
)
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import settings
from atoms_backend.time_utils import format_iso_utc
from tests.feature_helpers import feature_client

ORIGIN = "https://atoms.treezh.com"
SESSION_TITLE = "Petal & Pine"
PUBLISHED_AT = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
SESSION_NOT_FOUND = {
    "error": {
        "code": "session_not_found",
        "message": "Session not found.",
    },
}


@pytest.fixture(autouse=True)
def _public_origin(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "public_origin", ORIGIN + "/")


async def _create_session(
    client: AsyncClient,
    title: str = SESSION_TITLE,
) -> str:
    response = await client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201
    return str(response.json()["id"])


async def _set_session_fields(
    app: Any,
    session_id: str,
    *,
    status: SessionStatus | None = None,
    set_published: bool = False,
    published_url: str | None = None,
    set_published_at: bool = False,
    published_at: datetime | None = None,
    title: str | None = None,
) -> None:
    async with app.state.db_session_factory() as db:
        row = await db.get(Session, uuid.UUID(session_id))
        assert row is not None
        if status is not None:
            row.status = status
        if title is not None:
            row.title = title
        if set_published:
            row.published_url = published_url
        if set_published_at:
            row.published_at = published_at
        await db.commit()


def _seed_snapshot(
    data_dir: Path,
    session_id: str,
    html: str,
    *,
    files: dict[str, bytes] | None = None,
) -> Path:
    root = data_dir / "published"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o755)
    snapshot = root / session_id
    snapshot.mkdir(parents=True, exist_ok=True)
    snapshot.chmod(0o755)
    index = snapshot / "index.html"
    index.write_text(html, encoding="utf-8")
    index.chmod(0o644)
    for relative, content in (files or {}).items():
        path = snapshot / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(0o644)
    return snapshot


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.anyio
async def test_share_auth_unknown_and_no_store() -> None:
    """Auth is required; unknown/malformed ids are 404 with no-store."""
    async with feature_client() as (app, client, _publish):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=2.0,
        ) as anonymous:
            anonymous_share = await anonymous.get(
                f"/api/sessions/{uuid.uuid4()}/share",
            )
        assert anonymous_share.status_code == 401
        assert anonymous_share.json() == {
            "error": {
                "code": "not_authenticated",
                "message": "Authentication required.",
            },
        }
        assert anonymous_share.headers["cache-control"] == "no-store"
        for session_id in (str(uuid.uuid4()), "not-a-uuid"):
            missing = await client.get(f"/api/sessions/{session_id}/share")
            assert missing.status_code == 404
            assert missing.json() == SESSION_NOT_FOUND
            assert missing.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_share_unpublished_offline_and_deletion_statuses(
    isolated_data_dir: Path,
) -> None:
    """Never-published/offline/deletion statuses return published=false/urls=[]."""
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client, title="Draft Site")
        config = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["draft-alias"]},
        )
        assert config.status_code == 200
        expected = {
            "session_id": session_id,
            "published": False,
            "title": "Draft Site",
            "description": None,
            "image_url": None,
            "favicon_url": None,
            "published_at": None,
            "urls": [],
        }
        unpublished = await client.get(f"/api/sessions/{session_id}/share")
        assert unpublished.status_code == 200
        assert unpublished.headers["cache-control"] == "no-store"
        assert unpublished.json() == expected

        _seed_snapshot(
            isolated_data_dir,
            session_id,
            (
                "<html><head><title>Old Site</title>"
                '<meta name="description" content="Old description">'
                '<meta property="og:image" content="./share-card.png">'
                '<link rel="icon" href="./favicon.svg"></head></html>'
            ),
            files={"share-card.png": b"CARD", "favicon.svg": b"<svg/>"},
        )
        for status in (
            SessionStatus.DELETING,
            SessionStatus.DELETE_READY,
            SessionStatus.DELETE_FAILED,
        ):
            await _set_session_fields(
                app,
                session_id,
                status=status,
                set_published=True,
                published_url=f"{ORIGIN}/p/{session_id}/",
                set_published_at=True,
                published_at=PUBLISHED_AT,
            )
            offline = await client.get(f"/api/sessions/{session_id}/share")
            assert offline.status_code == 200
            assert offline.headers["cache-control"] == "no-store"
            assert offline.json() == expected

        await _set_session_fields(
            app,
            session_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=None,
            set_published_at=True,
            published_at=None,
        )
        never = await client.get(f"/api/sessions/{session_id}/share")
        assert never.status_code == 200
        assert never.json() == expected


@pytest.mark.anyio
async def test_share_published_manual_alias_and_urls(
    isolated_data_dir: Path,
) -> None:
    """Published manual snapshot returns metadata and the single custom alias."""
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client, title="Session Title")
        workspace = WorkspaceService(data_dir=isolated_data_dir)
        snapshot = _seed_snapshot(
            isolated_data_dir,
            session_id,
            (
                "<html><head>"
                "<title>Petal &amp; Pine</title>"
                '<meta name="description" content="Hand-poured &amp; seasonal">'
                '<meta property="og:image" content="./share-card.png">'
                '<link rel="icon" type="image/svg+xml" href="./favicon.svg">'
                "</head><body></body></html>"
            ),
            files={"share-card.png": b"CARD", "favicon.svg": b"<svg/>"},
        )
        before = _tree_bytes(snapshot)
        config = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["petal-pine"]},
        )
        assert config.status_code == 200
        assert snapshot == workspace.published_path(uuid.UUID(session_id))
        over_max = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["petal-pine", "shop"]},
        )
        assert over_max.status_code == 400
        assert over_max.json()["error"]["code"] == "invalid_request"
        await _set_session_fields(
            app,
            session_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{session_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )

        response = await client.get(f"/api/sessions/{session_id}/share")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-type"].startswith("application/json")
        assert response.json() == {
            "session_id": session_id,
            "published": True,
            "title": "Petal & Pine",
            "description": "Hand-poured & seasonal",
            "image_url": f"{ORIGIN}/p/{session_id}/share-card.png",
            "favicon_url": f"{ORIGIN}/p/{session_id}/favicon.svg",
            "published_at": format_iso_utc(PUBLISHED_AT),
            "urls": [
                {
                    "name": "petal-pine",
                    "url": f"{ORIGIN}/p/petal-pine/",
                    "is_default": False,
                },
                {
                    "name": session_id,
                    "url": f"{ORIGIN}/p/{session_id}/",
                    "is_default": True,
                },
            ],
        }
        assert _tree_bytes(snapshot) == before

        # Clearing aliases returns only the immutable default route.
        cleared = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": []},
        )
        assert cleared.status_code == 200
        after_clear = await client.get(f"/api/sessions/{session_id}/share")
        assert after_clear.status_code == 200
        assert after_clear.json()["urls"] == [
            {
                "name": session_id,
                "url": f"{ORIGIN}/p/{session_id}/",
                "is_default": True,
            },
        ]


@pytest.mark.anyio
async def test_share_legacy_external_missing_and_plain_values(
    isolated_data_dir: Path,
) -> None:
    """Legacy snapshots preserve external metadata, yield nulls, escape safe."""
    async with feature_client() as (app, client, _publish):
        # Legacy placeholder title/description with missing local files -> null.
        legacy_id = await _create_session(client, title="Legacy Session")
        _seed_snapshot(
            isolated_data_dir,
            legacy_id,
            (
                "<html><head>"
                "<title>Starter Site</title>"
                '<meta name="description" '
                'content="A minimal Vite + React starter site">'
                '<meta property="og:image" content="./missing.png">'
                '<link rel="icon" href="./missing.ico">'
                "</head></html>"
            ),
        )
        await _set_session_fields(
            app,
            legacy_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{legacy_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )
        legacy = await client.get(f"/api/sessions/{legacy_id}/share")
        assert legacy.status_code == 200
        legacy_body = legacy.json()
        assert legacy_body["published"] is True
        assert legacy_body["title"] == "Legacy Session"
        assert legacy_body["description"] == (
            "Legacy Session — website built with Aether."
        )
        assert legacy_body["image_url"] is None
        assert legacy_body["favicon_url"] is None

        # External absolute metadata is preserved; data: favicon yields null.
        external_id = await _create_session(client, title="External")
        _seed_snapshot(
            isolated_data_dir,
            external_id,
            (
                "<html><head>"
                "<title>External &amp; Site</title>"
                '<meta property="og:image" '
                'content="https://cdn.example.com/card.png?a=1&amp;b=2">'
                '<link rel="icon" href="https://cdn.example.com/icon.png">'
                "</head></html>"
            ),
        )
        await _set_session_fields(
            app,
            external_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{external_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )
        external = (await client.get(f"/api/sessions/{external_id}/share")).json()
        assert external["title"] == "External & Site"
        assert external["description"] == (
            "External & Site — website built with Aether."
        )
        assert external["image_url"] == ("https://cdn.example.com/card.png?a=1&b=2")
        assert external["favicon_url"] == "https://cdn.example.com/icon.png"

        data_id = await _create_session(client, title="Inline Favicon")
        _seed_snapshot(
            isolated_data_dir,
            data_id,
            (
                "<html><head><title>Inline</title>"
                '<link rel="icon" href="data:image/png;base64,AAAA">'
                '<meta property="og:image" content="javascript:alert(1)">'
                "</head></html>"
            ),
        )
        await _set_session_fields(
            app,
            data_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{data_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )
        inline = (await client.get(f"/api/sessions/{data_id}/share")).json()
        assert inline["favicon_url"] is None
        assert inline["image_url"] is None

        # Site-derived strings are returned as plain strings (no HTML escaping).
        plain_id = await _create_session(client, title="Plain")
        _seed_snapshot(
            isolated_data_dir,
            plain_id,
            (
                "<html><head><title>Tom &amp; &lt;b&gt;Jerry&lt;/b&gt;</title>"
                '<meta name="description" '
                'content="&lt;script&gt;alert(1)&lt;/script&gt;">'
                "</head></html>"
            ),
        )
        await _set_session_fields(
            app,
            plain_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{plain_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )
        plain = (await client.get(f"/api/sessions/{plain_id}/share")).json()
        assert plain["title"] == "Tom & <b>Jerry</b>"
        assert plain["description"] == "<script>alert(1)</script>"


@pytest.mark.anyio
async def test_share_read_cap_unreadable_and_own_route_missing_files(
    isolated_data_dir: Path,
) -> None:
    """Read cap/unreadable index fallbacks and own-route missing files yield null."""
    async with feature_client() as (app, client, _publish):
        cap_id = await _create_session(client, title="Cap Session")
        _seed_snapshot(
            isolated_data_dir,
            cap_id,
            "<html><head>"
            + ("<!--" + "x" * (513 * 1024) + "-->")
            + "<title>Too Late</title></head></html>",
        )
        await _set_session_fields(
            app,
            cap_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{cap_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )
        cap = (await client.get(f"/api/sessions/{cap_id}/share")).json()
        assert cap["title"] == "Cap Session"
        assert cap["description"] == "Cap Session — website built with Aether."

        own_id = await _create_session(client, title="Own Route")
        _seed_snapshot(
            isolated_data_dir,
            own_id,
            (
                "<html><head><title>Own</title>"
                f'<meta property="og:image" '
                f'content="{ORIGIN}/p/{own_id}/share-card.png">'
                f'<link rel="icon" href="{ORIGIN}/p/{own_id}/favicon.svg">'
                "</head></html>"
            ),
        )
        await _set_session_fields(
            app,
            own_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{own_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )
        own = (await client.get(f"/api/sessions/{own_id}/share")).json()
        assert own["image_url"] is None
        assert own["favicon_url"] is None

        # Symlinked index escaping the snapshot is unreadable -> fallbacks.
        escape_id = await _create_session(client, title="Escape Session")
        snapshot = _seed_snapshot(
            isolated_data_dir,
            escape_id,
            "<html><head><title>Real</title></head></html>",
        )
        outside = isolated_data_dir / "outside.html"
        outside.write_text("<title>Outside</title>", encoding="utf-8")
        (snapshot / "index.html").unlink()
        (snapshot / "index.html").symlink_to(outside)
        await _set_session_fields(
            app,
            escape_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{escape_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )
        escaped = (await client.get(f"/api/sessions/{escape_id}/share")).json()
        assert escaped["title"] == "Escape Session"
        assert escaped["description"] == "Escape Session — website built with Aether."
        assert escaped["image_url"] is None
        assert escaped["favicon_url"] is None

        # A snapshotted directory symlink escaping published/ is also unreadable.
        symlink_id = await _create_session(client, title="Symlink Snapshot")
        outside_dir = isolated_data_dir / "outside-snapshot"
        outside_dir.mkdir(parents=True, exist_ok=True)
        (outside_dir / "index.html").write_text(
            "<html><head><title>Outside</title></head></html>",
            encoding="utf-8",
        )
        published_root = isolated_data_dir / "published"
        published_root.mkdir(parents=True, exist_ok=True)
        published_root.chmod(0o755)
        (published_root / symlink_id).symlink_to(outside_dir)
        await _set_session_fields(
            app,
            symlink_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{symlink_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )
        symlinked = (await client.get(f"/api/sessions/{symlink_id}/share")).json()
        assert symlinked["title"] == "Symlink Snapshot"
        assert symlinked["description"] == (
            "Symlink Snapshot — website built with Aether."
        )
        assert symlinked["image_url"] is None
        assert symlinked["favicon_url"] is None


@pytest.mark.anyio
async def test_share_utf8_cap_boundary_and_unreadable_index_keep_assets(
    isolated_data_dir: Path,
) -> None:
    """API keeps metadata/root fallback assets across cap splits/unreadable index."""
    async with feature_client() as (app, client, _publish):
        unreadable_id = await _create_session(client, title="Unreadable Index")
        unreadable_snap = _seed_snapshot(
            isolated_data_dir,
            unreadable_id,
            "<html></html>",
            files={"share-card.png": b"CARD", "favicon.svg": b"<svg/>"},
        )
        (unreadable_snap / "index.html").write_bytes(b"\xff\xfe<html>")
        await _set_session_fields(
            app,
            unreadable_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{unreadable_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
        )
        unreadable = (await client.get(f"/api/sessions/{unreadable_id}/share")).json()
        assert unreadable["title"] == "Unreadable Index"
        assert unreadable["description"] == (
            "Unreadable Index — website built with Aether."
        )
        assert unreadable["image_url"] == (f"{ORIGIN}/p/{unreadable_id}/share-card.png")
        assert unreadable["favicon_url"] == (f"{ORIGIN}/p/{unreadable_id}/favicon.svg")

        boundary_id = await _create_session(client, title="Boundary Session")
        boundary_snap = _seed_snapshot(
            isolated_data_dir,
            boundary_id,
            (
                "<!doctype html><html><head><title>早期标题</title>"
                '<meta name="description" content="边界描述">'
                "</head><body>__BOUNDARY_FILLER__</body></html>"
            ),
        )
        normalize_publish_file(
            boundary_snap / "index.html",
            session_id=boundary_id,
            session_title="Boundary Session",
            public_origin=ORIGIN,
        )
        normalized = (boundary_snap / "index.html").read_text(encoding="utf-8")
        before, after = normalized.split("__BOUNDARY_FILLER__", 1)
        char = "中"
        char_bytes = char.encode("utf-8")
        cap = SHARE_INDEX_READ_CAP_BYTES
        needed = cap - 1 - len(before.encode("utf-8"))
        assert needed >= 0
        (boundary_snap / "index.html").write_text(
            before + ("a" * needed) + char + after,
            encoding="utf-8",
        )
        raw = (boundary_snap / "index.html").read_bytes()
        assert raw[cap - 1 : cap + 2] == char_bytes
        await _set_session_fields(
            app,
            boundary_id,
            status=SessionStatus.IDLE,
            set_published=True,
            published_url=f"{ORIGIN}/p/{boundary_id}/",
            set_published_at=True,
            published_at=PUBLISHED_AT,
            title="Boundary Session",
        )
        boundary = (await client.get(f"/api/sessions/{boundary_id}/share")).json()
        assert boundary["published"] is True
        assert boundary["title"] == "早期标题"
        assert boundary["description"] == "边界描述"
        assert boundary["image_url"] == (f"{ORIGIN}/p/{boundary_id}/share-card.png")
        assert boundary["favicon_url"] == (f"{ORIGIN}/p/{boundary_id}/favicon.svg")


@pytest.mark.anyio
async def test_share_works_after_final_delete_returns_404(
    isolated_data_dir: Path,
) -> None:
    """Final DELETE removes the row, so GET /share returns 404 session_not_found."""
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client, title="Delete Me")
        await _set_session_fields(
            app,
            session_id,
            status=SessionStatus.DELETE_READY,
            set_published=True,
            published_url=None,
            set_published_at=True,
            published_at=None,
        )
        deleted = await client.delete(f"/api/sessions/{session_id}")
        assert deleted.status_code == 204
        missing = await client.get(f"/api/sessions/{session_id}/share")
        assert missing.status_code == 404
        assert missing.json() == SESSION_NOT_FOUND
        assert missing.headers["cache-control"] == "no-store"
