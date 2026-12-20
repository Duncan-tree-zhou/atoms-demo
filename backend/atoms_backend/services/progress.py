"""Progress payload validation, sanitization, and derived-progress helpers.

The helpers here implement the authoritative server-side phase of the
``report_progress`` contract: defensively validate raw progress fields, apply
known-secret redaction and server path replacement, then bound strings with a
marker that counts inside the bound. They also hold the deterministic derived
stage fallback heuristics shared by the turn coordinator and its tests.
"""

import re
from dataclasses import dataclass

from atoms_backend.services.activity_sanitize import (
    ActivitySanitizer,
    has_unpaired_surrogate,
    truncate_with_marker,
)
from atoms_backend.services.html_entities import (
    JS_WHITESPACE_CHARS,
    decode_html_entities,
)

PROGRESS_STAGES = (
    "analyzing",
    "planning",
    "building",
    "checking",
    "wrapping_up",
)
PROGRESS_STAGE_ORDER = {stage: index for index, stage in enumerate(PROGRESS_STAGES)}
PROGRESS_STATUSES = ("running", "done", "error", "cancelled")
PROGRESS_SOURCES = ("model", "derived")
PLAN_ITEM_STATUSES = ("pending", "in_progress", "done")
MAX_PROGRESS_TITLE_CHARS = 80
MAX_PROGRESS_DETAIL_CHARS = 240
MAX_PROGRESS_LABEL_CHARS = 60
MAX_PROGRESS_PLAN_ITEMS = 6
PLAN_ITEM_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
CONTROL_TOOL_NAME = "report_progress"

# ECMAScript WhiteSpace + LineTerminator characters matched by JS ``/\s/``
# (imported from html_entities; used by the worker plugin and console frontend
# so normalization agrees).
_JS_WHITESPACE_RE = re.compile("[" + re.escape(JS_WHITESPACE_CHARS) + "]+")

QUEUED_PROGRESS_TITLE = "Waiting to start"
QUEUED_PROGRESS_DETAIL = "Your request is queued and will start shortly."

DERIVED_PROGRESS_TEXT = {
    "analyzing": (
        "Analyzing your request",
        "Understanding what you need.",
    ),
    "planning": (
        "Planning the changes",
        "Deciding what to build and where.",
    ),
    "building": (
        "Building the site",
        "Writing the pages and components.",
    ),
    "checking": (
        "Checking the result",
        "Verifying the build and output.",
    ),
    "wrapping_up": (
        "Wrapping up",
        "Preparing the final answer.",
    ),
}

DERIVED_FINAL_FALLBACK_TEXT = {
    "done": ("Completed", "The request has finished."),
    "cancelled": ("Cancelled", "The request was cancelled."),
    "error": ("Could not complete", "The request failed before finishing."),
}

INSPECTION_TOOL_NAMES = frozenset({"read", "glob", "grep", "read_image"})
MUTATION_TOOL_NAMES = frozenset(
    {"write", "edit", "apply_patch", "str_replace_editor"},
)
SHELL_TOOL_NAMES = frozenset({"bash", "pwsh", "shell"})
CHECK_KEYWORDS = ("build", "test", "lint", "check", "verify")


@dataclass(frozen=True, slots=True)
class ProgressPayload:
    """Normalized, raw-validated progress input before server sanitization."""

    stage: str
    title: str
    detail: str | None
    plan: tuple[dict[str, str], ...]

    def as_dict(self) -> dict[str, object]:
        """Return the normalized payload as a plain JSON-compatible object."""
        return {
            "stage": self.stage,
            "title": self.title,
            "detail": self.detail,
            "plan": [dict(item) for item in self.plan],
        }


def normalize_progress_text(value: str) -> str:
    """Trim and collapse ECMAScript whitespace runs to single plain spaces."""
    return _JS_WHITESPACE_RE.sub(" ", value).strip(JS_WHITESPACE_CHARS)


