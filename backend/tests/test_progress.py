"""Unit tests for progress validation, sanitization, and derived helpers."""

import random
from pathlib import Path

import pytest

from atoms_backend.services.activity_sanitize import (
    TRUNCATION_MARKER,
    ActivitySanitizer,
    build_path_rules,
)
from atoms_backend.services.progress import (
    MAX_PROGRESS_DETAIL_CHARS,
    MAX_PROGRESS_LABEL_CHARS,
    MAX_PROGRESS_TITLE_CHARS,
    classify_derived_tool_trigger,
    derived_final_fallback_text,
    derived_progress_text,
    make_progress_frame,
    normalize_and_validate_progress,
    normalize_progress_text,
    promote_derived_stage,
    sanitize_progress_payload,
)

WORKSPACE_SECRET = "deepseek-secret-value-xyz"  # noqa: S105
WORKER_SECRET = "worker-token-secret-xyz"  # noqa: S105
INTERNAL_SECRET = "internal-token-secret-xyz"  # noqa: S105
DB_SECRET = "db-pass-secret-xyz"  # noqa: S105
REDIS_SECRET = "redis-pass-secret-xyz"  # noqa: S105


def _sanitizer(tmp_path: Path) -> ActivitySanitizer:
    workspace = tmp_path / "data" / "workspaces" / "session-1"
    return ActivitySanitizer(
        secrets=(
            WORKSPACE_SECRET,
            WORKER_SECRET,
            INTERNAL_SECRET,
            DB_SECRET,
            REDIS_SECRET,
        ),
        path_rules=build_path_rules(
            workspace_path=workspace,
            session_id="session-1",
            data_dir=tmp_path / "data",
        ),
    )


def test_normalize_progress_text_collapses_whitespace_and_trims() -> None:
    """Whitespace runs including newlines/tabs collapse to single spaces."""
    assert normalize_progress_text("  Plan\n\t the   page \r\n") == "Plan the page"
    assert normalize_progress_text("one") == "one"
    assert normalize_progress_text(" \t\n ") == ""


def test_normalize_and_validate_valid_unknown_fields_and_nulls() -> None:
    """Valid raw input normalizes strings, nulls, and ignores extra fields."""
    payload, reason = normalize_and_validate_progress(
        {
            "stage": "planning",
            "title": "  Plan\n\t the   page  ",
            "detail": "  ",
            "plan": [
                {
                    "id": "step_1",
                    "label": "  Understand\trequest ",
                    "status": "in_progress",
                    "ignored": {"nested": True},
                },
            ],
            "extra": "ignored",
        },
    )
    assert reason is None
    assert payload is not None
    assert payload.as_dict() == {
        "stage": "planning",
        "title": "Plan the page",
        "detail": None,
        "plan": [
            {"id": "step_1", "label": "Understand request", "status": "in_progress"},
        ],
    }

    minimal, reason = normalize_and_validate_progress(
        {"stage": "analyzing", "title": "Analyzing"},
    )
    assert reason is None
    assert minimal is not None
    assert minimal.as_dict() == {
        "stage": "analyzing",
        "title": "Analyzing",
        "detail": None,
        "plan": [],
    }

    nulls, reason = normalize_and_validate_progress(
        {
            "stage": "building",
            "title": "Building",
            "detail": None,
            "plan": None,
        },
    )
    assert reason is None
    assert nulls is not None
    assert nulls.detail is None
    assert nulls.as_dict()["plan"] == []


