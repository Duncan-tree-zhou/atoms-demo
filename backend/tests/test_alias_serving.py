"""Custom published-site alias mapping and deletion lifecycle tests."""

import stat
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from pytest import MonkeyPatch
from sqlalchemy import func, select

from atoms_backend.db.models.session_model import (
    SessionRouteName,
    SessionUsage,
)
from atoms_backend.services import deletion as deletion_module
from atoms_backend.services import deletion_storage
from atoms_backend.services.published_aliases import (
    PublishedAliasConflictError,
    sync_alias_mappings,
)
from atoms_backend.settings import settings
from tests.feature_helpers import feature_client, poll_until_async

CONFLICT_ENVELOPE = {
    "error": {
        "code": "route_name_conflict",
        "message": "Route name is already in use.",
    },
}


def _static_get(root: Path, url_path: str) -> tuple[int, bytes | None]:  # noqa: PLR0911
    """Resolve a /p/* URL through the published static mapping like Caddy.

    Plain static files only: no listing/SPA fallback, rejects encoded or dot
    path tricks, and follows symlinks only while staying inside the root.
    """
    if not url_path.startswith("/p/"):
        return 404, None
    rest = url_path[len("/p/") :]
    if "\\" in rest or "%" in rest or "\x00" in rest:
        return 404, None
    trailing_slash = rest.endswith("/")
    raw_segments = rest[:-1].split("/") if trailing_slash else rest.split("/")
    if not raw_segments or any(segment in {"", ".", ".."} for segment in raw_segments):
        return 404, None
    segments = [*raw_segments, "index.html"] if trailing_slash else raw_segments
    candidate = root.joinpath(*segments)
    try:
        resolved_root = root.resolve(strict=True)
        resolved = candidate.resolve(strict=True)
    except (FileNotFoundError, OSError):
        return 404, None
    if resolved != resolved_root and resolved_root not in resolved.parents:
        return 404, None
    if resolved.is_dir():
        if trailing_slash:
            return 404, None
        return 308, None
    if not resolved.is_file():
        return 404, None
    return 200, resolved.read_bytes()


async def _publish_wait(
    client: AsyncClient,
    session_id: str,
    *,
    expected: str = "idle",
) -> dict[str, Any]:
    response = await client.post(f"/api/sessions/{session_id}/publish")
    assert response.status_code == 202

    async def _ready() -> Any:
        gotten = await client.get(f"/api/sessions/{session_id}")
        if gotten.status_code != 200:
            return None
        payload = gotten.json()
        return payload if payload["status"] == expected else None

    await poll_until_async(_ready)
    return (await client.get(f"/api/sessions/{session_id}")).json()


async def _create_session(client: AsyncClient, title: str = "site") -> str:
    response = await client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201
    return str(response.json()["id"])


async def _set_config(
    client: AsyncClient,
    session_id: str,
    names: list[str],
) -> Any:
    return await client.put(
        f"/api/sessions/{session_id}/config",
        json={"route_names": names},
    )


async def _delete_until(
    client: AsyncClient,
    session_id: str,
    expected: str,
) -> dict[str, Any]:
    response = await client.post(f"/api/sessions/{session_id}/delete")
    assert response.status_code == 202

    async def _ready() -> Any:
        gotten = await client.get(f"/api/sessions/{session_id}")
        if gotten.status_code != 200:
            return None
        payload = gotten.json()
        return payload if payload["status"] == expected else None

    await poll_until_async(_ready)
    return (await client.get(f"/api/sessions/{session_id}")).json()


async def _usage_entry(client: AsyncClient, session_id: str) -> dict[str, Any]:
    response = await client.get("/api/usage/sessions")
    assert response.status_code == 200
    return next(
        item for item in response.json()["sessions"] if item["session_id"] == session_id
    )


