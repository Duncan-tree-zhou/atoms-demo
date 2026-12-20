"""Plan payload validation, sanitization, and Phase 2 server helpers.

The worker plugin performs Phase 1 raw validation before emitting an internal
plan notification. These helpers implement the authoritative server-side Phase
2 revalidation, known-secret/path redaction, and post-sanitization bounds with a
truncation marker counting inside each bound.
"""

import re
from dataclasses import dataclass

from atoms_backend.services.activity_sanitize import (
    ActivitySanitizer,
    has_unpaired_surrogate,
)
from atoms_backend.services.progress import (
    finalize_model_plain_text,
    normalize_progress_text,
)

PLAN_TITLE_MIN_CHARS = 1
PLAN_TITLE_MAX_CHARS = 120
PLAN_SUMMARY_MAX_CHARS = 400
PLAN_STEPS_MIN = 1
PLAN_STEPS_MAX = 8
PLAN_STEP_TITLE_MAX_CHARS = 80
PLAN_STEP_DETAIL_MAX_CHARS = 240
PLAN_STEP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
CONTROL_TOOL_NAMES = frozenset({"report_progress", "propose_plan"})
PLANNING_TOOL_ALLOWLIST = frozenset(
    {"read", "glob", "grep", "read_image", "propose_plan", "report_progress"},
)
PLANNING_GUARD_UNAVAILABLE_MESSAGE = "Planning mode is unavailable. Please try again."
PLAN_MISSING_MESSAGE = "The agent did not propose a plan. Please try again."


def normalize_plan_text(value: str) -> str:
    """Trim and collapse ECMAScript whitespace runs to single plain spaces."""
    return normalize_progress_text(value)


def build_approval_message_content(title: str) -> str:
    """Derive the approval user message from the sanitized/decoded plan title.

    Plan titles are finalized (sanitized, entity-decoded once, revalidated, and
    bounded) before persistence, so the derived approval message inherits the
    exact plain-text title. The title is deliberately not decoded a second time
    here, which would make double-encoded input (``&amp;amp;`` stored as
    ``&amp;``) decay inconsistently between the plan title and its approval
    message.
    """
    return f"Approve plan: {title}"


@dataclass(frozen=True, slots=True)
class PlanPayload:
    """Normalized, raw-validated plan input before server sanitization."""

    title: str
    summary: str
    steps: tuple[dict[str, object], ...]

    def as_dict(self) -> dict[str, object]:
        """Return the normalized payload as a plain JSON-compatible object."""
        return {
            "title": self.title,
            "summary": self.summary,
            "steps": [dict(step) for step in self.steps],
        }


class _PlanValidationError(Exception):
    """Internal raw plan validation failure carrying a short reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _validate_plan_title(raw: object) -> str:
    """Normalize and validate a plan title, raising on failure."""
    if not isinstance(raw, str):
        raise _PlanValidationError("invalid_title")
    if has_unpaired_surrogate(raw):
        raise _PlanValidationError("invalid_unicode")
    normalized = normalize_plan_text(raw)
    if not normalized:
        raise _PlanValidationError("title_required")
    if len(normalized) > PLAN_TITLE_MAX_CHARS:
        raise _PlanValidationError("title_too_long")
    return normalized


def _validate_plan_summary(raw: object) -> str:
    """Normalize and validate a plan summary, raising on failure."""
    if not isinstance(raw, str):
        raise _PlanValidationError("invalid_summary")
    if has_unpaired_surrogate(raw):
        raise _PlanValidationError("invalid_unicode")
    normalized = normalize_plan_text(raw)
    if not normalized:
        raise _PlanValidationError("summary_required")
    if len(normalized) > PLAN_SUMMARY_MAX_CHARS:
        raise _PlanValidationError("summary_too_long")
    return normalized


def _validate_step_detail(raw: object) -> str | None:
    """Normalize and validate an optional step detail string."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _PlanValidationError("invalid_step_detail")
    if has_unpaired_surrogate(raw):
        raise _PlanValidationError("invalid_unicode")
    normalized = normalize_plan_text(raw)
    if not normalized:
        return None
    if len(normalized) > PLAN_STEP_DETAIL_MAX_CHARS:
        raise _PlanValidationError("step_detail_too_long")
    return normalized