def test_unicode_code_point_boundaries() -> None:
    """Length limits count Unicode code points, including astral emoji."""
    title_ok, reason = normalize_and_validate_progress(
        {"stage": "analyzing", "title": "😀" * MAX_PROGRESS_TITLE_CHARS},
    )
    assert reason is None
    assert title_ok is not None
    assert len(title_ok.title) == MAX_PROGRESS_TITLE_CHARS

    _payload, reason = normalize_and_validate_progress(
        {"stage": "analyzing", "title": "😀" * (MAX_PROGRESS_TITLE_CHARS + 1)},
    )
    assert reason == "title_too_long"

    detail_ok, reason = normalize_and_validate_progress(
        {
            "stage": "analyzing",
            "title": "Title",
            "detail": "😀" * MAX_PROGRESS_DETAIL_CHARS,
        },
    )
    assert reason is None
    assert detail_ok is not None
    assert detail_ok.detail is not None
    assert len(detail_ok.detail) == MAX_PROGRESS_DETAIL_CHARS

    _payload, reason = normalize_and_validate_progress(
        {
            "stage": "analyzing",
            "title": "Title",
            "detail": "😀" * (MAX_PROGRESS_DETAIL_CHARS + 1),
        },
    )
    assert reason == "detail_too_long"

    label_ok, reason = normalize_and_validate_progress(
        {
            "stage": "planning",
            "title": "Title",
            "plan": [
                {
                    "id": "a",
                    "label": "😀" * MAX_PROGRESS_LABEL_CHARS,
                    "status": "pending",
                },
            ],
        },
    )
    assert reason is None
    assert label_ok is not None
    assert len(label_ok.plan[0]["label"]) == MAX_PROGRESS_LABEL_CHARS

    _payload, reason = normalize_and_validate_progress(
        {
            "stage": "planning",
            "title": "Title",
            "plan": [
                {
                    "id": "a",
                    "label": "😀" * (MAX_PROGRESS_LABEL_CHARS + 1),
                    "status": "pending",
                },
            ],
        },
    )
    assert reason == "plan_label_too_long"


@pytest.mark.parametrize(
    ("raw", "expected_reason"),
    [
        ("not-a-dict", "invalid_input"),
        (None, "invalid_input"),
        ([], "invalid_input"),
        ({"title": "Missing stage"}, "invalid_stage"),
        ({"stage": 1, "title": "Title"}, "invalid_stage"),
        ({"stage": "unknown", "title": "Title"}, "invalid_stage"),
        ({"stage": " analyzing", "title": "Title"}, "invalid_stage"),
        ({"stage": "analyzing"}, "invalid_title"),
        ({"stage": "analyzing", "title": 5}, "invalid_title"),
        ({"stage": "analyzing", "title": "   \n\t "}, "title_required"),
        ({"stage": "analyzing", "title": "x" * 81}, "title_too_long"),
        ({"stage": "analyzing", "title": "Title", "detail": 5}, "invalid_detail"),
        ({"stage": "analyzing", "title": "Title", "detail": ["x"]}, "invalid_detail"),
        (
            {"stage": "analyzing", "title": "Title", "detail": "x" * 241},
            "detail_too_long",
        ),
        ({"stage": "analyzing", "title": "Title", "plan": "steps"}, "invalid_plan"),
        ({"stage": "analyzing", "title": "Title", "plan": {}}, "invalid_plan"),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [
                    {"id": f"i{index}", "label": "Step", "status": "pending"}
                    for index in range(7)
                ],
            },
            "plan_too_long",
        ),
        (
            {"stage": "analyzing", "title": "Title", "plan": ["step"]},
            "invalid_plan_item",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [{"id": 1, "label": "Step", "status": "pending"}],
            },
            "invalid_plan_id",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [{"id": "Upper", "label": "Step", "status": "pending"}],
            },
            "invalid_plan_id",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [{"id": "-bad", "label": "Step", "status": "pending"}],
            },
            "invalid_plan_id",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [{"id": "a" * 25, "label": "Step", "status": "pending"}],
            },
            "invalid_plan_id",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [
                    {"id": "dup", "label": "One", "status": "done"},
                    {"id": "dup", "label": "Two", "status": "pending"},
                ],
            },
            "duplicate_plan_id",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [{"id": "a", "label": 2, "status": "pending"}],
            },
            "invalid_plan_label",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [{"id": "a", "label": " \n ", "status": "pending"}],
            },
            "plan_label_required",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [{"id": "a", "label": "x" * 61, "status": "pending"}],
            },
            "plan_label_too_long",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [{"id": "a", "label": "Step", "status": "doing"}],
            },
            "invalid_plan_status",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [{"id": "a", "label": "Step"}],
            },
            "invalid_plan_status",
        ),
        (
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [
                    {"id": "a", "label": "One", "status": "in_progress"},
                    {"id": "b", "label": "Two", "status": "in_progress"},
                ],
            },
            "too_many_in_progress",
        ),
    ],
)
def test_validation_failure_cases(raw: object, expected_reason: str) -> None:
    """Every raw validation rule fails with a short machine-readable reason."""
    payload, reason = normalize_and_validate_progress(raw)
    assert payload is None
    assert reason == expected_reason