async def _insert_usage(
    app: Any,
    session_id: str,
    *,
    input_tokens: int = 10,
    output_tokens: int = 4,
) -> None:
    async with app.state.db_session_factory() as db:
        db.add(
            SessionUsage(
                session_id=uuid.UUID(session_id),
                provider="deepseek",
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_input_tokens=2,
                request_count=1,
                last_used_at=datetime(2026, 12, 20, 8, 0, tzinfo=UTC),
            ),
        )
        await db.commit()


@pytest.mark.anyio
async def test_aliases_serve_snapshot_only_after_publish_and_sync_config(
    isolated_data_dir: Path,
) -> None:
    """Aliases 404 before publish; add/remove syncs mappings after publish."""
    settings.public_origin = "https://atoms.treezh.com"
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client)
        root = isolated_data_dir / "published"
        config = await _set_config(client, session_id, ["My-Shop"])
        assert config.status_code == 200
        assert not root.exists() or not (root / "my-shop").exists()
        assert _static_get(root, "/p/my-shop/") == (404, None)

        first = await _publish_wait(client, session_id)
        assert first["status"] == "idle"
        snapshot = root / session_id
        index_bytes = (snapshot / "index.html").read_bytes()
        asset_bytes = (snapshot / "assets" / "app.js").read_bytes()
        link = root / "my-shop"
        assert link.is_symlink()
        assert link.readlink().as_posix() == session_id
        assert not stat.S_ISLNK((root / session_id).lstat().st_mode)
        assert _static_get(root, "/p/my-shop/") == (200, index_bytes)
        assert _static_get(
            root,
            "/p/my-shop/assets/app.js",
        ) == (200, asset_bytes)
        assert _static_get(root, "/p/my-shop") == (308, None)
        assert _static_get(root, "/p/my-shop/assets/") == (404, None)
        assert _static_get(root, "/p/my-shop/missing.js") == (404, None)
        assert _static_get(root, f"/p/{session_id}/") == (200, index_bytes)
        assert index_bytes.count(b'name="atoms-session-id"') == 1
        assert session_id.encode() in index_bytes

        # Replace the single alias after publish: it resolves immediately.
        added = await _set_config(client, session_id, ["new-alias"])
        assert added.status_code == 200
        assert (root / "new-alias").is_symlink()
        assert not (root / "my-shop").exists()
        assert _static_get(root, "/p/new-alias/") == (200, index_bytes)
        assert _static_get(root, "/p/my-shop/") == (404, None)

        # More than 1 name is rejected atomically; the current alias stays.
        rejected = await _set_config(
            client,
            session_id,
            ["new-alias", "landing"],
        )
        assert rejected.status_code == 400
        assert rejected.json()["error"]["code"] == "invalid_request"
        assert (root / "new-alias").is_symlink()
        assert _static_get(root, "/p/new-alias/") == (200, index_bytes)
        assert not (root / "landing").exists()
        assert _static_get(root, "/p/landing/") == (404, None)

        # Removing the alias keeps the default route working.
        cleared = await _set_config(client, session_id, [])
        assert cleared.status_code == 200
        for alias in ("my-shop", "new-alias"):
            assert not (root / alias).exists()
            assert _static_get(root, f"/p/{alias}/") == (404, None)
        assert _static_get(root, f"/p/{session_id}/") == (200, index_bytes)