def finalize_model_plain_text(
    text: str,
    sanitizer: ActivitySanitizer,
    limit: int,
) -> str:
    """Sanitize, decode, revalidate, normalize, and bound model plain text.

    Order (issue #72): existing sanitizer/redaction (known secrets + server
    paths) first, then one-pass HTML-entity decoding, then a defense-in-depth
    re-run of the same sanitizer so entity-encoded secrets/paths cannot bypass
    redaction or path replacement, then single-line whitespace/control
    normalization, and finally the existing code-point bound with the
    truncation marker counting inside the limit. Decoding maps every supported
    entity to at most one safe character, so it never expands the text; the
    final bound still covers any expansion from the post-decode sanitizer pass.
    """
    cleaned = sanitizer.clean(text)
    decoded = decode_html_entities(cleaned)
    revalidated = sanitizer.clean(decoded)
    normalized = normalize_progress_text(revalidated)
    return truncate_with_marker(normalized, limit)


class _ProgressValidationError(Exception):
    """Internal raw progress validation failure carrying a short reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _validate_title(raw: object) -> str:
    """Normalize and validate a progress title, raising on failure."""
    if not isinstance(raw, str):
        raise _ProgressValidationError("invalid_title")
    if has_unpaired_surrogate(raw):
        raise _ProgressValidationError("invalid_unicode")
    normalized = normalize_progress_text(raw)
    if not normalized:
        raise _ProgressValidationError("title_required")
    if len(normalized) > MAX_PROGRESS_TITLE_CHARS:
        raise _ProgressValidationError("title_too_long")
    return normalized


def _validate_detail(raw: object) -> str | None:
    """Normalize and validate an optional progress detail string."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _ProgressValidationError("invalid_detail")
    if has_unpaired_surrogate(raw):
        raise _ProgressValidationError("invalid_unicode")
    normalized = normalize_progress_text(raw)
    if not normalized:
        return None
    if len(normalized) > MAX_PROGRESS_DETAIL_CHARS:
        raise _ProgressValidationError("detail_too_long")
    return normalized


def _validate_plan_item(
    raw: object,
    seen_ids: set[str],
    in_progress_count: int,
) -> tuple[dict[str, str], int]:
    """Validate one plan item, returning the normalized item and in-progress sum."""
    if not isinstance(raw, dict):
        raise _ProgressValidationError("invalid_plan_item")
    raw_id = raw.get("id")
    if not isinstance(raw_id, str) or PLAN_ITEM_ID_RE.fullmatch(raw_id) is None:
        raise _ProgressValidationError("invalid_plan_id")
    if raw_id in seen_ids:
        raise _ProgressValidationError("duplicate_plan_id")
    raw_label = raw.get("label")
    if not isinstance(raw_label, str):
        raise _ProgressValidationError("invalid_plan_label")
    if has_unpaired_surrogate(raw_label):
        raise _ProgressValidationError("invalid_unicode")
    label = normalize_progress_text(raw_label)
    if not label:
        raise _ProgressValidationError("plan_label_required")
    if len(label) > MAX_PROGRESS_LABEL_CHARS:
        raise _ProgressValidationError("plan_label_too_long")
    raw_status = raw.get("status")
    if not isinstance(raw_status, str) or raw_status not in PLAN_ITEM_STATUSES:
        raise _ProgressValidationError("invalid_plan_status")
    next_in_progress = in_progress_count + (1 if raw_status == "in_progress" else 0)
    if next_in_progress > 1:
        raise _ProgressValidationError("too_many_in_progress")
    return {"id": raw_id, "label": label, "status": raw_status}, next_in_progress


