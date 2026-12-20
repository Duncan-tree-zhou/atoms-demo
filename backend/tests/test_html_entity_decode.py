"""Unit tests for safe one-pass HTML-entity decoding of model plain text (#72)."""

import json
from pathlib import Path

from atoms_backend.services.activity_sanitize import (
    TRUNCATION_MARKER,
    ActivitySanitizer,
    build_path_rules,
)
from atoms_backend.services.html_entities import decode_html_entities
from atoms_backend.services.plan import (
    PLAN_STEP_DETAIL_MAX_CHARS,
    PLAN_STEP_TITLE_MAX_CHARS,
    PLAN_SUMMARY_MAX_CHARS,
    PLAN_TITLE_MAX_CHARS,
    build_approval_message_content,
    sanitize_plan_payload,
)
from atoms_backend.services.progress import (
    MAX_PROGRESS_DETAIL_CHARS,
    MAX_PROGRESS_LABEL_CHARS,
    MAX_PROGRESS_TITLE_CHARS,
    finalize_model_plain_text,
    sanitize_progress_payload,
)
from atoms_backend.worker.isolation import build_harness_prompt

PLAIN_GUIDANCE = "Always write user-facing progress and plan text as plain characters"
_TEST_SECRET = "S3CR3T"  # noqa: S105


def _sanitizer(value: str = _TEST_SECRET) -> ActivitySanitizer:
    """Build a sanitizer with a known secret and workspace/server path rules."""
    workspace = Path("/opt/atoms-demo/data/workspaces/session-1")
    return ActivitySanitizer(
        secrets=(value,),
        path_rules=build_path_rules(
            workspace_path=workspace,
            session_id="session-1",
            data_dir=Path("/opt/atoms-demo/data"),
        ),
    )


def test_decode_named_entities_and_nbsp() -> None:
    """Common named entities decode to plain characters; nbsp becomes a space."""
    assert decode_html_entities("Chapter &amp; Chat") == "Chapter & Chat"
    assert (
        decode_html_entities("&lt;tag&gt; &quot;q&quot; &#39;s&#39; &apos;t&apos;")
        == "<tag> \"q\" 's' 't'"
    )
    assert decode_html_entities("Chapter&nbsp;&amp;&nbsp;Chat") == ("Chapter & Chat")


def test_decode_decimal_and_hex_numeric_references() -> None:
    """Decimal and hex numeric references (lower/upper x) decode to scalars."""
    assert decode_html_entities("&#38;&#60;&#62;&#34;&#39;&#8217;") == ("&<>\"'\u2019")
    assert decode_html_entities("&#x26;&#X26;&#x3C;&#x3E;&#x27;&#x2019;") == (
        "&&<>'\u2019"
    )
    assert decode_html_entities("&#x1F600;") == "😀"


def test_decode_is_single_pass_without_rescanning_replacements() -> None:
    """Double-encoded entities decode once; replacements are not rescanned."""
    assert decode_html_entities("&amp;amp;") == "&amp;"
    assert decode_html_entities("&amp;lt;") == "&lt;"
    assert decode_html_entities("&amp;#38;") == "&#38;"
    assert decode_html_entities("&#38;amp;") == "&amp;"
    assert decode_html_entities("&lt;script&gt;") == "<script>"


def test_decode_requires_semicolon_and_supported_named_form() -> None:
    """Semicolon-less/malformed/unsupported entities are left literal."""
    for raw in (
        "&amp",
        "&ampx",
        "&lt no semicolon",
        "&#38",
        "&#x26",
        "&#;",
        "&#x;",
        "&#xGG;",
        "&unknown;",
        "&AMP;",
        "&#XZZ;",
        "plain & ampersand",
    ):
        assert decode_html_entities(raw) == raw


def test_decode_leaves_invalid_or_unsafe_references_literal() -> None:
    """Out-of-range, surrogate, NUL, malformed, and C0/C1 refs stay literal."""
    for raw in (
        "&#0;",
        "&#x0;",
        "&#1114112;",
        "&#x110000;",
        "&#9999999;",
        "&#55296;",
        "&#xD800;",
        "&#xDFFF;",
        "&#1;",
        "&#127;",
        "&#x7F;",
        "&#x1F;",
        "&#x85;",
    ):
        assert decode_html_entities(raw) == raw