@pytest.mark.anyio
async def test_alias_special_names_and_cross_session_isolation(
    isolated_data_dir: Path,
) -> None:
    """Hyphen/digit/long aliases work and never expose another session."""
    async with feature_client() as (_app, client, _publish):
        session_a = await _create_session(client, "A")
        session_b = await _create_session(client, "B")
        long_name = "a" + "b" * 62 + "9"
        names = ["a", "9", "a--b", long_name]
        assert (await _set_config(client, session_a, ["a"])).status_code == 200
        assert (await _set_config(client, session_b, ["other-site"])).status_code == 200
        await _publish_wait(client, session_a)
        await _publish_wait(client, session_b)
        root = isolated_data_dir / "published"
        for alias in names:
            configured = await _set_config(client, session_a, [alias])
            assert configured.status_code == 200
            assert configured.json()["route_names"] == [alias]
            assert _static_get(root, f"/p/{alias}/")[0] == 200
        # Reset to alias "a" for the traversal checks below.
        assert (await _set_config(client, session_a, ["a"])).status_code == 200
        html_a = (root / session_a / "index.html").read_bytes()
        html_b = (root / session_b / "index.html").read_bytes()
        assert html_a != html_b
        assert _static_get(root, "/p/other-site/") == (200, html_b)
        assert _static_get(root, f"/p/{session_b}/") == (200, html_b)

        # Traversal/encoded/dot tricks never escape or cross sessions.
        bad_paths = [
            "/p/../etc/passwd",
            "/p/%2e%2e/etc/passwd",
            f"/p/{session_a}/../{session_b}/index.html",
            f"/p/a/../{session_b}/index.html",
            f"/p/%2e%2e/{session_b}/",
            "/p/a/%2e%2e/other-site/index.html",
            "/p/a//../other-site/index.html",
            "/p/a/./index.html",
            "/p/a\\..\\other-site\\index.html",
            "/p/a/assets/%2e%2e/index.html",
            "/p/a/index.html%00.txt",
        ]
        for path in bad_paths:
            status, content = _static_get(root, path)
            assert status == 404
            assert content is None

        # Config rejects traversal/encoded/special names and preserves alias "a".
        for invalid in ("../x", "%2e%2e", "a/b", "a.b", "a_b", "ä", "a b"):
            response = await _set_config(client, session_a, [invalid])
            assert response.status_code == 400
            assert (await client.get(f"/api/sessions/{session_a}/config")).json()[
                "route_names"
            ] == ["a"]


@pytest.mark.anyio
async def test_alias_mapping_protects_real_dirs_unsafe_symlinks_and_cleans_stale(  # noqa: PLR0915
    isolated_data_dir: Path,
    tmp_path: Path,
) -> None:
    """Alias sync refuses collisions and only touches safe stale mappings."""
    async with feature_client() as (_app, client, _publish):
        session_a = await _create_session(client, "A")
        session_b = await _create_session(client, "B")
        await _publish_wait(client, session_a)
        await _publish_wait(client, session_b)
        root = isolated_data_dir / "published"
        html_a = (root / session_a / "index.html").read_bytes()
        html_b = (root / session_b / "index.html").read_bytes()

        # Real existing directory is never overwritten.
        occupied = root / "occupied"
        occupied.mkdir()
        occupied.chmod(0o755)
        (occupied / "index.html").write_text("real dir", encoding="utf-8")
        conflict_dir = await _set_config(client, session_a, ["occupied"])
        assert conflict_dir.status_code == 409
        assert conflict_dir.json() == CONFLICT_ENVELOPE
        assert (occupied / "index.html").read_text(encoding="utf-8") == "real dir"
        assert (await client.get(f"/api/sessions/{session_a}/config")).json()[
            "route_names"
        ] == []

        # Unsafe symlink is not overwritten/followed.
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("secret", encoding="utf-8")
        evil = root / "evil"
        evil.symlink_to(outside, target_is_directory=True)
        conflict_link = await _set_config(client, session_a, ["evil"])
        assert conflict_link.status_code == 409
        assert conflict_link.json() == CONFLICT_ENVELOPE
        assert evil.is_symlink()
        assert evil.readlink() == outside
        assert (outside / "secret.txt").read_text(encoding="utf-8") == "secret"

        # Stale mapping pointing at this session but not configured is removed.
        stale_own = root / "stale-old"
        stale_own.symlink_to(session_a, target_is_directory=True)
        cleaned = await _set_config(client, session_a, ["my-shop"])
        assert cleaned.status_code == 200
        assert not stale_own.exists()
        assert (root / "my-shop").is_symlink()
        assert _static_get(root, "/p/my-shop/") == (200, html_a)

        # Stale mapping pointing at another session is replaced when claimed
        # by this session's DB config (DB global uniqueness is authoritative).
        stale_other = root / "taken-old"
        stale_other.symlink_to(session_b, target_is_directory=True)
        claimed = await _set_config(client, session_a, ["taken-old"])
        assert claimed.status_code == 200
        assert stale_other.readlink().as_posix() == session_a
        assert not (root / "my-shop").exists()
        assert _static_get(root, "/p/taken-old/") == (200, html_a)
        assert _static_get(root, f"/p/{session_b}/") == (200, html_b)

        # UUID-shaped snapshot/name symlinks are never touched by alias sync.
        planted_uuid = str(uuid.uuid4())
        uuid_link = root / planted_uuid
        uuid_link.symlink_to(session_a, target_is_directory=True)
        assert (await _set_config(client, session_a, [])).status_code == 200
        assert uuid_link.is_symlink()
        assert uuid_link.readlink().as_posix() == session_a
        assert (root / session_a).is_dir()
        assert (root / session_b).is_dir()

        # Direct mapping sync rolls back partial changes on conflict.
        blocker = root / "zzz-block"
        blocker.mkdir()
        (blocker / "index.html").write_text("x", encoding="utf-8")
        with pytest.raises(PublishedAliasConflictError):
            sync_alias_mappings(
                root,
                session_a,
                ["created-before-block", "zzz-block"],
            )
        assert not (root / "created-before-block").exists()
        assert blocker.is_dir()
        uuid_link.unlink()