def _validate_plan(raw: object) -> tuple[dict[str, str], ...]:
    """Validate and normalize an optional plan array."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise _ProgressValidationError("invalid_plan")
    if len(raw) > MAX_PROGRESS_PLAN_ITEMS:
        raise _ProgressValidationError("plan_too_long")
    seen_ids: set[str] = set()
    items: list[dict[str, str]] = []
    in_progress_count = 0
    for entry in raw:
        item, in_progress_count = _validate_plan_item(
            entry,
            seen_ids,
            in_progress_count,
        )
        seen_ids.add(item["id"])
        items.append(item)
    return tuple(items)


def normalize_and_validate_progress(
    raw: object,
) -> tuple[ProgressPayload | None, str | None]:
    """Validate raw progress fields and return normalized payload or reason.

    Unknown extra fields are ignored at both the top level and inside plan
    items. Raw over-limit values fail instead of being processed.
    """
    if not isinstance(raw, dict):
        return None, "invalid_input"
    raw_stage = raw.get("stage")
    if not isinstance(raw_stage, str) or raw_stage not in PROGRESS_STAGES:
        return None, "invalid_stage"
    try:
        title = _validate_title(raw.get("title"))
        detail = _validate_detail(raw.get("detail"))
        plan = _validate_plan(raw.get("plan"))
    except _ProgressValidationError as failure:
        return None, failure.reason
    return (
        ProgressPayload(
            stage=raw_stage,
            title=title,
            detail=detail,
            plan=plan,
        ),
        None,
    )


def sanitize_progress_payload(
    raw: object,
    sanitizer: ActivitySanitizer,
) -> dict[str, object] | None:
    """Return sanitized, decoded, and post-sanitization-bounded progress fields.

    Invalid raw internal events return ``None`` (ignored safely). Sanitization
    applies known-secret redaction and path replacement first, then decodes
    common HTML entities to plain characters, revalidates redaction/paths on the
    decoded text, and bounds each string with the truncation marker counting
    inside its limit. Fields that become empty after decoding (for example an
    entity-only title or label) are handled as invalid/omitted, never stored
    blank.
    """
    payload, reason = normalize_and_validate_progress(raw)
    if reason is not None or payload is None:
        return None
    title = finalize_model_plain_text(
        payload.title,
        sanitizer,
        MAX_PROGRESS_TITLE_CHARS,
    )
    if not title:
        return None
    detail: str | None = None
    if payload.detail is not None:
        cleaned_detail = finalize_model_plain_text(
            payload.detail,
            sanitizer,
            MAX_PROGRESS_DETAIL_CHARS,
        )
        if cleaned_detail:
            detail = cleaned_detail
    plan: list[dict[str, str]] = []
    for item in payload.plan:
        label = finalize_model_plain_text(
            item["label"],
            sanitizer,
            MAX_PROGRESS_LABEL_CHARS,
        )
        if not label:
            return None
        plan.append(
            {
                "id": item["id"],
                "label": label,
                "status": item["status"],
            },
        )
    return {
        "stage": payload.stage,
        "title": title,
        "detail": detail,
        "plan": plan,
    }


def promote_derived_stage(current: str, target: str) -> str:
    """Return the later stage in monotonic program stage order."""
    if PROGRESS_STAGE_ORDER[target] > PROGRESS_STAGE_ORDER[current]:
        return target
    return current


def derived_progress_text(stage: str, *, queued: bool = False) -> tuple[str, str]:
    """Return friendly derived title/detail text for one stage."""
    if queued and stage == "analyzing":
        return QUEUED_PROGRESS_TITLE, QUEUED_PROGRESS_DETAIL
    return DERIVED_PROGRESS_TEXT[stage]


def derived_final_fallback_text(final_status: str) -> tuple[str, str]:
    """Return friendly title/detail when no progress snapshot exists."""
    return DERIVED_FINAL_FALLBACK_TEXT.get(
        final_status,
        DERIVED_FINAL_FALLBACK_TEXT["error"],
    )


def classify_derived_tool_trigger(name: str, arguments: str) -> str | None:
    """Classify a tool call into a derived progress stage trigger, if any."""
    if name in MUTATION_TOOL_NAMES:
        return "building"
    if name in INSPECTION_TOOL_NAMES:
        return "planning"
    lowered_arguments = arguments.lower()
    if name in SHELL_TOOL_NAMES and any(
        keyword in lowered_arguments for keyword in CHECK_KEYWORDS
    ):
        return "checking"
    lowered_name = name.lower()
    if any(keyword in lowered_name for keyword in CHECK_KEYWORDS):
        return "checking"
    return None


def make_progress_frame(
    *,
    session_id: str,
    turn_id: str,
    seq: int,
    progress: dict[str, object],
) -> dict[str, object]:
    """Build one frozen public ``progress`` WebSocket frame."""
    return {
        "type": "progress",
        "session_id": session_id,
        "turn_id": turn_id,
        "seq": seq,
        "progress": progress,
    }