def test_decode_whitespace_controls_become_plain_spaces() -> None:
    """Whitespace numeric refs never introduce newlines/tabs/control chars."""
    for raw in (
        "&#9;",
        "&#10;",
        "&#11;",
        "&#12;",
        "&#13;",
        "&#32;",
        "&#160;",
        "&#x2028;",
        "&#8233;",
        "&#xFEFF;",
    ):
        assert decode_html_entities(raw) == " "
    decoded = decode_html_entities("Line&#10;Tab&#9;Next")
    assert decoded == "Line Tab Next"
    assert "\n" not in decoded
    assert "\t" not in decoded


def test_decode_output_is_plain_text_json_and_utf8_safe() -> None:
    """Decoded strings remain plain strings safe for JSON/UTF-8 transport."""
    decoded = decode_html_entities(
        "&lt;script&gt;alert(1)&lt;/script&gt; "
        "&lt;img src=x onerror=&quot;alert(1)&quot;&gt; "
        "&#xD800; &#x110000;",
    )
    assert decoded == (
        '<script>alert(1)</script> <img src=x onerror="alert(1)"> &#xD800; &#x110000;'
    )
    # No HTML rendering happens: the result is an ordinary plain string.
    assert isinstance(decoded, str)
    encoded = json.dumps({"text": decoded}, ensure_ascii=False).encode("utf-8")
    assert json.loads(encoded) == {"text": decoded}


def test_finalize_model_plain_text_decodes_after_sanitizer_and_bounds() -> None:
    """Decode runs after sanitizer/redaction, then revalidates and bounds."""
    sanitizer = _sanitizer()
    title = finalize_model_plain_text(
        "Chapter &amp; Chat &#39;club&#39; &lt;b&gt;ok&lt;/b&gt;",
        sanitizer,
        MAX_PROGRESS_TITLE_CHARS,
    )
    assert title == "Chapter & Chat 'club' <b>ok</b>"
    assert len(title) <= MAX_PROGRESS_TITLE_CHARS

    # Near-limit raw text containing entities stays within the final bound.
    near_limit = "A" * 75 + "&amp;"
    assert len(near_limit) == 80
    decoded = finalize_model_plain_text(
        near_limit,
        sanitizer,
        MAX_PROGRESS_TITLE_CHARS,
    )
    assert decoded == "A" * 75 + "&"
    assert len(decoded) <= MAX_PROGRESS_TITLE_CHARS

    # Entity-encoded secret is decoded after first sanitizer then redacted by
    # the post-decode revalidation pass.
    encoded_secret = "&#83;3CR3T"  # noqa: S105
    finalized = finalize_model_plain_text(
        encoded_secret,
        sanitizer,
        MAX_PROGRESS_TITLE_CHARS,
    )
    assert finalized == "[redacted]"
    assert "S3CR3T" not in finalized

    # Entity-encoded server path is decoded then normalized by revalidation.
    encoded_path = "&#47;opt/atoms-demo/app"
    normalized = finalize_model_plain_text(
        encoded_path,
        sanitizer,
        MAX_PROGRESS_TITLE_CHARS,
    )
    assert normalized == "<server>/app"
    assert "/opt/atoms-demo" not in normalized


def test_finalize_post_decode_redaction_expansion_truncates_with_marker() -> None:
    """Post-decode revalidation expansion is bounded with marker inside limit."""
    sanitizer = ActivitySanitizer(secrets=("S",), path_rules=())
    raw = "A" * 75 + "&#83;"  # 80 raw code points, decodes to "A"*75 + "S"
    assert len(raw) == 80
    bounded = finalize_model_plain_text(raw, sanitizer, 80)
    assert len(bounded) == 80
    assert bounded.endswith(TRUNCATION_MARKER)
    assert "S" not in bounded[: 80 - len(TRUNCATION_MARKER)]
    assert "[redacted]" not in bounded[: 80 - len(TRUNCATION_MARKER)]


def test_sanitize_progress_payload_decodes_all_model_fields() -> None:
    """Progress title/detail/labels decode entities and stay bounded."""
    sanitizer = _sanitizer()
    result = sanitize_progress_payload(
        {
            "stage": "building",
            "title": "Building Chapter &amp; Chat &#39;site&#39;",
            "detail": (
                "Using &lt;strong&gt;plain&lt;/strong&gt; &amp; &#x2019;quotes&#x2019;"
            ),
            "plan": [
                {
                    "id": "a",
                    "label": "Review &amp; polish &lt;b&gt;safe&lt;/b&gt;",
                    "status": "done",
                },
                {
                    "id": "b",
                    "label": "Check &#38; numeric &#x26; entities",
                    "status": "in_progress",
                },
            ],
        },
        sanitizer,
    )
    assert result is not None
    assert result["title"] == "Building Chapter & Chat 'site'"
    assert result["detail"] == "Using <strong>plain</strong> & \u2019quotes\u2019"
    plan = result["plan"]
    assert isinstance(plan, list)
    assert [item["label"] for item in plan] == [
        "Review & polish <b>safe</b>",
        "Check & numeric & entities",
    ]
    serialized = json.dumps(result)
    for raw_entity in ("&amp;", "&lt;", "&gt;", "&#39;", "&#x26;", "&#8217;"):
        assert raw_entity not in serialized
    assert len(str(result["title"])) <= MAX_PROGRESS_TITLE_CHARS
    assert result["detail"] is None or (
        len(str(result["detail"])) <= MAX_PROGRESS_DETAIL_CHARS
    )
    for item in plan:
        assert len(str(item["label"])) <= MAX_PROGRESS_LABEL_CHARS