@pytest.mark.anyio
async def test_staged_and_final_delete_alias_usage_and_config_lifecycle(  # noqa: PLR0915
    isolated_data_dir: Path,
) -> None:
    """Staged cleanup takes aliases offline; final DELETE frees rows/names."""
    async with feature_client(as_admin=True) as (app, client, _publish):
        session_a = await _create_session(client, "A")
        session_b = await _create_session(client, "B")
        assert (await _set_config(client, session_a, ["shop-a"])).status_code == 200
        await _publish_wait(client, session_a)
        await _insert_usage(app, session_a, input_tokens=21, output_tokens=7)
        root = isolated_data_dir / "published"
        assert (root / "shop-a").is_symlink()
        assert _static_get(root, "/p/shop-a/")[0] == 200

        # Plant a stale alias-like symlink pointing to A; take_site_offline
        # must remove it even though it is not in A's configured list.
        ghost = root / "ghost-old"
        ghost.symlink_to(session_a, target_is_directory=True)

        # Plant a final-delete residual mapping after cleanup completes.
        await _delete_until(client, session_a, "delete_ready")
        assert not (root / session_a).exists()
        for alias in ("shop-a", "ghost-old"):
            assert not (root / alias).exists()
            assert _static_get(root, f"/p/{alias}/") == (404, None)
        assert _static_get(root, f"/p/{session_a}/") == (404, None)

        # Config reads + usage reads still work in delete_ready; writes reject.
        config_read = await client.get(f"/api/sessions/{session_a}/config")
        assert config_read.status_code == 200
        assert config_read.json()["route_names"] == ["shop-a"]
        assert config_read.headers["cache-control"] == "no-store"
        rejected_put = await _set_config(client, session_a, ["renamed"])
        assert rejected_put.status_code == 409
        assert rejected_put.json()["error"]["code"] == "session_deleting"
        usage = await _usage_entry(client, session_a)
        assert usage["input_tokens"] == 21
        assert usage["output_tokens"] == 7
        assert usage["request_count"] == 1
        again = await client.post(f"/api/sessions/{session_a}/delete")
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "cleanup_already_complete"

        # Names stay globally reserved across deletion statuses until DELETE.
        conflict = await _set_config(client, session_b, ["shop-a"])
        assert conflict.status_code == 409
        assert conflict.json() == CONFLICT_ENVELOPE

        residual = root / "shop-a"
        residual.symlink_to(session_a, target_is_directory=True)
        final = await client.delete(f"/api/sessions/{session_a}")
        assert final.status_code == 204
        assert not residual.exists()
        assert (await client.get(f"/api/sessions/{session_a}")).status_code == 404
        assert (
            await client.get(f"/api/sessions/{session_a}/config")
        ).status_code == 404
        usage_after = (await client.get("/api/usage/sessions")).json()
        assert all(item["session_id"] != session_a for item in usage_after["sessions"])
        async with app.state.db_session_factory() as db:
            route_count = await db.scalar(
                select(func.count())
                .select_from(SessionRouteName)
                .where(SessionRouteName.session_id == uuid.UUID(session_a)),
            )
            usage_count = await db.scalar(
                select(func.count())
                .select_from(SessionUsage)
                .where(SessionUsage.session_id == uuid.UUID(session_a)),
            )
            assert route_count == 0
            assert usage_count == 0
        freed = await _set_config(client, session_b, ["shop-a"])
        assert freed.status_code == 200
        assert freed.json()["route_names"] == ["shop-a"]