def _validate_step(raw: object, seen_ids: set[str]) -> dict[str, object]:
    """Validate one plan step, returning the normalized step."""
    if not isinstance(raw, dict):
        raise _PlanValidationError("invalid_step")
    raw_id = raw.get("id")
    if not isinstance(raw_id, str) or PLAN_STEP_ID_RE.fullmatch(raw_id) is None:
        raise _PlanValidationError("invalid_step_id")
    if raw_id in seen_ids:
        raise _PlanValidationError("duplicate_step_id")
    raw_title = raw.get("title")
    if not isinstance(raw_title, str):
        raise _PlanValidationError("invalid_step_title")
    if has_unpaired_surrogate(raw_title):
        raise _PlanValidationError("invalid_unicode")
    title = normalize_plan_text(raw_title)
    if not title:
        raise _PlanValidationError("step_title_required")
    if len(title) > PLAN_STEP_TITLE_MAX_CHARS:
        raise _PlanValidationError("step_title_too_long")
    detail = _validate_step_detail(raw.get("detail"))
    return {"id": raw_id, "title": title, "detail": detail}


def _validate_steps(raw: object) -> tuple[dict[str, object], ...]:
    """Validate and normalize the plan steps array."""
    if not isinstance(raw, list):
        raise _PlanValidationError("invalid_steps")
    if len(raw) < PLAN_STEPS_MIN:
        raise _PlanValidationError("steps_required")
    if len(raw) > PLAN_STEPS_MAX:
        raise _PlanValidationError("steps_too_long")
    seen_ids: set[str] = set()
    steps: list[dict[str, object]] = []
    for entry in raw:
        step = _validate_step(entry, seen_ids)
        seen_ids.add(str(step["id"]))
        steps.append(step)
    return tuple(steps)


def normalize_and_validate_plan(
    raw: object,
) -> tuple[PlanPayload | None, str | None]:
    """Validate raw plan fields and return normalized payload or reason.

    Unknown extra fields are ignored at both the top level and inside steps.
    Raw over-limit values fail instead of being truncated.
    """
    if not isinstance(raw, dict):
        return None, "invalid_input"
    try:
        title = _validate_plan_title(raw.get("title"))
        summary = _validate_plan_summary(raw.get("summary"))
        steps = _validate_steps(raw.get("steps"))
    except _PlanValidationError as failure:
        return None, failure.reason
    return (
        PlanPayload(title=title, summary=summary, steps=steps),
        None,
    )


def sanitize_plan_payload(
    raw: object,
    sanitizer: ActivitySanitizer,
) -> dict[str, object] | None:
    """Return sanitized, decoded, and post-sanitization-bounded plan fields.

    Invalid raw internal events (including unpaired surrogates) return ``None``
    and are ignored safely. Known-secret redaction and known-path replacement
    happen first, then common HTML entities are decoded to plain characters, the
    sanitizer is re-applied to the decoded text so entity-encoded secrets/paths
    cannot bypass redaction, and finally each field is bounded with the
    truncation marker counting inside its limit. Required fields that become
    empty after decoding (for example an entity-only title) make the whole
    payload invalid and are ignored instead of storing blank text.
    """
    payload, reason = normalize_and_validate_plan(raw)
    if reason is not None or payload is None:
        return None
    title = finalize_model_plain_text(
        payload.title,
        sanitizer,
        PLAN_TITLE_MAX_CHARS,
    )
    summary = finalize_model_plain_text(
        payload.summary,
        sanitizer,
        PLAN_SUMMARY_MAX_CHARS,
    )
    if not title or not summary:
        return None
    steps: list[dict[str, object]] = []
    for step in payload.steps:
        step_title = finalize_model_plain_text(
            str(step.get("title", "")),
            sanitizer,
            PLAN_STEP_TITLE_MAX_CHARS,
        )
        if not step_title:
            return None
        raw_detail = step.get("detail")
        detail: str | None = None
        if isinstance(raw_detail, str):
            cleaned_detail = finalize_model_plain_text(
                raw_detail,
                sanitizer,
                PLAN_STEP_DETAIL_MAX_CHARS,
            )
            if cleaned_detail:
                detail = cleaned_detail
        steps.append(
            {
                "id": step.get("id"),
                "title": step_title,
                "detail": detail,
            },
        )
    return {"title": title, "summary": summary, "steps": steps}