def test_sanitize_progress_payload_redacts_entity_encoded_secret_and_path() -> None:
    """Entity-encoded secrets and server paths cannot bypass post-decode checks."""
    sanitizer = _sanitizer(value=_TEST_SECRET)
    result = sanitize_progress_payload(
        {
            "stage": "building",
            "title": "Use &#83;3CR3T and &lt;S3C&#82;3T&gt;",
            "detail": "Open &#47;opt/atoms-demo/data/workspaces/session-1/app",
            "plan": [
                {
                    "id": "a",
                    "label": "Remove &#83;3CR3T",
                    "status": "in_progress",
                },
            ],
        },
        sanitizer,
    )
    assert result is not None
    serialized = json.dumps(result)
    assert "S3CR3T" not in serialized
    assert "/opt/atoms-demo" not in serialized
    assert "[redacted]" in serialized
    assert "workspaces/session-1/app" in serialized


def test_sanitize_progress_payload_entity_only_required_fields_ignored() -> None:
    """Entity-only title/label becomes empty and invalid; detail becomes null."""
    sanitizer = _sanitizer()
    base = {
        "stage": "planning",
        "title": "Valid &amp; title",
        "detail": "&nbsp;",
        "plan": [],
    }
    result = sanitize_progress_payload(base, sanitizer)
    assert result is not None
    assert result["title"] == "Valid & title"
    assert result["detail"] is None

    assert (
        sanitize_progress_payload(
            {**base, "title": "&nbsp;"},
            sanitizer,
        )
        is None
    )
    assert (
        sanitize_progress_payload(
            {
                **base,
                "plan": [{"id": "a", "label": "&nbsp;", "status": "pending"}],
            },
            sanitizer,
        )
        is None
    )


def test_sanitize_plan_payload_decodes_all_fields_and_preserves_injection_text() -> (
    None
):
    """Plan title/summary/step fields decode to plain text with bounds intact."""
    sanitizer = _sanitizer()
    result = sanitize_plan_payload(
        {
            "title": "Chapter &amp; Chat neighborhood book club page",
            "summary": (
                "A cozy page &lt;script&gt;alert(1)&lt;/script&gt; &amp; "
                "&#x2019;quotes&#x2019;"
            ),
            "steps": [
                {
                    "id": "inspect",
                    "title": "Review Chapter &amp; Chat notes",
                    "detail": "Check &lt;img src=x onerror=&quot;alert(1)&quot;&gt;",
                },
                {
                    "id": "build",
                    "title": "Build &amp; verify &#38; page",
                    "detail": "Use plain &#39;characters&#39;",
                },
            ],
        },
        sanitizer,
    )
    assert result is not None
    assert result["title"] == "Chapter & Chat neighborhood book club page"
    assert result["summary"] == (
        "A cozy page <script>alert(1)</script> & \u2019quotes\u2019"
    )
    steps = result["steps"]
    assert isinstance(steps, list)
    assert [step["title"] for step in steps] == [
        "Review Chapter & Chat notes",
        "Build & verify & page",
    ]
    assert [step["detail"] for step in steps] == [
        'Check <img src=x onerror="alert(1)">',
        "Use plain 'characters'",
    ]
    serialized = json.dumps(result)
    for raw_entity in ("&amp;", "&lt;", "&gt;", "&quot;", "&#39;", "&#x2019;"):
        assert raw_entity not in serialized
    assert "<script>alert(1)</script>" in serialized
    assert len(str(result["title"])) <= PLAN_TITLE_MAX_CHARS
    assert len(str(result["summary"])) <= PLAN_SUMMARY_MAX_CHARS
    for step in steps:
        assert len(str(step["title"])) <= PLAN_STEP_TITLE_MAX_CHARS
        assert step["detail"] is None or (
            len(str(step["detail"])) <= PLAN_STEP_DETAIL_MAX_CHARS
        )


