"""Publish session-id meta injection tests (unit and pipeline)."""

import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from atoms_backend.services import publish as publish_module
from atoms_backend.services.publish import PublishBuildOutcome
from atoms_backend.services.publish_meta import (
    PublishMetaError,
    inject_session_meta_file,
    inject_session_meta_html,
    session_meta_tag,
)
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import authenticated_async_client
from tests.feature_helpers import make_feature_app, poll_until_async
from tests.test_publish import FakePublishClient

META_RE = re.compile(
    r'<meta\s+name="atoms-session-id"\s+content="([^"]*)"\s*/?>',
    re.IGNORECASE,
)


class _HeadPublishClient(FakePublishClient):
    """Fake publish client writing an index.html with head/relative assets."""

    def __init__(
        self,
        workspace_service: Any,
        *,
        preexisting_meta: str | None = None,
    ) -> None:
        super().__init__(workspace_service)
        self._preexisting_meta = preexisting_meta

    def _write_staging(self, metadata: Any, *, include_index: bool) -> None:
        super()._write_staging(metadata, include_index=include_index)
        if not include_index:
            return
        staging_path = self._workspace.staging_path(uuid.UUID(metadata.session_id))
        meta = self._preexisting_meta or ""
        (staging_path / "index.html").write_text(
            '<!doctype html>\n<html lang="en">\n<head>\n'
            '<meta charset="utf-8">\n'
            f"{meta}\n"
            "<title>Atoms Site</title>\n"
            '<script type="module" src="./assets/app.js"></script>\n'
            "</head>\n"
            f'<body><div id="root">{metadata.version}</div></body>\n'
            "</html>\n",
            encoding="utf-8",
        )
        (staging_path / "assets" / "style.css").write_text(
            "body{color:black}\n",
            encoding="utf-8",
        )


async def _make_app_with_head_publish(
    *,
    preexisting_meta: str | None = None,
) -> tuple[Any, Any, Any]:
    """Build a feature app replacing the publish client class instance."""
    app, _old_publish = await make_feature_app()
    app.state.publish_client = _HeadPublishClient(
        app.state.workspace_service,
        preexisting_meta=preexisting_meta,
    )
    return app, app.state.publish_client, lifespan_setup


async def _publish_and_wait(
    client: AsyncClient,
    session_id: str,
    *,
    expected: str = "idle",
) -> dict[str, Any]:
    response = await client.post(f"/api/sessions/{session_id}/publish")
    assert response.status_code == 202
    await poll_until_async(
        _session_status_predicate(client, session_id, expected),
    )
    session = await client.get(f"/api/sessions/{session_id}")
    assert session.status_code == 200
    return session.json()


def _session_status_predicate(
    client: AsyncClient,
    session_id: str,
    expected: str,
) -> Any:
    async def _check() -> Any:
        response = await client.get(f"/api/sessions/{session_id}")
        if response.status_code != 200:
            return None
        payload = response.json()
        return payload if payload["status"] == expected else None

    return _check


