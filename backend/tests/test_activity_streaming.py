"""Unit tests for activity sanitization and Harness activity extraction."""

import contextlib
import json
import random
import time
import uuid
from pathlib import Path
from typing import Any, cast

from pytest import MonkeyPatch

from atoms_backend.services.activity_sanitize import (
    MAX_ARGUMENTS_CHARS,
    MAX_CALL_ID_CHARS,
    MAX_SUMMARY_CHARS,
    MAX_THINKING_FRAME_CHARS,
    MAX_TOOL_NAME_CHARS,
    REDACTED,
    TRUNCATION_MARKER,
    ActivitySanitizer,
    build_path_rules,
    clean_secrets,
    normalize_paths,
    redact_text,
    split_text_frames,
    truncate_with_marker,
)
from atoms_backend.services.engine import EngineToolResult, WorkerTurnEngine
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.turn_coordinator import ActiveTurn, TurnCoordinator
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import settings
from atoms_backend.worker.harness_child import (
    HarnessActivityMapper,
    extract_delta_texts,
)
from atoms_backend.worker.supervisor import TurnSupervisor


def _reasoning_payload(
    *,
    step: object = 1,
    stream: list[object],
    message: dict[str, object] | None = None,
) -> dict[str, Any]:
    """Build an assistant/message session.event payload with a stream."""
    data: dict[str, object] = {
        "turn": 1,
        "step": step,
        "usage": {"input_tokens": 1},
        "stream": stream,
    }
    if message is not None:
        data["message"] = message
    return {
        "sessionId": "sess-1",
        "event": {"type": "assistant/message", "data": data},
    }


def _tool_call_payload(
    *,
    step: object = 1,
    call_id: object = "toolu_probe_1",
    name: object = "read",
    arguments: object = '{"file_path": "requirements.md"}',
) -> dict[str, Any]:
    """Build a tool/call session.event payload."""
    return {
        "sessionId": "sess-1",
        "event": {
            "type": "tool/call",
            "data": {
                "turn": 1,
                "step": step,
                "callId": call_id,
                "name": name,
                "arguments": arguments,
            },
        },
    }


def _tool_result_payload(
    *,
    step: object = 1,
    message: dict[str, object],
    error: object = None,
    meta: object = None,
) -> dict[str, Any]:
    """Build a tool/result session.event payload."""
    data: dict[str, object] = {
        "turn": 1,
        "step": step,
        "message": message,
    }
    if error is not None:
        data["error"] = error
    if meta is not None:
        data["meta"] = meta
    return {
        "sessionId": "sess-1",
        "event": {"type": "tool/result", "data": data},
    }


class _RecordingScope:
    """Locked scope double exposing the coordinator scope API."""

    def __init__(self, hub: "_RecordingHub", session_id: str) -> None:
        self._hub = hub
        self._session_id = session_id

    async def broadcast(self, frame: dict[str, Any]) -> None:
        """Record one broadcast frame."""
        self._hub.frames.append((self._session_id, frame))

    async def publish_progress(self, frame: dict[str, Any]) -> None:
        """Record a progress frame."""
        await self.broadcast(frame)

    async def finalize_progress(self, frame: dict[str, Any]) -> None:
        """Record a final progress frame."""
        await self.broadcast(frame)

    def clear_progress(self) -> None:
        """No-op progress cleanup."""

    def clear_activity(self) -> None:
        """No-op activity cleanup."""

    def clear_active_turn(self) -> None:
        """No-op active turn cleanup."""

    def set_activity(self, _snapshot: dict[str, Any]) -> None:
        """Ignore activity snapshot updates."""

    def begin_turn(self, _turn_id: str) -> None:
        """Ignore active turn begin."""


class _RecordingHub:
    """Minimal hub double recording coordinator broadcasts in order."""

    def __init__(self) -> None:
        self.frames: list[tuple[str, dict[str, Any]]] = []

    async def broadcast(self, session_id: str, frame: dict[str, Any]) -> None:
        """Record one broadcast frame."""
        self.frames.append((session_id, frame))

    @contextlib.asynccontextmanager
    async def locked(self, session_id: str) -> Any:
        """Yield a scope exposing the coordinator locked-session API."""
        yield _RecordingScope(self, session_id)


def test_redaction_patterns_and_idempotence() -> None:
    """Known secrets and credential patterns are redacted idempotently."""
    secret = "gateway-secret-token"  # noqa: S105
    raw = "\n".join(
        (
            f"token={secret}",
            "Authorization: Bearer abc.def-123",
            "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
            "api_key=sk-abcdef1234567890",
            "ATOMS_BACKEND_DEEPSEEK_API_KEY=sk-live-secret123456",
            "REDIS_PASSWORD=hunter2",
            "x-internal-token: hidden-internal",
            '{"api_key": "quoted-secret"}',
        ),
    )
    redacted = redact_text(raw, clean_secrets((secret, "")))
    for leaked in (
        secret,
        "abc.def-123",
        "eyJhbGciOiJIUzI1NiJ9",
        "sk-abcdef1234567890",
        "sk-live-secret123456",
        "hunter2",
        "hidden-internal",
        "quoted-secret",
    ):
        assert leaked not in redacted
    assert redacted.count(REDACTED) >= 7
    assert redact_text(redacted, (secret,)) == redacted
    # Benign identifiers that merely contain "key" are left alone.
    assert redact_text("monkey=banana key=value") == "monkey=banana key=value"


def test_redaction_authorization_quotes_digest_and_escaped_values() -> None:
    """Quote-aware Authorization and escaped credential values stay redacted."""
    cases: list[tuple[str, tuple[str, ...]]] = [
        (
            '"Authorization": "Basic dXNlcjpwYXNz"',
            ("dXNlcjpwYXNz", "Basic"),
        ),
        (
            "'Authorization': 'Token abcdef123'",
            ("abcdef123", "Token"),
        ),
        (
            'Authorization: Digest username="Mufasa", response="deadbeef"',
            ("Mufasa", "deadbeef"),
        ),
        (
            'Authorization: Digest username="Mufasa", response="deadbeef", qop=auth',
            ("Mufasa", "deadbeef"),
        ),
        (
            (
                '{"Authorization": "Digest username=\\"Mufasa\\", '
                'response=\\"deadbeef\\""}'
            ),
            ("Mufasa", "deadbeef"),
        ),
        (
            "Authorization: CustomScheme opaque-secret-123",
            ("opaque-secret-123",),
        ),
        (
            "Authorization: AWS4-HMAC-SHA256 Credential=AKIA123, Signature=deadbeef",
            ("AKIA123", "deadbeef"),
        ),
        (
            'Authorization: Digest\n  username="Mufasa", response="deadbeef"',
            ("Mufasa", "deadbeef"),
        ),
        (
            "Authorization:\n  Basic dXNlcjpwYXNz",
            ("dXNlcjpwYXNz",),
        ),
        (
            "Authorization: Bearer\n  eyJhbGciOiJIUzI1NiJ9.sig",
            ("eyJhbGciOiJIUzI1NiJ9.sig",),
        ),
        (
            '{"password": "abc\\"def"}',
            ("abc", "def"),
        ),
        (
            "{'secret': 'abc\\'def'}",
            ("abc", "def"),
        ),
        (
            '{"x-api-key": "abc\\\\def", "next": "keep"}',
            ("abc", "def"),
        ),
        (
            '{"password"\n:\n"abc\\"def"}',
            ("abc", "def"),
        ),
        (
            "password=abc\\\\def",
            ("abc", "def"),
        ),
    ]
    for raw, leaked_values in cases:
        redacted = redact_text(raw)
        for leaked in leaked_values:
            assert leaked not in redacted, f"{leaked!r} leaked in {redacted!r}"
        assert REDACTED in redacted
        assert redact_text(redacted) == redacted
    assert redact_text('{"Authorization": "Basic abc", "x": 1}') == (
        '{"Authorization": "[redacted]", "x": 1}'
    )
    assert redact_text('{"password": "abc\\"def", "x": 1}') == (
        '{"password": "[redacted]", "x": 1}'
    )
    assert redact_text("monkey=banana key=value basic example") == (
        "monkey=banana key=value basic example"
    )