def test_sanitize_plan_payload_redacts_entity_encoded_secret_and_path() -> None:
    """Plan decoding revalidates redaction/paths and one-pass double encoding."""
    sanitizer = _sanitizer(value=_TEST_SECRET)
    result = sanitize_plan_payload(
        {
            "title": "Plan &#83;3CR3T &amp;amp; more",
            "summary": "Read &#47;opt/atoms-demo/data/workspaces/session-1/app",
            "steps": [
                {
                    "id": "a",
                    "title": "Remove &lt;S3C&#82;3T&gt;",
                    "detail": "Check &#38; and &amp;lt;tag&amp;gt;",
                },
            ],
        },
        sanitizer,
    )
    assert result is not None
    assert "S3CR3T" not in json.dumps(result)
    assert "/opt/atoms-demo" not in json.dumps(result)
    assert "[redacted]" in json.dumps(result)
    assert "workspaces/session-1/app" in json.dumps(result)
    assert result["title"] == "Plan [redacted] &amp; more"
    steps = result["steps"]
    assert isinstance(steps, list)
    assert steps[0]["title"] == "Remove <[redacted]>"
    assert steps[0]["detail"] == "Check & and &lt;tag&gt;"


def test_sanitize_plan_payload_entity_only_required_fields_ignored() -> None:
    """Entity-only titles/summaries/step titles are invalid; detail omitted."""
    sanitizer = _sanitizer()
    valid = {
        "title": "Valid &amp; plan",
        "summary": "Plain summary",
        "steps": [{"id": "a", "title": "Step &amp; one", "detail": "&nbsp;"}],
    }
    result = sanitize_plan_payload(valid, sanitizer)
    assert result is not None
    assert result["title"] == "Valid & plan"
    steps = result["steps"]
    assert isinstance(steps, list)
    assert steps[0]["title"] == "Step & one"
    assert steps[0]["detail"] is None
    for changed in (
        {**valid, "title": "&nbsp;"},
        {**valid, "summary": "&#x20;"},
        {
            **valid,
            "steps": [{"id": "a", "title": "&nbsp;", "detail": None}],
        },
    ):
        assert sanitize_plan_payload(changed, sanitizer) is None


def test_sanitize_rejects_raw_over_limit_before_entity_decode() -> None:
    """Raw over-limit fields still fail validation even when entities would shrink."""
    sanitizer = _sanitizer()
    raw_title = "A" * 116 + "&amp;"
    assert len(raw_title) == 121
    progress_title = "A" * 76 + "&amp;"
    assert len(progress_title) == 81
    assert (
        sanitize_plan_payload(
            {
                "title": raw_title,
                "summary": "Summary",
                "steps": [{"id": "a", "title": "Step", "detail": None}],
            },
            sanitizer,
        )
        is None
    )
    assert (
        sanitize_progress_payload(
            {"stage": "planning", "title": progress_title},
            sanitizer,
        )
        is None
    )


def test_approval_message_is_derived_from_finalized_title_without_double_decode() -> (
    None
):
    """Approval helper preserves the finalized title literally (one-pass rule)."""
    assert build_approval_message_content("Chapter & Chat") == (
        "Approve plan: Chapter & Chat"
    )
    assert build_approval_message_content("Double &amp; entity plan") == (
        "Approve plan: Double &amp; entity plan"
    )


def test_prompt_guidance_requires_plain_characters_not_html_entities() -> None:
    """Planning, execution, and ordinary prompts forbid HTML-entity output."""
    planning = build_harness_prompt("Build a tea shop", turn_kind="planning")
    execution = build_harness_prompt("Build a tea shop", turn_kind="execution")
    ordinary = build_harness_prompt("Build a tea shop")
    assert ordinary == execution
    for prompt in (planning, execution, ordinary):
        assert PLAIN_GUIDANCE in prompt
        for expected in (
            "use `&`, `<`, `>`, `\"`, and `'` directly",
            "write `Chapter & Chat`, not `Chapter &amp; Chat`",
            "never emit `&lt;`, `&gt;`, `&quot;`, `&#39;`, or numeric entities",
            "progress titles, details, plan labels, plan titles, summaries",
            "approval messages",
        ):
            assert expected in prompt
    assert "Write plan titles, summaries, and steps with plain characters" in planning
    assert "Chapter & Chat` instead of" in planning
    assert "never output HTML entities or HTML markup" in planning
    assert "Atoms" not in planning
    assert "Atoms" not in execution