@pytest.mark.anyio
async def test_delete_failed_keeps_config_usage_reads_and_clean_files_leftovers(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """delete_failed still serves config/usage reads; retry completes cleanup."""
    async with feature_client(as_admin=True) as (app, client, _publish):
        session_id = await _create_session(client, "A")
        assert (await _set_config(client, session_id, ["my-alias"])).status_code == 200
        await _publish_wait(client, session_id)
        await _insert_usage(app, session_id)
        root = isolated_data_dir / "published"
        assert (root / "my-alias").is_symlink()

        original_remove_files = deletion_module.deletion_storage.remove_session_files
        failures = {"count": 0}

        def _fail_once(*args: Any, **kwargs: Any) -> None:
            failures["count"] += 1
            if failures["count"] == 1:
                raise deletion_module.deletion_storage.DeletionStorageError(
                    "simulated clean failure",
                )
            original_remove_files(*args, **kwargs)

        monkeypatch.setattr(
            deletion_module.deletion_storage,
            "remove_session_files",
            _fail_once,
        )
        failed = await _delete_until(client, session_id, "delete_failed")
        assert failed["status"] == "delete_failed"
        assert not (root / session_id).exists()
        assert not (root / "my-alias").exists()
        assert _static_get(root, "/p/my-alias/") == (404, None)
        config = await client.get(f"/api/sessions/{session_id}/config")
        assert config.status_code == 200
        assert config.json()["route_names"] == ["my-alias"]
        usage = await _usage_entry(client, session_id)
        assert usage["request_count"] == 1

        # clean_files leftovers: stale alias symlinks removed, real dirs kept.
        other_id = str(uuid.uuid4())
        other_dir = root / other_id
        other_dir.mkdir()
        other_dir.chmod(0o755)
        stale = root / "leftover"
        stale.symlink_to(session_id, target_is_directory=True)
        completed = await _delete_until(client, session_id, "delete_ready")
        assert completed["status"] == "delete_ready"
        assert not stale.exists()
        assert other_dir.is_dir()
        assert (await client.delete(f"/api/sessions/{session_id}")).status_code == 204
        assert not stale.exists()
        assert other_dir.is_dir()

        # Direct clean_files helper also removes alias leftovers idempotently.
        leftover = root / "direct-leftover"
        leftover.symlink_to(other_id, target_is_directory=True)
        workspace_service = app.state.workspace_service
        deletion_storage.remove_session_files(
            workspace_service,
            uuid.UUID(other_id),
            route_names=["direct-leftover"],
        )
        assert not leftover.exists()
        assert other_dir.is_dir()
        deletion_storage.remove_session_files(
            workspace_service,
            uuid.UUID(other_id),
            route_names=["direct-leftover"],
        )