def test_tool_summary_redacts_line_wrapped_credentials_before_collapse() -> None:
    """Line-wrapped credentials cannot survive summary whitespace collapse."""
    sanitizer = ActivitySanitizer()
    cases = [
        ("Bearer\nabcdef123", "abcdef123"),
        (
            "Authorization: Bearer\n  eyJhbGciOiJIUzI1NiJ9.sig",
            "eyJhbGciOiJIUzI1NiJ9.sig",
        ),
        ("Authorization: Basic\n  dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("Authorization: Token\n\tabcdef123", "abcdef123"),
        ("password\n=abc123", "abc123"),
        ("api_key=\n  secret123", "secret123"),
        (
            'Authorization:\n  Digest username="Mufasa", response="deadbeef"',
            "deadbeef",
        ),
        ('{"password":\n  "abc\\"def"}', "def"),
    ]
    for raw, leaked in cases:
        summary = sanitizer.tool_summary(raw)
        assert leaked not in summary, f"{leaked!r} leaked in {summary!r}"
        assert REDACTED in summary
        assert "\n" not in summary
        assert "\t" not in summary
        assert sanitizer.tool_summary(summary) == summary
    assert (
        sanitizer.tool_arguments(
            "Authorization: Bearer\n  eyJhbGciOiJIUzI1NiJ9.sig",
        )
        == "Authorization: [redacted]"
    )


def test_redaction_folded_authorization_continuations() -> None:
    """Folded Authorization headers are redacted after scheme and parameters."""
    sanitizer = ActivitySanitizer()
    folded_cases: list[tuple[str, tuple[str, ...]]] = [
        (
            'Authorization: Digest username="Mufasa",\n  response="deadbeef"',
            ("Mufasa", "deadbeef"),
        ),
        (
            (
                "Authorization: AWS4-HMAC-SHA256 Credential=AKIA123,\n"
                '  Signature="deadbeef"'
            ),
            ("AKIA123", "deadbeef"),
        ),
        (
            'Proxy-Authorization: Digest username="Mufasa",\n\tresponse="deadbeef"',
            ("Mufasa", "deadbeef"),
        ),
        (
            "Authorization: Bearer eyJ\n  part2\n  part3",
            ("part2", "part3"),
        ),
        (
            'Authorization: Digest\n  username="Mufasa",\n  response="deadbeef"',
            ("Mufasa", "deadbeef"),
        ),
    ]
    for raw, leaked_values in folded_cases:
        outputs = [
            redact_text(raw),
            sanitizer.tool_arguments(raw),
            sanitizer.tool_summary(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            for leaked in leaked_values:
                assert leaked not in output, f"{leaked!r} leaked in {output!r}"
            assert output.startswith(
                ("Authorization: [redacted]", "Proxy-Authorization: [redacted]")
            )
            assert redact_text(output) == output

    with_diagnostic = (
        'Authorization: Digest username="Mufasa",\n'
        '  response="deadbeef"\n'
        "important diagnostic"
    )
    assert sanitizer.tool_arguments(with_diagnostic) == (
        "Authorization: [redacted]\nimportant diagnostic"
    )
    assert sanitizer.thinking_frames(with_diagnostic) == [
        "Authorization: [redacted]\nimportant diagnostic",
    ]
    assert sanitizer.tool_summary(with_diagnostic) == (
        "Authorization: [redacted] important diagnostic"
    )


def test_redaction_line_wrapped_tokens_and_assignments() -> None:
    """Wrapped Bearer/sk-/credential values are redacted in all output paths."""
    sanitizer = ActivitySanitizer()
    cases: list[tuple[str, tuple[str, ...], str]] = [
        (
            "Bearer eyJpart1\n  eyJpart2",
            ("eyJpart1", "eyJpart2"),
            "Bearer [redacted]",
        ),
        (
            "Bearer eyJpart1\\n  eyJpart2",
            ("eyJpart1", "eyJpart2"),
            "Bearer [redacted]",
        ),
        (
            "sk-abcdefghij\n  klmnopqrst",
            ("abcdefghij", "klmnopqrst"),
            "[redacted]",
        ),
        (
            "password=supersec\n  retvalue",
            ("supersec", "retvalue"),
            "password=[redacted]",
        ),
        (
            "password=supersec\\n  retvalue",
            ("supersec", "retvalue"),
            "password=[redacted]",
        ),
        (
            "api_key=secretprefix\n  secrettail",
            ("secretprefix", "secrettail"),
            "api_key=[redacted]",
        ),
        (
            "token=abc123\n  def456",
            ("abc123", "def456"),
            "token=[redacted]",
        ),
    ]
    for raw, leaked_values, expected in cases:
        outputs = [
            redact_text(raw),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            assert output == expected
            for leaked in leaked_values:
                assert leaked not in output
            assert redact_text(output) == output


def test_redaction_json_authorization_non_string_values() -> None:
    """Non-string JSON Authorization values stay valid and keep later fields."""
    cases: list[tuple[str, dict[str, object]]] = [
        (
            '{"Authorization": null, "after": 1}',
            {"Authorization": "[redacted]", "after": 1},
        ),
        (
            '{"Authorization": {"scheme": "bearer"}, "after": 1}',
            {"Authorization": "[redacted]", "after": 1},
        ),
        (
            '{"Authorization": {"nested": {"a": 1}}, "after": 1}',
            {"Authorization": "[redacted]", "after": 1},
        ),
        (
            '{"Authorization": [1, 2], "after": 1}',
            {"Authorization": "[redacted]", "after": 1},
        ),
        (
            '{"Authorization": 123, "after": 1}',
            {"Authorization": "[redacted]", "after": 1},
        ),
        (
            '{"Authorization": true, "after": 1}',
            {"Authorization": "[redacted]", "after": 1},
        ),
        (
            '{"Proxy-Authorization": null, "after": 1}',
            {"Proxy-Authorization": "[redacted]", "after": 1},
        ),
        (
            '{"Authorization": "Basic dXNlcjpwYXNz", "x": 1}',
            {"Authorization": "[redacted]", "x": 1},
        ),
    ]
    for raw, expected in cases:
        output = redact_text(raw)
        assert json.loads(output) == expected
        assert redact_text(output) == output
        assert "null" not in output
        assert "bearer" not in output
        assert "scheme" not in output


def test_tool_summary_preserves_diagnostics_after_redacted_headers() -> None:
    """Line-aware raw redaction keeps diagnostics after an unquoted header."""
    sanitizer = ActivitySanitizer()
    raw = (
        "tool output line 1\n"
        "Authorization: Bearer secret123\n"
        "line3 important result\n"
        "line4"
    )
    first = sanitizer.tool_summary(raw)
    assert first == (
        "tool output line 1 Authorization: [redacted] line3 important result line4"
    )
    assert sanitizer.tool_summary(first) == first
    assert sanitizer.tool_summary("Authorization: Bearer abc same-line tail") == (
        "Authorization: [redacted]"
    )
    multiline = 'password="secret\n  two words"\nAuthorization: Bearer abc\ndiag'
    assert sanitizer.tool_summary(multiline) == (
        'password="[redacted]" Authorization: [redacted] diag'
    )
    assert sanitizer.tool_summary(sanitizer.tool_summary(multiline)) == (
        sanitizer.tool_summary(multiline)
    )


def test_redaction_multiline_quoted_values() -> None:
    """Quoted credential and Authorization values wrapping real newlines redact."""
    sanitizer = ActivitySanitizer()
    cases: list[tuple[str, tuple[str, ...], str]] = [
        (
            'password="secret\n  two words"',
            ("secret", "two words"),
            'password="[redacted]"',
        ),
        (
            'password="alpha,beta\n  gamma"',
            ("alpha", "beta", "gamma"),
            'password="[redacted]"',
        ),
        (
            'password="café naïve\n  two words"',
            ("café", "naïve", "two words"),
            'password="[redacted]"',
        ),
        (
            "password='single \"quoted\"\n  café, tail'",
            ("single", "quoted", "café", "tail"),
            "password='[redacted]'",
        ),
        (
            'password="escaped \\"quote\\"\n  tail\\\\value"',
            ("escaped", "quote", "tail", "value"),
            'password="[redacted]"',
        ),
        (
            '"Authorization": "Basic dXNlcjpwYXNz\n  dGFpbA=="',
            ("dXNlcjpwYXNz", "dGFpbA=="),
            '"Authorization": "[redacted]"',
        ),
        (
            (
                '"Authorization": "Digest username=\\"Mufasa\\",\n'
                '  response=\\"deadbeef\\""'
            ),
            ("Mufasa", "deadbeef"),
            '"Authorization": "[redacted]"',
        ),
        (
            "'Authorization': 'Digest username=\"Mufasa\",\n  response=\"deadbeef\"'",
            ("Mufasa", "deadbeef"),
            "'Authorization': '[redacted]'",
        ),
        (
            'password="abc def"',
            ("abc", "def"),
            'password="[redacted]"',
        ),
    ]
    for raw, leaked_values, expected in cases:
        outputs = [
            redact_text(raw),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            assert output == expected
            for leaked in leaked_values:
                assert leaked not in output
            assert redact_text(output) == output
            assert sanitizer.tool_summary(output) == output


def test_json_string_credential_values_preserve_json_validity() -> None:
    """Credential assignments/headers inside JSON strings stay valid JSON."""
    cases: list[tuple[str, dict[str, object], tuple[str, ...]]] = [
        (
            '{"command": "password=json-secret-xyz"}',
            {"command": "password=[redacted]"},
            ("json-secret-xyz",),
        ),
        (
            '{"command": "password=json-secret-xyz", "timeout": 60}',
            {"command": "password=[redacted]", "timeout": 60},
            ("json-secret-xyz",),
        ),
        (
            '{"env": "API_KEY=json-key-secret-xyz"}',
            {"env": "API_KEY=[redacted]"},
            ("json-key-secret-xyz",),
        ),
        (
            (
                '{"command": "curl -H \'Authorization: Bearer '
                'json-bearer-secret-xyz\' https://example.com", "timeout": 60}'
            ),
            {
                "command": "curl -H 'Authorization: [redacted]",
                "timeout": 60,
            },
            ("json-bearer-secret-xyz",),
        ),
    ]
    sanitizer = ActivitySanitizer()
    for raw, expected, leaked_values in cases:
        outputs = [
            redact_text(raw),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            assert json.loads(output) == expected
            for leaked in leaked_values:
                assert leaked not in output
            assert redact_text(output) == output


def test_known_secret_literals_in_json_object_keys() -> None:
    """Known secret literals in valid-JSON object keys are redacted."""
    secrets = ("KNOWN-SECRET-XYZ", "KNOWN-SECRET-XYZ-EXTRA")
    sanitizer = ActivitySanitizer(secrets=secrets)
    cases: list[tuple[str, object]] = [
        (
            '{"KNOWN-SECRET-XYZ": "value", "after": 1}',
            {"[redacted]": "value", "after": 1},
        ),
        (
            '{"nested":{"KNOWN-SECRET-XYZ":"x"},"after":1}',
            {"nested": {"[redacted]": "x"}, "after": 1},
        ),
        (
            '[{"KNOWN-SECRET-XYZ":"x"}]',
            [{"[redacted]": "x"}],
        ),
        (
            '{"\\u004bNOWN-SECRET-XYZ": "value", "after": 1}',
            {"[redacted]": "value", "after": 1},
        ),
        (
            '{"KNOWN-SECRET-XYZ-EXTRA": "value"}',
            {"[redacted]": "value"},
        ),
        (
            '{"KNOWN-SECRET-XYZ-a":"1","KNOWN-SECRET-XYZ-EXTRA":"2"}',
            {"[redacted]-a": "1", "[redacted]": "2"},
        ),
        (
            '{"KNOWN-SECRET-XYZ_password": "leak"}',
            {"[redacted]_password": "[redacted]"},
        ),
        (
            '{"KNOWN-SECRET-XYZ": "KNOWN-SECRET-XYZ-EXTRA"}',
            {"[redacted]": "[redacted]"},
        ),
        (
            '{"KNOWN-SECRET-XYZ": {"inner": "KNOWN-SECRET-XYZ"}}',
            {"[redacted]": {"inner": "[redacted]"}},
        ),
        (
            '{"\\u006bey": "keep", "\\u004bNOWN-SECRET-XYZ": "value"}',
            {"key": "keep", "[redacted]": "value"},
        ),
    ]
    for raw, expected in cases:
        outputs = [
            redact_text(raw, secrets),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            assert "KNOWN-SECRET" not in output
            assert json.loads(output) == expected
            assert redact_text(output, secrets) == output
        assert sanitizer.tool_summary(sanitizer.tool_summary(raw)) == (
            sanitizer.tool_summary(raw)
        )
        assert sanitizer.tool_arguments(sanitizer.tool_arguments(raw)) == (
            sanitizer.tool_arguments(raw)
        )
        joined = "".join(sanitizer.thinking_frames(raw))
        assert "".join(sanitizer.thinking_frames(joined)) == joined
    mixed_escaped = '{"\\u006bey": "keep", "\\u004bNOWN-SECRET-XYZ": "value"}'
    assert '"\\u006bey"' in redact_text(mixed_escaped, secrets)


def test_overlapping_known_secret_sensitive_json_keys() -> None:
    """Configured secrets overlapping sensitive key names still redact values."""
    cases: list[tuple[tuple[str, ...], str, tuple[str, ...], dict[str, str]]] = [
        (
            ("password",),
            json.dumps({"password": "hunter2"}),
            ("hunter2",),
            {"[redacted]": "[redacted]"},
        ),
        (
            ("password",),
            json.dumps({"db_password": "hunter2"}),
            ("hunter2",),
            {"db_[redacted]": "[redacted]"},
        ),
        (
            ("key",),
            json.dumps({"api_key": "hunter2"}),
            ("hunter2",),
            {"api_[redacted]": "[redacted]"},
        ),
        (
            ("token",),
            json.dumps({"auth_token": "hunter2"}),
            ("hunter2",),
            {"auth_[redacted]": "[redacted]"},
        ),
        (
            ("Authorization",),
            json.dumps({"Authorization": "Basic dXNlcjpwYXNz"}),
            ("Basic", "dXNlcjpwYXNz"),
            {"[redacted]": "[redacted]"},
        ),
        (
            ("Authorization",),
            json.dumps(
                {
                    "Authorization": ('Digest username="u", response="deadbeef"'),
                },
            ),
            ("Digest", "username", "deadbeef"),
            {"[redacted]": "[redacted]"},
        ),
    ]
    for secret_values, raw, leaked_values, expected in cases:
        sanitizer = ActivitySanitizer(secrets=secret_values)
        outputs = [
            redact_text(raw, secret_values),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            for leaked in (*secret_values, *leaked_values):
                assert leaked not in output
            assert json.loads(output) == expected
            assert redact_text(output, secret_values) == output
        assert sanitizer.tool_summary(sanitizer.tool_summary(raw)) == (
            sanitizer.tool_summary(raw)
        )
        assert sanitizer.tool_arguments(sanitizer.tool_arguments(raw)) == (
            sanitizer.tool_arguments(raw)
        )
        joined = "".join(sanitizer.thinking_frames(raw))
        assert "".join(sanitizer.thinking_frames(joined)) == joined


def test_known_secret_literal_in_json_key_child_mapper(tmp_path: Path) -> None:
    """Child Harness mapper redacts a known secret used as a JSON object key."""
    known_marker = "KNOWN-CHILD-SECRET-XYZ"
    session_id = str(uuid.uuid4())
    mapper = HarnessActivityMapper(
        workspace_path=tmp_path / "data" / "workspaces" / session_id,
        session_id=session_id,
        secrets=(known_marker,),
    )
    summaries: list[tuple[str, object]] = [
        (
            json.dumps(
                {known_marker: "value", "nested": {known_marker: "x"}, "after": 1}
            ),
            {"[redacted]": "value", "nested": {"[redacted]": "x"}, "after": 1},
        ),
        (
            '{"\\u004bNOWN-CHILD-SECRET-XYZ": "value", "after": 1}',
            {"[redacted]": "value", "after": 1},
        ),
    ]
    for raw_summary, expected in summaries:
        payload = _tool_result_payload(
            message={
                "role": "tool",
                "toolCallId": "toolu_json_key",
                "content": [{"type": "text", "text": raw_summary}],
                "isError": False,
            },
        )
        lines = mapper.lines_for("session.event", payload)
        assert len(lines) == 1
        assert lines[0]["type"] == "tool_result"
        summary = cast(str, lines[0]["summary"])
        assert known_marker not in summary
        assert json.loads(summary) == expected


def test_overlapping_known_secret_sensitive_json_key_child_mapper(
    tmp_path: Path,
) -> None:
    """Child mapper redacts sensitive values when secrets overlap key names."""
    session_id = str(uuid.uuid4())
    cases: list[tuple[tuple[str, ...], dict[str, str], tuple[str, ...], object]] = [
        (
            ("password",),
            {"password": "hunter2"},
            ("hunter2",),
            {"[redacted]": "[redacted]"},
        ),
        (
            ("password",),
            {"db_password": "hunter2"},
            ("hunter2",),
            {"db_[redacted]": "[redacted]"},
        ),
        (
            ("key",),
            {"api_key": "hunter2"},
            ("hunter2",),
            {"api_[redacted]": "[redacted]"},
        ),
        (
            ("token",),
            {"auth_token": "hunter2"},
            ("hunter2",),
            {"auth_[redacted]": "[redacted]"},
        ),
        (
            ("Authorization",),
            {"Authorization": "Basic dXNlcjpwYXNz"},
            ("Basic", "dXNlcjpwYXNz"),
            {"[redacted]": "[redacted]"},
        ),
        (
            ("Authorization",),
            {
                "Authorization": ('Digest username="u", response="deadbeef"'),
            },
            ("Digest", "username", "deadbeef"),
            {"[redacted]": "[redacted]"},
        ),
    ]
    for secret_values, document, leaked_values, expected in cases:
        mapper = HarnessActivityMapper(
            workspace_path=tmp_path / "data" / "workspaces" / session_id,
            session_id=session_id,
            secrets=secret_values,
        )
        payload = _tool_result_payload(
            message={
                "role": "tool",
                "toolCallId": "toolu_overlap",
                "content": [
                    {"type": "text", "text": json.dumps(document)},
                ],
                "isError": False,
            },
        )
        lines = mapper.lines_for("session.event", payload)
        assert len(lines) == 1
        assert lines[0]["type"] == "tool_result"
        summary = cast(str, lines[0]["summary"])
        for leaked in (*secret_values, *leaked_values):
            assert leaked not in summary
        assert json.loads(summary) == expected


def test_redaction_embedded_quotes_in_unquoted_values() -> None:
    """Embedded quotes/apostrophes/escapes in unquoted values are redacted whole."""
    sanitizer = ActivitySanitizer()
    cases = [
        ("password=abc'defS3CR3T", "password=[redacted]"),
        ('password=abc"defS3CR3T', "password=[redacted]"),
        ('password=abc\\"defS3CR3T', "password=[redacted]"),
        ("API_KEY=abc'defS3CR3T", "API_KEY=[redacted]"),
        ("password=abc\\'defS3CR3T", "password=[redacted]"),
    ]
    for raw, expected in cases:
        outputs = [
            redact_text(raw),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            assert output == expected
            assert "S3CR3T" not in output
            assert redact_text(output) == output

    json_cases = [
        (
            '{"command": "password=abc\\"S3CR3T"}',
            {"command": "password=[redacted]"},
        ),
        (
            '{"command": "password=abc\'defS3CR3T"}',
            {"command": "password=[redacted]"},
        ),
        (
            '{"env": "API_KEY=abc\\"defS3CR3T", "timeout": 5}',
            {"env": "API_KEY=[redacted]", "timeout": 5},
        ),
    ]
    for json_raw, json_expected in json_cases:
        outputs = [
            redact_text(json_raw),
            sanitizer.tool_summary(json_raw),
            sanitizer.tool_arguments(json_raw),
            "".join(sanitizer.thinking_frames(json_raw)),
        ]
        for output in outputs:
            assert json.loads(output) == json_expected
            assert "S3CR3T" not in output
            assert redact_text(output) == output


def test_redaction_qualified_credential_chains() -> None:
    """Credential attributes after mixed qualifiers are redacted."""
    sanitizer = ActivitySanitizer()
    cases = [
        (
            'config["db"].password="S3CR3T"',
            'config["db"].password="[redacted]"',
        ),
        ('arr[0].password="S3CR3T"', 'arr[0].password="[redacted]"'),
        ('foo().password="S3CR3T"', 'foo().password="[redacted]"'),
        ('config["db"].apiKey="S3CR3T"', 'config["db"].apiKey="[redacted]"'),
        (
            'mod["a"].b["password"]="S3CR3T"',
            'mod["a"].b["password"]="[redacted]"',
        ),
        (".password=S3CR3T", ".password=[redacted]"),
        ('x."password"=S3CR3T', 'x."password"=[redacted]'),
        ("---password=S3CR3T", "---password=[redacted]"),
        ('config["db"].password=S3CR3T', 'config["db"].password=[redacted]'),
        ("foo().apiKey=S3CR3T", "foo().apiKey=[redacted]"),
        (
            'foo()[0]["password"]="S3CR3T"',
            'foo()[0]["password"]="[redacted]"',
        ),
        (
            'config ["db"]["password"] = "S3CR3T"',
            'config ["db"]["password"] = "[redacted]"',
        ),
        ("secrets [password]=S3CR3T", "secrets [password]=[redacted]"),
        (
            'x ["a"] ["password"] = "S3CR3T"',
            'x ["a"] ["password"] = "[redacted]"',
        ),
        ("a..password=S3CR3T", "a..password=[redacted]"),
        ("a...password=S3CR3T", "a...password=[redacted]"),
    ]
    for raw, expected in cases:
        outputs = [
            redact_text(raw),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            assert output == expected
            assert "S3CR3T" not in output
            assert redact_text(output) == output

    expressions = [
        ('config["db"].password="S3CR3T"', 'config["db"].password="[redacted]"'),
        ("arr[0].password=S3CR3T", "arr[0].password=[redacted]"),
        ("foo().password=S3CR3T", "foo().password=[redacted]"),
        ('mod["a"].b["apiKey"]=S3CR3T', 'mod["a"].b["apiKey"]=[redacted]'),
        ('x."password"=S3CR3T', 'x."password"=[redacted]'),
        ("---password=S3CR3T", "---password=[redacted]"),
        (
            'config ["db"]["password"] = "S3CR3T"',
            'config ["db"]["password"] = "[redacted]"',
        ),
        ("secrets [password]=S3CR3T", "secrets [password]=[redacted]"),
        ("a..password=S3CR3T", "a..password=[redacted]"),
        ("a...password=S3CR3T", "a...password=[redacted]"),
    ]
    for expression, expected_command in expressions:
        raw = json.dumps({"command": expression, "after": 1})
        outputs = [
            redact_text(raw),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            parsed = json.loads(output)
            assert parsed == {"command": expected_command, "after": 1}
            assert "S3CR3T" not in output
            assert redact_text(output) == output


def test_quoted_key_authorization_unquoted_digest_and_idempotence() -> None:
    """Quoted-key Authorization unquoted values consume EOL and stay idempotent."""
    sanitizer = ActivitySanitizer()
    cases = [
        (
            '"Authorization": Digest username="u", response="S3CR3T"',
            '"Authorization": [redacted]',
        ),
        (
            '\'Authorization\': Digest username="u", response="S3CR3T"',
            "'Authorization': [redacted]",
        ),
        (
            '"Proxy-Authorization": Digest username="u", response="S3CR3T"',
            '"Proxy-Authorization": [redacted]',
        ),
        ('"Authorization": Basic S3CR3T', '"Authorization": [redacted]'),
    ]
    for raw, expected in cases:
        outputs = [
            redact_text(raw),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            assert output == expected
            assert "S3CR3T" not in output
            assert redact_text(output) == output
            assert sanitizer.tool_summary(output) == output
            assert sanitizer.tool_arguments(output) == output
            assert "".join(sanitizer.thinking_frames(output)) == output

    trailing = '"Authorization": [redacted] line3 diagnostic'
    for output in (
        redact_text(trailing),
        sanitizer.tool_summary(trailing),
        sanitizer.tool_arguments(trailing),
        "".join(sanitizer.thinking_frames(trailing)),
    ):
        assert output == trailing
        assert redact_text(output) == output
        assert sanitizer.tool_summary(output) == output

    folded = '"Authorization": Digest username="u",\n  response="S3CR3T"\ndiag kept'
    outputs = [
        redact_text(folded),
        sanitizer.tool_summary(folded),
        sanitizer.tool_arguments(folded),
        "".join(sanitizer.thinking_frames(folded)),
    ]
    raw_expected = '"Authorization": [redacted]\ndiag kept'
    summary_expected = '"Authorization": [redacted] diag kept'
    assert outputs[0] == raw_expected
    assert outputs[1] == summary_expected
    assert outputs[2] == raw_expected
    assert outputs[3] == raw_expected
    for output in outputs:
        assert "S3CR3T" not in output
        assert "diag kept" in output
        assert redact_text(output) == output
    assert sanitizer.tool_summary(outputs[0]) == summary_expected
    assert sanitizer.tool_summary(outputs[1]) == summary_expected
    assert sanitizer.tool_arguments(outputs[2]) == raw_expected
    json_wrapped = json.dumps(
        {"note": '"Authorization": Digest username="u", response="S3CR3T"'},
    )
    json_out = sanitizer.tool_arguments(json_wrapped)
    parsed_json = json.loads(json_out)
    assert "S3CR3T" not in json_out
    assert parsed_json["note"] == '"Authorization": [redacted]'


def _fuzz_json_key_document(
    rng: random.Random,
    known_value: str,
    pseudo_value: str,
) -> str:
    """Build one valid JSON document containing known secrets in object keys."""
    after = rng.randint(1, 9)
    if rng.random() < 0.5:
        escaped_known = "\\u004b" + known_value[1:]
        pseudo_token = json.dumps(f"password=abc'def{pseudo_value}")
        return (
            '{"'
            + escaped_known
            + '": '
            + pseudo_token
            + ', "nested": {"'
            + known_value
            + '": "x"}, "after": '
            + str(after)
            + "}"
        )
    return json.dumps(
        {
            known_value: f"password=abc'def{pseudo_value}",
            f"{known_value}_password": "value",
            "nested": {
                known_value: "x",
                "pad": f"password={pseudo_value}",
            },
            "after": after,
        },
        ensure_ascii=False,
    )


def test_redaction_deterministic_fuzz_no_secret_leaks() -> None:
    """Deterministic fuzz over credential/header/JSON shapes never leaks."""
    rng = random.Random(35)  # noqa: S311
    pseudo_value = "S3CR3T"
    known_value = "KNOWN-FUZZ-SECRET-9f7"
    sanitizer = ActivitySanitizer(secrets=(known_value,))
    plain_keys = [
        "password",
        "token",
        "api_key",
        "API_KEY",
        "accessToken",
        "clientSecret",
        "dbPassword",
        "secrets[password]",
        'secrets["password"]',
        'config["db"].password',
        "arr[0].password",
        "foo().password",
        'config["db"].apiKey',
        'mod["a"].b["password"]',
        ".password",
        'x."password"',
        "---password",
    ]
    separators = ["=", ":", " = ", " =", "\n= ", "\t: "]
    values = [
        f"abc'def{pseudo_value}",
        f'abc"def{pseudo_value}',
        f'abc\\"def{pseudo_value}',
        f"abc\\'def{pseudo_value}",
        f'"{pseudo_value} two words"',
        f"'{pseudo_value} alpha,beta café'",
        f'"{pseudo_value}\\n  wrapped tail"',
        f'"{pseudo_value}\n  real newline tail"',
    ]
    auth_shapes = [
        f"Authorization: Bearer {pseudo_value}",
        f"Authorization: Basic {pseudo_value}",
        f'Authorization: Digest username="u", response="{pseudo_value}"',
        (f'Proxy-Authorization: Digest username="u",\n  response="{pseudo_value}"'),
        f'"Authorization": "Basic {pseudo_value}"',
        f'"Authorization": Digest username="u", response="{pseudo_value}"',
        (f'\'Proxy-Authorization\': Digest username="u", response="{pseudo_value}"'),
        f'"Authorization": Basic {pseudo_value}',
    ]
    probes = 0
    for _ in range(300):
        mode = rng.randrange(4)
        if mode == 0:
            key = rng.choice(plain_keys)
            raw = (
                f"note {known_value} {key}{rng.choice(separators)}"
                f"{rng.choice(values)} tail"
            )
        elif mode == 1:
            raw = f"note {known_value} {rng.choice(auth_shapes)} tail"
        elif mode == 2:
            command = (
                rng.choice(auth_shapes)
                if rng.random() < 0.5
                else (
                    f"{rng.choice(plain_keys)}{rng.choice(separators)}"
                    f"{rng.choice(values)}"
                )
            )
            raw = json.dumps(
                {
                    "command": command,
                    "note": f"{known_value}",
                    "after": rng.randint(1, 9),
                },
            )
        else:
            raw = _fuzz_json_key_document(rng, known_value, pseudo_value)
        outputs = [
            redact_text(raw, sanitizer.secrets),
            sanitizer.tool_summary(raw),
            sanitizer.tool_arguments(raw),
            "".join(sanitizer.thinking_frames(raw)),
        ]
        for output in outputs:
            assert pseudo_value not in output, (raw, output)
            assert known_value not in output, (raw, output)
            assert redact_text(output, sanitizer.secrets) == output
        assert sanitizer.tool_summary(sanitizer.tool_summary(raw)) == (
            sanitizer.tool_summary(raw)
        )
        assert sanitizer.tool_arguments(sanitizer.tool_arguments(raw)) == (
            sanitizer.tool_arguments(raw)
        )
        joined = "".join(sanitizer.thinking_frames(raw))
        assert "".join(sanitizer.thinking_frames(joined)) == joined
        try:
            json.loads(raw)
        except ValueError:
            pass
        else:
            expected_after = json.loads(raw)["after"]
            for output in outputs:
                parsed = json.loads(output)
                assert parsed["after"] == expected_after
                if mode == 2:
                    assert parsed["note"] == "[redacted]"
        probes += 1
    assert probes == 300


def test_sanitizer_large_adversarial_inputs_complete_quickly() -> None:
    """Adversarial 200k-char inputs stay linear and complete quickly."""
    sanitizer = ActivitySanitizer()
    key_heavy = (
        "{" + ",".join(f'"KNOWN-SECRET-XYZ-{i}": {i}' for i in range(8000)) + "}"
    )
    plain_key_heavy = "{" + ",".join(f'"key_{i}": {i}' for i in range(12000)) + "}"
    inputs = [
        "a." * 100_000,
        "a.accessToken." * 14285,
        "self.config.value." * 11111,
        "A" * 200_000,
        "-" * 200_000,
        '\\"' * 100_000,
        'password="' * 20_000,
        "Authorization: Bearer abc\n" * 10_000,
        'config["db"].password="abc"; ' * 6000,
        "foo().password=abc; " * 9000,
        '{"command": "password=abc", "pad": "' + "P" * 190_000 + '"}',
        key_heavy,
        plain_key_heavy,
    ]
    key_sanitizer = ActivitySanitizer(secrets=("KNOWN-SECRET-XYZ",))
    started = time.perf_counter()
    for raw in inputs:
        assert isinstance(redact_text(raw), str)
        assert isinstance(sanitizer.tool_summary(raw), str)
        assert isinstance(sanitizer.tool_arguments(raw), str)
    for raw in (key_heavy, plain_key_heavy):
        for output in (
            redact_text(raw, ("KNOWN-SECRET-XYZ",)),
            key_sanitizer.tool_summary(raw),
            key_sanitizer.tool_arguments(raw),
        ):
            assert "KNOWN-SECRET-XYZ" not in output
    elapsed = time.perf_counter() - started
    assert elapsed < 5.0, f"sanitizer took {elapsed:.2f}s on adversarial inputs"
    dotted = "a." * 100_000
    assert redact_text(dotted) == dotted


async def _exercise_pipeline_json_key_redaction(
    mapper: HarnessActivityMapper,
    coordinator: TurnCoordinator,
    turn: ActiveTurn,
    sanitizer: ActivitySanitizer,
    hub: _RecordingHub,
) -> None:
    """Run a backend-secret JSON object key through the second pipeline pass."""
    json_raw_summary = '{"server-deepseek-value-xyz": "value", "after": 1}'
    json_payload = _tool_result_payload(
        message={
            "role": "tool",
            "toolCallId": "toolu_pipe_json",
            "content": [{"type": "text", "text": json_raw_summary}],
            "isError": False,
        },
    )
    json_lines = mapper.lines_for("session.event", json_payload)
    assert len(json_lines) == 1
    child_json_summary = cast(str, json_lines[0]["summary"])
    assert "server-deepseek-value-xyz" in child_json_summary
    normalized_json = TurnSupervisor._normalize_activity(  # noqa: SLF001
        "tool_result",
        json_lines[0],
    )
    assert normalized_json is not None
    json_event = WorkerTurnEngine._parse_line(  # noqa: SLF001
        json.dumps(normalized_json),
    )
    assert isinstance(json_event, EngineToolResult)
    await coordinator._handle_activity_event(  # noqa: SLF001
        turn,
        json_event,
        sanitizer,
    )
    assert len(hub.frames) == 2
    json_public = cast(str, hub.frames[1][1]["summary"])
    assert "server-deepseek-value-xyz" not in json_public
    assert json.loads(json_public) == {"[redacted]": "value", "after": 1}
    assert sanitizer.tool_summary(json_public) == json_public


async def test_activity_two_pass_child_supervisor_engine_coordinator_pipeline(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Child-sanitized summaries survive a second coordinator defense pass."""
    monkeypatch.setattr(settings, "deepseek_api_key", "server-deepseek-value-xyz")
    session_id = str(uuid.uuid4())
    mapper = HarnessActivityMapper(
        workspace_path=tmp_path / "data" / "workspaces" / session_id,
        session_id=session_id,
        secrets=("child-gateway-secret-xyz",),
    )
    raw_summary = (
        'password="secret\n  two words"\n'
        '"Authorization": "Basic dXNlcjpwYXNz\n  dGFpbA=="\n'
        "'Authorization': 'Digest username=\"Mufasa\",\n"
        '  response="deadbeef"\'\n'
        "Authorization: Bearer child-gateway-secret-xyz\n"
        "API_KEY=abc'defpipeS3CR3T\n"
        'config["db"].password="pipeQualifiedS3CR3T"\n'
        '"Authorization": Digest username="u", response="pipeDigestS3CR3T"\n'
        "diagnostic line kept\n"
        "server-deepseek-value-xyz\n"
    )
    payload = _tool_result_payload(
        message={
            "role": "tool",
            "toolCallId": "toolu_pipe",
            "content": [{"type": "text", "text": raw_summary}],
            "isError": False,
        },
    )
    lines = mapper.lines_for("session.event", payload)
    assert len(lines) == 1
    child_line = lines[0]
    assert child_line["type"] == "tool_result"
    child_summary = cast(str, child_line["summary"])
    assert 'password="[redacted]"' in child_summary
    assert '"Authorization": "[redacted]"' in child_summary
    assert "'Authorization': '[redacted]'" in child_summary
    assert '"Authorization": [redacted]' in child_summary
    assert "Authorization: [redacted]" in child_summary
    assert "API_KEY=[redacted]" in child_summary
    assert 'config["db"].password="[redacted]"' in child_summary
    assert "diagnostic line kept" in child_summary
    assert "server-deepseek-value-xyz" in child_summary
    for leaked in (
        "secret",
        "two words",
        "dXNlcjpwYXNz",
        "dGFpbA==",
        "Mufasa",
        "deadbeef",
        "child-gateway-secret-xyz",
        "pipeS3CR3T",
        "pipeQualifiedS3CR3T",
        "pipeDigestS3CR3T",
    ):
        assert leaked not in child_summary

    normalized = TurnSupervisor._normalize_activity(  # noqa: SLF001
        "tool_result",
        child_line,
    )
    assert normalized is not None
    assert normalized == child_line
    event = WorkerTurnEngine._parse_line(  # noqa: SLF001
        json.dumps(normalized),
    )
    assert isinstance(event, EngineToolResult)
    assert event.summary == child_summary

    hub = _RecordingHub()
    coordinator = TurnCoordinator(
        hub=cast(SessionHub, hub),
        workspace_service=WorkspaceService(data_dir=tmp_path / "data"),
        get_engine=cast(Any, lambda: None),
        get_session_factory=cast(Any, lambda: None),
    )
    turn = ActiveTurn(
        session_id=session_id,
        turn_id=str(uuid.uuid4()),
        prompt="pipeline",
        state="generating",
        kind="execution",
    )
    sanitizer = coordinator._activity_sanitizer(turn)  # noqa: SLF001
    await coordinator._handle_activity_event(  # noqa: SLF001
        turn,
        event,
        sanitizer,
    )
    assert len(hub.frames) == 1
    broadcast_session, frame = hub.frames[0]
    assert broadcast_session == session_id
    assert frame["type"] == "tool_result"
    public_summary = cast(str, frame["summary"])
    assert "diagnostic line kept" in public_summary
    assert "server-deepseek-value-xyz" not in public_summary
    for leaked in (
        "secret",
        "two words",
        "dXNlcjpwYXNz",
        "dGFpbA==",
        "Mufasa",
        "deadbeef",
        "child-gateway-secret-xyz",
        "pipeS3CR3T",
        "pipeQualifiedS3CR3T",
        "pipeDigestS3CR3T",
    ):
        assert leaked not in public_summary
    assert sanitizer.tool_summary(public_summary) == public_summary
    assert public_summary == sanitizer.tool_summary(child_summary)

    await _exercise_pipeline_json_key_redaction(
        mapper,
        coordinator,
        turn,
        sanitizer,
        hub,
    )


def test_redaction_camel_case_and_subscript_credential_names() -> None:
    """CamelCase and subscript credential assignments are redacted."""
    cases = [
        ("accessToken=abc123", "accessToken=[redacted]"),
        ("clientSecret: supersecret", "clientSecret: [redacted]"),
        ("dbPassword=abc123", "dbPassword=[redacted]"),
        (
            'secrets["password"] = "abc123"',
            'secrets["password"] = "[redacted]"',
        ),
        (
            "os.environ['API_KEY']='abc123'",
            "os.environ['API_KEY']='[redacted]'",
        ),
        (
            'config["db"]["password"] = "abc123"',
            'config["db"]["password"] = "[redacted]"',
        ),
        ("secrets[password] = 'abc123'", "secrets[password] = '[redacted]'"),
        ("--password=abc123", "--password=[redacted]"),
        ("--api-key=abc123", "--api-key=[redacted]"),
        ("db.password = 'abc123'", "db.password = '[redacted]'"),
    ]
    for raw, expected in cases:
        output = redact_text(raw)
        assert output == expected
        assert redact_text(output) == output
    # Pre-existing documented false-positive cost of the *_KEY pattern.
    assert redact_text('{"public-key": "abc"}') == '{"public-key": "[redacted]"}'


def test_truncation_bounds_markers_and_redaction_before_slicing() -> None:
    """Bounds include the marker and secrets are redacted before truncation."""
    secret = "supersecretvalue123"  # noqa: S105
    sanitizer = ActivitySanitizer(secrets=clean_secrets((secret,)))

    assert truncate_with_marker("x" * MAX_ARGUMENTS_CHARS, MAX_ARGUMENTS_CHARS) == (
        "x" * MAX_ARGUMENTS_CHARS
    )
    exact = truncate_with_marker(
        "x" * (MAX_ARGUMENTS_CHARS + 1),
        MAX_ARGUMENTS_CHARS,
    )
    assert len(exact) == MAX_ARGUMENTS_CHARS
    assert exact.endswith(TRUNCATION_MARKER)
    assert len(TRUNCATION_MARKER) == 12

    # The secret straddles the naive truncation boundary; redacting first must
    # remove it entirely before the prefix is sliced.
    raw_arguments = ("a" * 3970) + secret + ("b" * 100)
    arguments = sanitizer.tool_arguments(raw_arguments)
    assert len(arguments) == MAX_ARGUMENTS_CHARS
    assert arguments.endswith(TRUNCATION_MARKER)
    assert secret not in arguments
    assert REDACTED in arguments

    raw_summary = ("word " * 180) + secret + (" tail" * 100)
    summary = sanitizer.tool_summary(raw_summary)
    assert len(summary) <= MAX_SUMMARY_CHARS
    assert summary.endswith(TRUNCATION_MARKER)
    assert len(summary) == MAX_SUMMARY_CHARS
    assert secret not in summary
    assert "\n" not in summary
    assert "  " not in summary

    short_summary = sanitizer.tool_summary("  one\n   two\tthree  ")
    assert short_summary == "one two three"


def test_thinking_text_splits_without_dropping_and_bounds_identifiers() -> None:
    """Reasoning splits into non-empty bounded frames preserving all text."""
    secret = "thinking-secret-xyz"  # noqa: S105
    sanitizer = ActivitySanitizer(secrets=clean_secrets((secret,)))
    raw = ("R" * 5000) + secret + ("S" * 3500)
    frames = sanitizer.thinking_frames(raw)
    assert len(frames) >= 3
    assert all(0 < len(frame) <= MAX_THINKING_FRAME_CHARS for frame in frames)
    joined = "".join(frames)
    assert secret not in joined
    assert REDACTED in joined
    assert joined == ("R" * 5000) + REDACTED + ("S" * 3500)
    assert split_text_frames("") == []
    assert split_text_frames("abc", 2) == ["ab", "c"]

    long_call_id = "call-" + ("c" * (MAX_CALL_ID_CHARS + 20))
    bounded_call_id = sanitizer.call_id(long_call_id)
    assert len(bounded_call_id) == MAX_CALL_ID_CHARS
    assert bounded_call_id.endswith(TRUNCATION_MARKER)

    long_name = "tool-" + ("n" * (MAX_TOOL_NAME_CHARS + 20))
    bounded_name = sanitizer.tool_name(long_name)
    assert len(bounded_name) == MAX_TOOL_NAME_CHARS
    assert bounded_name.endswith(TRUNCATION_MARKER)


def test_path_normalization_strips_server_workspaces_and_data_paths(
    tmp_path: Path,
) -> None:
    """Server, data, and workspace prefixes become neutral placeholders."""
    workspace = "/opt/atoms-demo/data/workspaces/sess-1"
    rules = build_path_rules(
        workspace_path=workspace,
        session_id="sess-1",
    )
    assert rules == (
        (workspace, "workspaces/sess-1"),
        ("/opt/atoms-demo/data", "<data>"),
        ("/opt/atoms-demo", "<server>"),
    )
    text = (
        f"<path>{workspace}/app/src/main.tsx</path> "
        "/opt/atoms-demo/data/staging/sess-1/index.html "
        "/opt/atoms-demo/.env /opt/atoms-demo-other/x"
    )
    cleaned = normalize_paths(text, rules)
    assert "workspaces/sess-1/app/src/main.tsx" in cleaned
    assert "<data>/staging/sess-1/index.html" in cleaned
    assert "<server>/.env" in cleaned
    assert "/opt/atoms-demo/data" not in cleaned
    assert "/opt/atoms-demo/.env" not in cleaned
    assert "/opt/atoms-demo" not in cleaned.replace("/opt/atoms-demo-other", "")
    assert "/opt/atoms-demo-other/x" in cleaned

    local_rules = build_path_rules(
        workspace_path=tmp_path / "data" / "workspaces" / "abc",
        data_dir=tmp_path / "data",
    )
    local_cleaned = normalize_paths(
        f"read {tmp_path / 'data' / 'workspaces' / 'abc' / 'app' / 'x.js'}",
        local_rules,
    )
    assert local_cleaned == "read workspaces/abc/app/x.js"
    assert (
        normalize_paths(
            "prefix/opt/atoms-demo/data/workspaces/sess-1/app",
            rules,
        )
        == "prefix/opt/atoms-demo/data/workspaces/sess-1/app"
    )

    real_ws = tmp_path / "real-ws"
    real_ws.mkdir()
    link_ws = tmp_path / "linked-ws"
    link_ws.symlink_to(real_ws, target_is_directory=True)
    link_rules = build_path_rules(workspace_path=link_ws)
    assert any(
        prefix == str(real_ws.resolve()) and replacement == "workspaces/linked-ws"
        for prefix, replacement in link_rules
    )
    assert normalize_paths(f"{real_ws}/app/x", link_rules) == (
        "workspaces/linked-ws/app/x"
    )

    sanitizer = ActivitySanitizer(
        secrets=clean_secrets(("secret-value",)),
        path_rules=rules,
    )
    bounded = sanitizer.tool_arguments(
        f"cat {workspace}/app/x token=secret-value " + ("z" * 5000),
    )
    assert len(bounded) <= MAX_ARGUMENTS_CHARS
    assert secret_marker_absent(bounded)

    long_summary = sanitizer.tool_summary(
        f"output at {workspace}/app/out.txt with secret-value " + ("q" * 1500),
    )
    assert len(long_summary) <= MAX_SUMMARY_CHARS
    assert len(long_summary) == MAX_SUMMARY_CHARS
    assert long_summary.endswith(TRUNCATION_MARKER)
    assert "workspaces/sess-1/app/out.txt" in long_summary
    assert secret_marker_absent(long_summary)


def secret_marker_absent(text: str) -> bool:
    """Return whether redaction markers are present without raw secret values."""
    return "secret-value" not in text and REDACTED in text


def test_harness_mapper_orders_reasoning_before_text_and_ignores_tool_chunks() -> None:
    """Reasoning maps before thinking_end, then text deltas; others ignored."""
    mapper = HarnessActivityMapper(
        workspace_path=Path("/opt/atoms-demo/data/workspaces/sess-1"),
        session_id="sess-1",
    )
    payload = _reasoning_payload(
        message={
            "role": "assistant",
            "content": [{"type": "reasoning", "text": "First thought second thought"}],
        },
        stream=[
            {
                "type": "chunk",
                "chunk": {"type": "block-start", "blockType": "reasoning"},
            },
            {
                "type": "reasoning-chunks",
                "index": 0,
                "texts": ["First thought", " second thought"],
            },
            {
                "type": "chunk",
                "chunk": {
                    "type": "text-delta",
                    "blockType": "reasoning",
                    "text": "duplicate-reasoning",
                },
            },
            {"type": "chunk", "chunk": {"type": "block-end", "blockType": "reasoning"}},
            {"type": "chunk", "chunk": {"type": "block-start", "blockType": "text"}},
            {"type": "text-chunks", "index": 1, "texts": ["Answer ", "text"]},
            {"type": "tool-call-chunks", "index": 2, "texts": ["NEVER_TEXT"]},
            {"type": "chunk", "chunk": {"type": "block-end", "blockType": "text"}},
        ],
    )
    assert mapper.lines_for("session.event", payload) == [
        {"type": "thinking_delta", "step": 1, "text": "First thought second thought"},
        {"type": "thinking_end", "step": 1},
        {"type": "delta", "text": "Answer "},
        {"type": "delta", "text": "text"},
    ]
    assert extract_delta_texts("session.event", payload) == ["Answer ", "text"]


def test_harness_mapper_multiple_reasoning_chunks_long_and_malformed_steps() -> None:
    """Multiple reasoning entries share one end; long text splits; bad steps skip."""
    mapper = HarnessActivityMapper(
        workspace_path=Path("/opt/atoms-demo/data/workspaces/sess-1"),
        session_id="sess-1",
    )
    long_reasoning = "A" * 4500
    payload = _reasoning_payload(
        step=2,
        stream=[
            {"type": "reasoning-chunks", "texts": ["first"]},
            {"type": "reasoning-chunks", "texts": [3, "", "second"]},
            {"type": "reasoning-chunks", "texts": [long_reasoning]},
            {"type": "text-chunks", "texts": ["final"]},
        ],
    )
    lines = mapper.lines_for("session.event", payload)
    assert [line["type"] for line in lines] == [
        "thinking_delta",
        "thinking_delta",
        "thinking_end",
        "delta",
    ]
    long_frames = lines[:2]
    assert all(
        0 < len(cast(str, frame["text"])) <= MAX_THINKING_FRAME_CHARS
        for frame in long_frames
    )
    assert "".join(cast(str, frame["text"]) for frame in long_frames) == (
        "firstsecond" + long_reasoning
    )
    assert lines[2] == {"type": "thinking_end", "step": 2}
    assert lines[3] == {"type": "delta", "text": "final"}

    # No reasoning chunks -> no thinking frames or thinking_end.
    no_reasoning = _reasoning_payload(
        step=3,
        stream=[{"type": "text-chunks", "texts": ["plain"]}],
    )
    assert mapper.lines_for("session.event", no_reasoning) == [
        {"type": "delta", "text": "plain"},
    ]

    # Invalid/missing step skips thinking safely while text deltas continue.
    for invalid_step in (None, True, "1", 1.5):
        bad_step = _reasoning_payload(
            step=invalid_step,
            stream=[
                {"type": "reasoning-chunks", "texts": ["skip"]},
                {"type": "text-chunks", "texts": ["keep"]},
            ],
        )
        if invalid_step is None:
            bad_step["event"]["data"].pop("step", None)
        assert mapper.lines_for("session.event", bad_step) == [
            {"type": "delta", "text": "keep"},
        ]

    malformed_stream = _reasoning_payload(
        step=1,
        stream=[
            None,
            {"type": "reasoning-chunks", "texts": "bad"},
            {"type": "reasoning-chunks", "texts": [1, "", "ok"]},
            {"type": "text-chunks", "texts": [3, "t"]},
        ],
    )
    assert mapper.lines_for("session.event", malformed_stream) == [
        {"type": "thinking_delta", "step": 1, "text": "ok"},
        {"type": "thinking_end", "step": 1},
        {"type": "delta", "text": "t"},
    ]


def test_harness_mapper_redacts_secret_split_across_reasoning_chunks() -> None:
    """Reasoning chunks are joined before redaction so split secrets do not leak."""
    secret = "gateway-token-secret-xyz"  # noqa: S105
    mapper = HarnessActivityMapper(secrets=(secret,))
    payload = _reasoning_payload(
        step=1,
        stream=[
            {
                "type": "reasoning-chunks",
                "texts": ["prefix gateway-token-sec", "ret-xyz suffix"],
            },
            {"type": "text-chunks", "texts": ["answer"]},
        ],
    )
    assert mapper.lines_for("session.event", payload) == [
        {"type": "thinking_delta", "step": 1, "text": "prefix [redacted] suffix"},
        {"type": "thinking_end", "step": 1},
        {"type": "delta", "text": "answer"},
    ]


def test_harness_mapper_tool_call_exact_fields_and_sanitization() -> None:
    """tool/call maps exact fields, sanitizes arguments, and bounds fields."""
    workspace = Path("/opt/atoms-demo/data/workspaces/sess-1")
    mapper = HarnessActivityMapper(
        workspace_path=workspace,
        session_id="sess-1",
        secrets=("gateway-token-xyz",),
    )
    call = _tool_call_payload()
    assert mapper.lines_for("session.event", call) == [
        {
            "type": "tool_call",
            "step": 1,
            "call_id": "toolu_probe_1",
            "name": "read",
            "arguments": '{"file_path": "requirements.md"}',
        },
    ]

    missing_name = _tool_call_payload(call_id="toolu_2", name=None)
    assert mapper.lines_for("session.event", missing_name) == [
        {
            "type": "tool_call",
            "step": 1,
            "call_id": "toolu_2",
            "name": "unknown",
            "arguments": '{"file_path": "requirements.md"}',
        },
    ]
    missing_args = _tool_call_payload(call_id="toolu_3", arguments=None)
    assert mapper.lines_for("session.event", missing_args)[0]["arguments"] == ""

    raw_args = (
        f'{{"file":"{workspace}/app/x","token":"gateway-token-xyz",'
        f'"pad":"{"p" * 4200}"}}'
    )
    sanitized = mapper.lines_for(
        "session.event",
        _tool_call_payload(call_id="toolu_4", arguments=raw_args),
    )
    assert len(sanitized) == 1
    assert sanitized[0]["type"] == "tool_call"
    arguments = cast(str, sanitized[0]["arguments"])
    assert len(arguments) == MAX_ARGUMENTS_CHARS
    assert arguments.endswith(TRUNCATION_MARKER)
    assert "workspaces/sess-1/app/x" in arguments
    assert "/opt/atoms-demo" not in arguments
    assert "gateway-token-xyz" not in arguments

    for bad_call in (
        _tool_call_payload(step=True),
        _tool_call_payload(step=None),
        _tool_call_payload(call_id=""),
        _tool_call_payload(call_id="   "),
        _tool_call_payload(call_id=123),
        _tool_call_payload(arguments=5),
    ):
        assert mapper.lines_for("session.event", bad_call) == []


def test_harness_mapper_tool_result_derivations_and_correlation() -> None:
    """tool/result derives name/is_error/summary/open fields and tolerates bad data."""
    workspace = Path("/opt/atoms-demo/data/workspaces/sess-1")
    mapper = HarnessActivityMapper(
        workspace_path=workspace,
        session_id="sess-1",
        secrets=("gateway-token-xyz",),
    )
    assert mapper.lines_for("session.event", _tool_call_payload()) == [
        {
            "type": "tool_call",
            "step": 1,
            "call_id": "toolu_probe_1",
            "name": "read",
            "arguments": '{"file_path": "requirements.md"}',
        },
    ]
    success = _tool_result_payload(
        message={
            "role": "tool",
            "source": {"kind": "tool", "callId": "toolu_probe_1"},
            "toolCallId": "toolu_probe_1",
            "content": [
                {"type": "text", "text": "line one\n   line two"},
                {"type": "image", "data": "ignored"},
                {"type": "text", "text": "third"},
            ],
            "isError": False,
            "id": "m1",
        },
        meta={"secret": "never-expose-meta"},
    )
    assert mapper.lines_for("session.event", success) == [
        {
            "type": "tool_result",
            "step": 1,
            "call_id": "toolu_probe_1",
            "name": "read",
            "is_error": False,
            "summary": "line one line two third",
        },
    ]

    # call_id falls back to message.source.callId and reuses correlated name.
    fallback_call = _tool_call_payload(call_id="toolu_fallback", name="bash")
    mapper.lines_for("session.event", fallback_call)
    fallback = _tool_result_payload(
        message={
            "role": "tool",
            "source": {"kind": "tool", "callId": "toolu_fallback"},
            "toolCallId": "",
            "content": [{"type": "text", "text": "ok"}],
            "isError": False,
        },
    )
    assert mapper.lines_for("session.event", fallback) == [
        {
            "type": "tool_result",
            "step": 1,
            "call_id": "toolu_fallback",
            "name": "bash",
            "is_error": False,
            "summary": "ok",
        },
    ]

    # Unseen call_id uses "unknown"; message.isError true sets is_error.
    unseen = _tool_result_payload(
        message={
            "role": "tool",
            "toolCallId": "toolu_unseen",
            "content": [{"type": "text", "text": "oops"}],
            "isError": True,
        },
    )
    assert mapper.lines_for("session.event", unseen) == [
        {
            "type": "tool_result",
            "step": 1,
            "call_id": "toolu_unseen",
            "name": "unknown",
            "is_error": True,
            "summary": "oops",
        },
    ]

    # A non-empty error object marks is_error true even when isError is false.
    errored = _tool_result_payload(
        message={
            "role": "tool",
            "toolCallId": "toolu_probe_1",
            "content": [{"type": "text", "text": "bad args"}],
            "isError": False,
        },
        error={"name": "ToolArgsError", "code": "INVALID_ARGS"},
    )
    assert mapper.lines_for("session.event", errored) == [
        {
            "type": "tool_result",
            "step": 1,
            "call_id": "toolu_probe_1",
            "name": "read",
            "is_error": True,
            "summary": "bad args",
        },
    ]

    # Summary ignores meta/non-text blocks and is sanitized + bounded.
    long_summary_payload = _tool_result_payload(
        message={
            "role": "tool",
            "toolCallId": "toolu_probe_1",
            "content": [
                {"type": "text", "text": f"{workspace}/app/x gateway-token-xyz"},
                {"type": "text", "text": " second block "},
                {"type": "text", "text": "S" * 1500},
                {"type": "image", "text": "ignored-non-text"},
            ],
            "isError": False,
        },
        meta={"error": "never-expose"},
    )
    bounded = mapper.lines_for("session.event", long_summary_payload)
    assert len(bounded) == 1
    summary = cast(str, bounded[0]["summary"])
    assert len(summary) == MAX_SUMMARY_CHARS
    assert summary.endswith(TRUNCATION_MARKER)
    assert "workspaces/sess-1/app/x" in summary
    assert "second block" in summary
    assert "/opt/atoms-demo" not in summary
    assert "gateway-token-xyz" not in summary
    assert "ignored-non-text" not in summary
    assert "never-expose" not in summary

    # Malformed step/call_id/message payloads are skipped silently.
    for bad_result in (
        _tool_result_payload(step=True, message={"toolCallId": "x"}),
        _tool_result_payload(message={"toolCallId": "", "source": {}}),
        _tool_result_payload(message={"toolCallId": 5}),
        _tool_result_payload(message=cast(dict[str, object], "not-a-dict")),
        _tool_result_payload(
            message={"toolCallId": "x", "content": "not-list"},
        ),
    ):
        result = mapper.lines_for("session.event", bad_result)
        if bad_result["event"]["data"]["message"] == {
            "toolCallId": "x",
            "content": "not-list",
        }:
            assert result == [
                {
                    "type": "tool_result",
                    "step": 1,
                    "call_id": "x",
                    "name": "unknown",
                    "is_error": False,
                    "summary": "",
                },
            ]
        else:
            assert result == []


def test_harness_mapper_tolerates_malformed_and_unknown_notifications() -> None:
    """Malformed/unknown notifications return no lines without raising."""
    mapper = HarnessActivityMapper()
    assert mapper.lines_for("session.event", cast(Any, "not-a-dict")) == []
    assert mapper.lines_for("session.status", {"event": {"type": "x"}}) == []
    assert mapper.lines_for("session.event", {"event": "bad"}) == []
    assert mapper.lines_for("session.event", {"event": {"type": "x"}}) == []
    assert (
        mapper.lines_for(
            "session.event",
            {"event": {"type": "unknown/event", "data": {}}},
        )
        == []
    )
    assert (
        mapper.lines_for(
            "session.event",
            {"event": {"type": "tool/call", "data": "bad"}},
        )
        == []
    )

    assert mapper.lines_for(
        "session.event",
        {
            "event": {
                "type": "assistant/delta",
                "data": {"text": "chunk"},
            },
        },
    ) == [{"type": "delta", "text": "chunk"}]