def _seed_manual_published_snapshot(
    data_dir: Path,
    session_id: str,
    html: str,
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
    return snapshot


def test_inject_session_meta_html_basic_insertion_and_preservation() -> None:
    """Meta is inserted into head and all other bytes/content are preserved."""
    session_id = "11111111-1111-4111-8111-111111111111"
    html = (
        "<!doctype html><html><head><title>T &amp; T</title>"
        '<link rel="stylesheet" href="./assets/app.css"></head>'
        '<body><div id="root"></div>'
        '<script src="./assets/app.js"></script></body></html>'
    )
    rendered = inject_session_meta_html(html, session_id)
    tag = session_meta_tag(session_id)
    assert tag == f'<meta name="atoms-session-id" content="{session_id}">'
    head_end = html.index("<head>") + len("<head>")
    assert rendered.index(tag) == head_end
    assert rendered.replace(tag, "", 1) == html
    assert inject_session_meta_html(rendered, session_id) == rendered


@pytest.mark.parametrize(
    "existing",
    [
        '<meta name="atoms-session-id" content="old">',
        "<meta content='old' name='atoms-session-id' />",
        '<META NAME="ATOMS-SESSION-ID" CONTENT="old">',
        '<meta http-equiv="x" name=atoms-session-id content=old>',
        (
            '<meta name="atoms-session-id" content="old">'
            "<title>between</title>"
            '<meta name="atoms-session-id" content="duplicate">'
        ),
    ],
)
def test_inject_session_meta_html_updates_existing_never_duplicates(
    existing: str,
) -> None:
    """Existing matching tags are normalized to one canonical tag."""
    session_id = "22222222-2222-4222-8222-222222222222"
    html = f"<html><head><title>Keep</title>{existing}</head><body>Body</body></html>"
    rendered = inject_session_meta_html(html, session_id)
    matches = META_RE.findall(rendered)
    assert matches == [session_id]
    assert 'content="old"' not in rendered
    assert "content='old'" not in rendered
    assert "<title>Keep</title>" in rendered
    if "between" in existing:
        assert "<title>between</title>" in rendered
    assert "<body>Body</body>" in rendered
    assert inject_session_meta_html(rendered, session_id) == rendered


def test_inject_session_meta_html_without_head_and_ignores_comments_scripts() -> None:
    """Missing head falls back safely; script/comment lookalikes are ignored."""
    session_id = "33333333-3333-4333-8333-333333333333"
    tag = session_meta_tag(session_id)
    html = "<html><body><p>hi</p></body></html>"
    rendered = inject_session_meta_html(html, session_id)
    assert rendered.index(tag) == html.index("<html>") + len("<html>")
    assert rendered.replace(tag, "", 1) == html

    fragment = "<div>frag</div>"
    assert inject_session_meta_html(fragment, session_id) == tag + fragment

    lookalikes = (
        '<!-- <meta name="atoms-session-id" content="comment"> -->'
        '<script>const fake = \'<meta name="atoms-session-id" content="js">\';</script>'
    )
    tricky = f"<html><head>{lookalikes}</head><body>x</body></html>"
    rendered_tricky = inject_session_meta_html(tricky, session_id)
    assert rendered_tricky.count(tag) == 1
    assert lookalikes in rendered_tricky
    assert rendered_tricky.index(tag) == tricky.index("<head>") + len("<head>")


def test_session_meta_tag_escapes_html_attributes() -> None:
    """Arbitrary session ids are HTML-attribute escaped in the meta tag."""
    hostile = 'id" onclick="x&<>'
    tag = session_meta_tag(hostile)
    assert tag == (
        '<meta name="atoms-session-id" content="id&quot; onclick=&quot;x&amp;&lt;&gt;">'
    )
    rendered = inject_session_meta_html("<head></head>", hostile)
    assert tag in rendered
    assert 'onclick="x' not in rendered


def test_inject_session_meta_file_atomic_idempotent_and_failure_safe(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """File rewrite is atomic, idempotent, and leaves originals on failure."""
    session_id = "44444444-4444-4444-8444-444444444444"
    index = tmp_path / "index.html"
    original = "<html><head><title>X</title></head><body>body</body></html>"
    index.write_text(original, encoding="utf-8")
    index.chmod(0o600)
    inject_session_meta_file(index, session_id)
    first = index.read_bytes()
    assert b"atoms-session-id" in first
    assert index.stat().st_mode & 0o777 == 0o644
    assert list(tmp_path.iterdir()) == [index]
    inject_session_meta_file(index, session_id)
    assert index.read_bytes() == first
    assert list(tmp_path.iterdir()) == [index]

    bad = tmp_path / "bad.html"
    bad.write_bytes(b"\xff\xfe<html>")
    before_bad = bad.read_bytes()
    with pytest.raises(PublishMetaError):
        inject_session_meta_file(bad, session_id)
    assert bad.read_bytes() == before_bad

    link = tmp_path / "link.html"
    link.symlink_to(index)
    with pytest.raises(PublishMetaError):
        inject_session_meta_file(link, session_id)
    with pytest.raises(PublishMetaError):
        inject_session_meta_file(tmp_path / "missing.html", session_id)

    replace_path = Path.replace

    def _fail_replace(self: Path, target: Path) -> Path:
        if self.name.startswith(".index.html.tmp-"):
            raise OSError("disk full simulate")
        return replace_path(self, target)

    monkeypatch.setattr(Path, "replace", _fail_replace)
    with pytest.raises(PublishMetaError):
        inject_session_meta_file(index, "55555555-5555-4555-8555-555555555555")
    assert index.read_bytes() == first
    assert list(tmp_path.glob(".index.html.tmp-*")) == []


@pytest.mark.anyio
async def test_publish_pipeline_injects_meta_once_and_preserves_assets(
    isolated_data_dir: Path,
) -> None:
    """Successful publish injects one escaped meta tag with relative assets."""
    app, _publish_client, lifespan_factory = await _make_app_with_head_publish()
    async with (
        lifespan_factory(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = (await client.post("/api/sessions", json={})).json()["id"]
        config = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["my-shop"]},
        )
        assert config.status_code == 200
        assert not (isolated_data_dir / "published" / "my-shop").exists()

        first = await _publish_and_wait(client, session_id)
        assert first["status"] == "idle"
        published = isolated_data_dir / "published" / session_id
        index = published / "index.html"
        html = index.read_text(encoding="utf-8")
        tag = session_meta_tag(session_id)
        assert html.count(tag) == 1
        assert META_RE.findall(html) == [session_id]
        assert "<title>Atoms Site</title>" in html
        assert 'src="./assets/app.js"' in html
        assert (published / "assets" / "app.js").is_file()
        assert (published / "assets" / "style.css").is_file()
        alias = isolated_data_dir / "published" / "my-shop"
        assert alias.is_symlink()
        assert alias.readlink().as_posix() == session_id
        assert (alias / "index.html").read_text(encoding="utf-8") == html

        second = await _publish_and_wait(client, session_id)
        assert second["status"] == "idle"
        html_second = index.read_text(encoding="utf-8")
        assert html_second.count(tag) == 1
        assert META_RE.findall(html_second) == [session_id]


@pytest.mark.anyio
async def test_publish_updates_existing_meta_tag_and_keeps_relative_assets(
    isolated_data_dir: Path,
) -> None:
    """An existing meta tag in a built index is updated, never duplicated."""
    preexisting = '<meta name="atoms-session-id" content="old-id">'
    app, _publish_client, lifespan_factory = await _make_app_with_head_publish(
        preexisting_meta=preexisting,
    )
    async with (
        lifespan_factory(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = (await client.post("/api/sessions", json={})).json()["id"]
        await _publish_and_wait(client, session_id)
        html = (isolated_data_dir / "published" / session_id / "index.html").read_text(
            encoding="utf-8"
        )
        assert META_RE.findall(html) == [session_id]
        assert "old-id" not in html
        assert 'src="./assets/app.js"' in html


@pytest.mark.anyio
async def test_failed_publish_leaves_existing_site_unchanged_until_republish(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Legacy/manual published sites stay unchanged until a successful publish."""
    app, publish_client, lifespan_factory = await _make_app_with_head_publish()
    session_id = "66666666-6666-4666-8666-666666666666"
    async with (
        lifespan_factory(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        created = await client.post("/api/sessions", json={})
        assert created.status_code == 201
        session_id = created.json()["id"]
        manual_html = (
            "<html><head><title>Legacy Site</title></head><body>old</body></html>"
        )
        published = _seed_manual_published_snapshot(
            isolated_data_dir,
            session_id,
            manual_html,
        )
        index = published / "index.html"
        assert "atoms-session-id" not in index.read_text(encoding="utf-8")

        publish_client.set_build_outcome(
            session_id,
            PublishBuildOutcome(
                succeeded=False,
                code="build_error",
                message="Publish failed: simulated build failure.",
            ),
        )
        failed = await _publish_and_wait(client, session_id, expected="failed")
        assert failed["status"] == "failed"
        assert index.read_text(encoding="utf-8") == manual_html
        assert not (isolated_data_dir / "staging" / session_id).exists()

        # Meta injection failure rolls back without touching the live snapshot.
        publish_client.set_build_outcome(
            session_id,
            PublishBuildOutcome(succeeded=True),
        )

        def _boom(*_args: object, **_kwargs: object) -> None:
            raise PublishMetaError("injection failed")

        monkeypatch.setattr(
            publish_module,
            "inject_session_meta_file",
            _boom,
        )
        failed_inject = await _publish_and_wait(
            client,
            session_id,
            expected="failed",
        )
        assert failed_inject["status"] == "failed"
        assert index.read_text(encoding="utf-8") == manual_html
        assert not (isolated_data_dir / "staging" / session_id).exists()

        # A later successful publish injects the meta tag.
        monkeypatch.setattr(
            publish_module,
            "inject_session_meta_file",
            inject_session_meta_file,
        )
        success = await _publish_and_wait(client, session_id)
        assert success["status"] == "idle"
        html = index.read_text(encoding="utf-8")
        assert META_RE.findall(html) == [session_id]
        assert "<title>Atoms Site</title>" in html


@pytest.mark.anyio
async def test_publish_finalize_failure_rolls_back_meta_and_alias_mappings(
    isolated_data_dir: Path,
) -> None:
    """Finalize failure restores old snapshot/meta and removes new alias links."""
    app, publish_client, lifespan_factory = await _make_app_with_head_publish()
    async with (
        lifespan_factory(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = (await client.post("/api/sessions", json={})).json()["id"]
        config = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["only-alias"]},
        )
        assert config.status_code == 200
        publish_client.set_finalize_outcome(
            session_id,
            PublishBuildOutcome(
                succeeded=False,
                code="metadata_error",
                message="Publish failed: publish.json could not be saved.",
            ),
        )
        failed = await _publish_and_wait(client, session_id, expected="failed")
        assert failed["status"] == "failed"
        published_root = isolated_data_dir / "published"
        assert not (published_root / session_id).exists()
        assert not (published_root / "only-alias").exists()
        assert not (isolated_data_dir / "staging" / session_id).exists()

        publish_client.set_finalize_outcome(
            session_id,
            PublishBuildOutcome(succeeded=True),
        )
        success = await _publish_and_wait(client, session_id)
        assert success["status"] == "idle"
        first_html = (published_root / session_id / "index.html").read_text(
            encoding="utf-8"
        )
        tag = session_meta_tag(session_id)
        assert first_html.count(tag) == 1
        alias = published_root / "only-alias"
        assert alias.is_symlink()
        assert alias.readlink().as_posix() == session_id

        # A second failed publish leaves the previous meta/snapshot untouched.
        publish_client.set_finalize_outcome(
            session_id,
            PublishBuildOutcome(
                succeeded=False,
                code="metadata_error",
                message="Publish failed: publish.json could not be saved.",
            ),
        )
        failed_again = await _publish_and_wait(
            client,
            session_id,
            expected="failed",
        )
        assert failed_again["status"] == "failed"
        assert (published_root / session_id / "index.html").read_text(
            encoding="utf-8"
        ) == first_html
        assert alias.is_symlink()
        assert alias.readlink().as_posix() == session_id
        assert not (isolated_data_dir / "staging" / session_id).exists()


@pytest.mark.anyio
async def test_publish_alias_mapping_failure_rolls_back_swap(
    isolated_data_dir: Path,
) -> None:
    """A colliding real directory at an alias path fails publish safely."""
    app, _publish_client, lifespan_factory = await _make_app_with_publish()
    async with (
        lifespan_factory(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_id = (await client.post("/api/sessions", json={})).json()["id"]
        config = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["occupied"]},
        )
        assert config.status_code == 200
        occupied = isolated_data_dir / "published" / "occupied"
        occupied.mkdir(parents=True)
        occupied.chmod(0o755)
        (occupied / "index.html").write_text("do not overwrite", encoding="utf-8")

        failed = await _publish_and_wait(client, session_id, expected="failed")
        assert failed["status"] == "failed"
        assert (occupied / "index.html").read_text(encoding="utf-8") == (
            "do not overwrite"
        )
        assert not (isolated_data_dir / "published" / session_id).exists()
        assert not (isolated_data_dir / "staging" / session_id).exists()


async def _make_app_with_publish() -> tuple[Any, Any, Any]:
    """Build a feature app with the default fake publish client."""
    app, publish_client = await make_feature_app()
    return app, publish_client, lifespan_setup


def test_inject_session_meta_html_raw_text_and_doctype_fallbacks() -> None:
    """Fallbacks never inject into comments/raw text or before a doctype."""
    session_id = "77777777-7777-4777-8777-777777777777"
    tag = session_meta_tag(session_id)

    comment_html = "<!-- </head> --><html><body>x</body></html>"
    rendered_comment = inject_session_meta_html(comment_html, session_id)
    assert rendered_comment == (f"<!-- </head> --><html>{tag}<body>x</body></html>")
    assert rendered_comment.index(tag) > rendered_comment.index("-->")
    assert inject_session_meta_html(rendered_comment, session_id) == (rendered_comment)

    script_html = '<html><body><script>var x="</head>";</script></body></html>'
    rendered_script = inject_session_meta_html(script_html, session_id)
    assert rendered_script == (
        f'<html>{tag}<body><script>var x="</head>";</script></body></html>'
    )
    assert rendered_script.index(tag) < rendered_script.index("<script>")

    textarea_html = (
        "<html><head></head><body><textarea>"
        '<meta name="atoms-session-id" content="old">'
        "</textarea></body></html>"
    )
    rendered_textarea = inject_session_meta_html(textarea_html, session_id)
    assert rendered_textarea == (
        f"<html><head>{tag}</head><body><textarea>"
        '<meta name="atoms-session-id" content="old">'
        "</textarea></body></html>"
    )
    assert rendered_textarea.index(tag) < rendered_textarea.index("<textarea>")

    title_template_html = (
        '<html><body><title><meta name="atoms-session-id" content="old"></title>'
        '<template><meta name="atoms-session-id" content="old2"></template>'
        "<p>ok</p></body></html>"
    )
    rendered_title_template = inject_session_meta_html(
        title_template_html,
        session_id,
    )
    assert rendered_title_template == (
        f"<html>{tag}<body><title>"
        '<meta name="atoms-session-id" content="old"></title><template>'
        '<meta name="atoms-session-id" content="old2"></template>'
        "<p>ok</p></body></html>"
    )
    assert rendered_title_template.index(tag) < rendered_title_template.index(
        "<title>",
    )

    doctype_html = "<!doctype html><body>x</body>"
    rendered_doctype = inject_session_meta_html(doctype_html, session_id)
    assert rendered_doctype == f"<!doctype html>{tag}<body>x</body>"
    assert rendered_doctype.lower().startswith("<!doctype html>")
    assert inject_session_meta_html(rendered_doctype, session_id) == (rendered_doctype)

    uppercase_html = "<!DOCTYPE html><HTML><HEAD lang=en></HEAD><BODY>x</BODY></HTML>"
    rendered_upper = inject_session_meta_html(uppercase_html, session_id)
    assert rendered_upper == (
        f"<!DOCTYPE html><HTML><HEAD lang=en>{tag}</HEAD><BODY>x</BODY></HTML>"
    )
    assert rendered_upper.lower().startswith("<!doctype html>")

    closing_head_html = "<html><body>x</head></body></html>"
    rendered_closing = inject_session_meta_html(closing_head_html, session_id)
    assert rendered_closing == f"<html><body>x{tag}</head></body></html>"
    assert rendered_closing.index(tag) < rendered_closing.index("</head>")


def test_inject_session_meta_html_leading_comments_before_doctype() -> None:
    """Leading comments/whitespace/BOM before a doctype never precede meta."""
    session_id = "88888888-8888-4888-8888-888888888888"
    tag = session_meta_tag(session_id)
    comment_doctype = "<!-- c --><!doctype html><body>x</body>"
    rendered = inject_session_meta_html(comment_doctype, session_id)
    assert rendered == f"<!-- c --><!doctype html>{tag}<body>x</body>"
    assert rendered.lower().index("<!doctype html>") < rendered.index(tag)
    assert inject_session_meta_html(rendered, session_id) == rendered

    multi_comment = "<!-- a --> \n <!-- b -->\n<!DOCTYPE html><body>x</body>"
    rendered_multi = inject_session_meta_html(multi_comment, session_id)
    assert rendered_multi == (
        f"<!-- a --> \n <!-- b -->\n<!DOCTYPE html>{tag}<body>x</body>"
    )
    assert rendered_multi.lower().index("<!doctype html>") < rendered_multi.index(tag)

    bom_comment = "\ufeff<!-- c -->\n<!doctype html><body>x</body>"
    rendered_bom = inject_session_meta_html(bom_comment, session_id)
    assert rendered_bom == (f"\ufeff<!-- c -->\n<!doctype html>{tag}<body>x</body>")
    assert rendered_bom.lower().index("<!doctype html>") < rendered_bom.index(tag)

    comment_html = "<!-- c --><!doctype html><html><body>x</body></html>"
    rendered_html = inject_session_meta_html(comment_html, session_id)
    assert rendered_html == (
        f"<!-- c --><!doctype html><html>{tag}<body>x</body></html>"
    )
    assert rendered_html.lower().index("<!doctype html>") < rendered_html.index(tag)

    fake_doctype_comment = "<!-- <!doctype html> --><body>x</body>"
    rendered_fake = inject_session_meta_html(fake_doctype_comment, session_id)
    assert rendered_fake == f"{tag}<!-- <!doctype html> --><body>x</body>"
    assert rendered_fake.index(tag) < rendered_fake.index("<!--")


def test_inject_session_meta_html_raw_text_elements_and_nested_templates() -> None:
    """All HTML raw-text elements and nested template contents stay untouched."""
    session_id = "99999999-9999-4999-8999-999999999999"
    tag = session_meta_tag(session_id)
    old_meta = '<meta name="atoms-session-id" content="old">'
    for element in (
        "script",
        "style",
        "textarea",
        "title",
        "xmp",
        "iframe",
        "noembed",
        "noframes",
        "noscript",
    ):
        html = f"<html><body><{element}>{old_meta}</{element}></body></html>"
        rendered = inject_session_meta_html(html, session_id)
        assert rendered == (
            f"<html>{tag}<body><{element}>{old_meta}</{element}></body></html>"
        ), element
        assert rendered.index(tag) < rendered.index(f"<{element}>")
        assert inject_session_meta_html(rendered, session_id) == rendered

    plaintext = f"<html><body><plaintext>{old_meta}"
    rendered_plaintext = inject_session_meta_html(plaintext, session_id)
    assert rendered_plaintext == f"<html>{tag}<body><plaintext>{old_meta}"
    assert inject_session_meta_html(rendered_plaintext, session_id) == (
        rendered_plaintext
    )

    for element in ("xmp", "iframe"):
        html = f"<html><body><{element}></head></{element}></body></html>"
        rendered = inject_session_meta_html(html, session_id)
        assert rendered == (
            f"<html>{tag}<body><{element}></head></{element}></body></html>"
        )
    rendered_plaintext_head = inject_session_meta_html(
        "<html><body><plaintext></head>",
        session_id,
    )
    assert rendered_plaintext_head == f"<html>{tag}<body><plaintext></head>"

    nested_template = (
        "<template><template>"
        '<meta name="atoms-session-id" content="inner">'
        "</template>"
        '<meta name="atoms-session-id" content="outer">'
        "</template><html><body>x</body></html>"
    )
    rendered_nested = inject_session_meta_html(nested_template, session_id)
    assert rendered_nested == (
        "<template><template>"
        '<meta name="atoms-session-id" content="inner">'
        "</template>"
        '<meta name="atoms-session-id" content="outer">'
        f"</template><html>{tag}<body>x</body></html>"
    )
    assert rendered_nested.index(tag) > rendered_nested.index("</template>")
    assert inject_session_meta_html(rendered_nested, session_id) == rendered_nested

    template_head = (
        f"<template>{old_meta}</template>"
        "<html><head><title>t</title></head><body>x</body></html>"
    )
    rendered_template_head = inject_session_meta_html(template_head, session_id)
    assert rendered_template_head == (
        f"<template>{old_meta}</template>"
        f"<html><head>{tag}<title>t</title></head><body>x</body></html>"
    )


_RAW_TEXT_ELEMENTS = (
    "script",
    "style",
    "textarea",
    "title",
    "xmp",
    "iframe",
    "noembed",
    "noframes",
    "noscript",
)
_MALFORMED_RAW_TEXT_END_SUFFIXES = (
    "\u00a0>",
    '\u00a0 data-x="1">',
    "\u2003>",
    "\u2028>",
    "\u000b>",
)
_VALID_ASCII_RAW_TEXT_END_SUFFIXES = (
    ">",
    " >",
    "\t>",
    "\n>",
    "\r>",
    "\f>",
    ' data-x="1">',
    "/>",
)


@pytest.mark.parametrize("element", _RAW_TEXT_ELEMENTS)
@pytest.mark.parametrize("suffix", _MALFORMED_RAW_TEXT_END_SUFFIXES)
def test_inject_session_meta_html_malformed_raw_text_end_tag_does_not_close(
    element: str,
    suffix: str,
) -> None:
    """Unicode whitespace/VT raw-text end tags do not close or expose markup."""
    session_id = "12121212-1212-4212-8212-121212121212"
    tag = session_meta_tag(session_id)
    old_meta = '<meta name="atoms-session-id" content="old">'
    fake_meta = '<meta name="atoms-session-id" content="fake">'
    raw_fragment = f"<{element}>RAW</{element}{suffix}{fake_meta}</{element}>"
    html = (
        "<!doctype html><!-- keep --><html><head>"
        f"{old_meta}<title>Real</title></head><body>"
        f"{raw_fragment}<p>after</p></body></html>"
    )
    rendered = inject_session_meta_html(html, session_id)
    assert rendered == (
        "<!doctype html><!-- keep --><html><head>"
        f"{tag}<title>Real</title></head><body>"
        f"{raw_fragment}<p>after</p></body></html>"
    )
    assert inject_session_meta_html(rendered, session_id) == rendered


@pytest.mark.parametrize("element", _RAW_TEXT_ELEMENTS)
@pytest.mark.parametrize("suffix", _VALID_ASCII_RAW_TEXT_END_SUFFIXES)
def test_inject_session_meta_html_valid_ascii_raw_text_end_tags_close(
    element: str,
    suffix: str,
) -> None:
    """ASCII whitespace, `/`, `>` and end-tag attributes still close raw text."""
    session_id = "13131313-1313-4313-8313-131313131313"
    tag = session_meta_tag(session_id)
    inner_meta = '<meta name="atoms-session-id" content="inner">'
    outer_meta = '<meta name="atoms-session-id" content="outer">'
    html = (
        "<!doctype html><html><head><title>Real</title></head><body>"
        f"<{element}>{inner_meta}</{element}{suffix}>{outer_meta}</body></html>"
    )
    rendered = inject_session_meta_html(html, session_id)
    assert rendered == (
        "<!doctype html><html><head><title>Real</title></head><body>"
        f"<{element}>{inner_meta}</{element}{suffix}>{tag}</body></html>"
    )


@pytest.mark.parametrize("element", _RAW_TEXT_ELEMENTS)
def test_inject_session_meta_html_raw_text_end_tag_name_is_ascii_case_insensitive(
    element: str,
) -> None:
    """Raw-text end tag names fold case using ASCII letters only."""
    session_id = "14141414-1414-4414-8414-141414141414"
    tag = session_meta_tag(session_id)
    outer_meta = '<meta name="atoms-session-id" content="outer">'
    html = (
        "<html><head><title>Real</title></head><body>"
        f"<{element}>RAW</{element.upper()}>{outer_meta}</body></html>"
    )
    rendered = inject_session_meta_html(html, session_id)
    assert rendered == (
        "<html><head><title>Real</title></head><body>"
        f"<{element}>RAW</{element.upper()}>{tag}</body></html>"
    )


def test_inject_session_meta_html_raw_text_end_tag_rejects_unicode_casefold() -> None:
    """Unicode case-fold lookalikes (long s) are not raw-text end tags."""
    session_id = "15151515-1515-4515-8515-151515151515"
    tag = session_meta_tag(session_id)
    outer_meta = '<meta name="atoms-session-id" content="outer">'
    html = (
        f"<html><head></head><body><script>RAW</\u017fcript>{outer_meta}</body></html>"
    )
    rendered = inject_session_meta_html(html, session_id)
    assert rendered == (
        f"<html><head>{tag}</head><body>"
        f"<script>RAW</\u017fcript>{outer_meta}</body></html>"
    )
    assert inject_session_meta_html(rendered, session_id) == rendered


def test_inject_session_meta_html_plaintext_end_tag_does_not_close() -> None:
    """`<plaintext>` still consumes everything to EOF, including `</plaintext>`."""
    session_id = "16161616-1616-4616-8616-161616161616"
    tag = session_meta_tag(session_id)
    old_meta = '<meta name="atoms-session-id" content="old">'
    html = f"<html><head></head><body><plaintext>{old_meta}</plaintext></body></html>"
    rendered = inject_session_meta_html(html, session_id)
    assert rendered == (
        f"<html><head>{tag}</head><body><plaintext>{old_meta}</plaintext></body></html>"
    )
    assert inject_session_meta_html(rendered, session_id) == rendered