def test_sanitize_redacts_secrets_and_replaces_known_paths(tmp_path: Path) -> None:
    """Server phase redacts known secrets and replaces known server paths."""
    workspace = "/w/session-1"
    sanitizer = ActivitySanitizer(
        secrets=(
            WORKSPACE_SECRET,
            WORKER_SECRET,
            INTERNAL_SECRET,
            DB_SECRET,
            REDIS_SECRET,
        ),
        path_rules=build_path_rules(
            workspace_path=workspace,
            session_id="session-1",
            data_dir="/data",
        ),
    )
    raw = {
        "stage": "building",
        "title": f"Edit {workspace}/app",
        "detail": (
            f"/opt/atoms-demo/.env {WORKSPACE_SECRET} {WORKER_SECRET} {DB_SECRET}"
        ),
        "plan": [
            {
                "id": "a",
                "label": f"Remove {INTERNAL_SECRET} from {workspace}",
                "status": "in_progress",
            },
        ],
    }
    result = sanitize_progress_payload(raw, sanitizer)
    assert result is not None
    serialized = str(result)
    for forbidden in (
        WORKSPACE_SECRET,
        WORKER_SECRET,
        INTERNAL_SECRET,
        DB_SECRET,
        REDIS_SECRET,
        workspace,
        "/opt/atoms-demo",
    ):
        assert forbidden not in serialized
    assert "workspaces/session-1" in str(result["title"])
    assert "<server>" in str(result["detail"])
    assert str(result["title"]).startswith("Edit ")
    assert "workspaces/session-1" in str(result["plan"])


def test_sanitize_bounds_after_redaction_expansion_counts_marker_inside(
    tmp_path: Path,
) -> None:
    """Redaction can expand text; truncation marker counts inside code point bound."""
    sanitizer = ActivitySanitizer(
        secrets=("S3CR3T",),
        path_rules=(),
    )
    # "S3CR3T" (6 code points) becomes "[redacted]" (10 code points).
    title = "A" * 74 + "S3CR3T"
    assert len(title) == 80
    detail = "B" * 234 + "S3CR3T"
    assert len(detail) == 240
    label = "C" * 54 + "S3CR3T"
    assert len(label) == 60
    result = sanitize_progress_payload(
        {
            "stage": "building",
            "title": title,
            "detail": detail,
            "plan": [
                {"id": "step", "label": label, "status": "in_progress"},
            ],
        },
        sanitizer,
    )
    assert result is not None
    sanitized_title = str(result["title"])
    sanitized_detail = str(result["detail"])
    plan = result["plan"]
    assert isinstance(plan, list)
    assert isinstance(plan[0], dict)
    sanitized_label = str(plan[0]["label"])
    for value, bound in (
        (sanitized_title, MAX_PROGRESS_TITLE_CHARS),
        (sanitized_detail, MAX_PROGRESS_DETAIL_CHARS),
        (sanitized_label, MAX_PROGRESS_LABEL_CHARS),
    ):
        assert len(value) <= bound
        assert value.endswith(TRUNCATION_MARKER)
        assert "S3CR3T" not in value
        assert "[redacted]" not in value[: bound - len(TRUNCATION_MARKER)]


def test_sanitize_unicode_truncation_marker_counts_inside_bound(
    tmp_path: Path,
) -> None:
    """Unicode truncation counts code points and keeps marker inside bound."""
    sanitizer = ActivitySanitizer(secrets=("S3CR3T",), path_rules=())
    title = "😀" * 73 + "S3CR3T"
    assert len(title) == 79
    result = sanitize_progress_payload(
        {"stage": "analyzing", "title": title},
        sanitizer,
    )
    assert result is not None
    sanitized = str(result["title"])
    assert len(sanitized) <= MAX_PROGRESS_TITLE_CHARS
    assert sanitized.endswith(TRUNCATION_MARKER)
    assert "S3CR3T" not in sanitized


def test_sanitize_invalid_or_over_limit_raw_is_ignored_not_truncated(
    tmp_path: Path,
) -> None:
    """Invalid internal raw events are ignored instead of silently truncated."""
    sanitizer = _sanitizer(tmp_path)
    assert (
        sanitize_progress_payload(
            {"stage": "analyzing", "title": "x" * 81},
            sanitizer,
        )
        is None
    )
    assert (
        sanitize_progress_payload(
            {
                "stage": "analyzing",
                "title": "Title",
                "detail": "x" * 241,
            },
            sanitizer,
        )
        is None
    )
    assert (
        sanitize_progress_payload(
            {
                "stage": "analyzing",
                "title": "Title",
                "plan": [
                    {"id": "a", "label": "x" * 61, "status": "pending"},
                ],
            },
            sanitizer,
        )
        is None
    )


def test_progress_sanitization_fuzz_properties(tmp_path: Path) -> None:
    """Randomized valid inputs keep bounds and never leak secrets or paths."""
    rng = random.Random(4921)  # noqa: S311
    workspace = tmp_path / "data" / "workspaces" / "session-1"
    secret = "S3CR3T"  # noqa: S105
    sanitizer = ActivitySanitizer(
        secrets=(secret, WORKSPACE_SECRET),
        path_rules=build_path_rules(
            workspace_path=workspace,
            session_id="session-1",
            data_dir=tmp_path / "data",
        ),
    )
    alphabet = ["a", "B", " ", "\n", "\t", "😀", "é", "中"]
    for _ in range(80):
        title = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 80)))
        if not normalize_progress_text(title):
            title = "fallback"
        detail = (
            None
            if rng.random() < 0.25
            else "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 240)))
        )
        label = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 60)))
        if not normalize_progress_text(label):
            label = "label"
        raw = {
            "stage": rng.choice(
                ["analyzing", "planning", "building", "checking", "wrapping_up"],
            ),
            "title": title,
            "detail": detail,
            "plan": [
                {"id": "step", "label": label, "status": "pending"},
            ],
        }
        payload, reason = normalize_and_validate_progress(raw)
        if reason is not None:
            assert sanitize_progress_payload(raw, sanitizer) is None
            continue
        result = sanitize_progress_payload(raw, sanitizer)
        assert payload is not None
        assert result is not None
        assert result == sanitize_progress_payload(raw, sanitizer)
        assert 1 <= len(str(result["title"])) <= MAX_PROGRESS_TITLE_CHARS
        raw_detail = result["detail"]
        assert raw_detail is None or (
            1 <= len(str(raw_detail)) <= MAX_PROGRESS_DETAIL_CHARS
        )
        plan = result["plan"]
        assert isinstance(plan, list)
        assert 1 <= len(str(plan[0]["label"])) <= MAX_PROGRESS_LABEL_CHARS
        serialized = str(result)
        # No known secret or workspace path can survive sanitization.
        assert secret not in serialized
        assert WORKSPACE_SECRET not in serialized
        assert str(workspace) not in serialized


def test_derived_progress_helpers() -> None:
    """Derived trigger classification, monotonic promotion, and defaults."""
    assert classify_derived_tool_trigger("read", "{}") == "planning"
    assert classify_derived_tool_trigger("glob", "{}") == "planning"
    assert classify_derived_tool_trigger("grep", "{}") == "planning"
    assert classify_derived_tool_trigger("write", "{}") == "building"
    assert classify_derived_tool_trigger("edit", "{}") == "building"
    assert classify_derived_tool_trigger("apply_patch", "{}") == "building"
    assert (
        classify_derived_tool_trigger("bash", '{"command":"pnpm build"}') == "checking"
    )
    assert (
        classify_derived_tool_trigger("bash", '{"command":"npm run TEST"}')
        == "checking"
    )
    assert classify_derived_tool_trigger("bash", '{"command":"ls -la"}') is None
    assert classify_derived_tool_trigger("verify_tool", "{}") == "checking"
    assert classify_derived_tool_trigger("report_progress", "{}") is None

    assert promote_derived_stage("analyzing", "planning") == "planning"
    assert promote_derived_stage("building", "planning") == "building"
    assert promote_derived_stage("wrapping_up", "building") == "wrapping_up"
    assert derived_progress_text("analyzing", queued=True) == (
        "Waiting to start",
        "Your request is queued and will start shortly.",
    )
    assert derived_progress_text("analyzing")[0] == "Analyzing your request"
    assert derived_final_fallback_text("done")[0] == "Completed"
    assert derived_final_fallback_text("cancelled")[0] == "Cancelled"
    assert derived_final_fallback_text("error")[0] == "Could not complete"
    frame = make_progress_frame(
        session_id="sid",
        turn_id="tid",
        seq=3,
        progress={"stage": "planning"},
    )
    assert frame == {
        "type": "progress",
        "session_id": "sid",
        "turn_id": "tid",
        "seq": 3,
        "progress": {"stage": "planning"},
    }
