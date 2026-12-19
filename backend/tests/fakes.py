"""Deterministic fake generation engine for backend tests."""

import asyncio
import contextlib
import json
import threading
from collections.abc import AsyncIterator, Callable
from typing import cast

from atoms_backend.services.engine import (
    EngineCancelled,
    EngineCompleted,
    EngineDelta,
    EngineError,
    EngineEvent,
    EngineProgress,
    EngineThinkingDelta,
    EngineThinkingEnd,
    EngineToolCall,
    EngineToolResult,
    TurnRequest,
)
from atoms_backend.settings import settings

ACTIVITY_BACKEND_SECRETS = (
    "deepseek-secret-value-xyz",
    "worker-token-secret-xyz",
    "internal-token-secret-xyz",
    "db-pass-secret-xyz",
    "redis-pass-secret-xyz",
)


class FakeEngine:
    """Scriptable in-process engine with controllable gates and cancellation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._run_requests: list[TurnRequest] = []
        self._cancel_calls: list[str] = []
        self._loops: dict[str, asyncio.AbstractEventLoop] = {}
        self._release_events: dict[str, asyncio.Event] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._prompt_turns: dict[str, list[str]] = {}
        self._started: dict[str, threading.Event] = {}
        self._cancelled: set[str] = set()

    @property
    def run_requests(self) -> list[TurnRequest]:
        """Return all turn requests received by this engine."""
        with self._lock:
            return list(self._run_requests)

    @property
    def cancel_calls(self) -> list[str]:
        """Return all turn ids passed to cancel()."""
        with self._lock:
            return list(self._cancel_calls)

    def wait_started(self, prompt: str, timeout: float = 5.0) -> bool:
        """Block until a run for the prompt has entered the engine."""
        with self._lock:
            event = self._started.setdefault(prompt, threading.Event())
        return event.wait(timeout)

    def release(self, prompt: str) -> None:
        """Release all gated turns currently waiting on the prompt."""
        with self._lock:
            turn_ids = list(self._prompt_turns.get(prompt, []))
            targets = [
                (self._loops.get(turn_id), self._release_events.get(turn_id))
                for turn_id in turn_ids
            ]
        for loop, event in targets:
            if loop is not None and event is not None and not loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(event.set)

    async def cancel(self, turn_id: str) -> None:
        """Signal cancellation to a running turn."""
        with self._lock:
            self._cancel_calls.append(turn_id)
            self._cancelled.add(turn_id)
            event = self._cancel_events.get(turn_id)
        if event is not None:
            event.set()

    async def run_turn(self, request: TurnRequest) -> AsyncIterator[EngineEvent]:
        """Yield scripted events based on the prompt text."""
        release_event = asyncio.Event()
        cancel_event = asyncio.Event()
        started = self._register_turn(request, release_event, cancel_event)
        started.set()
        async for event in self._select_script(
            request,
            release_event,
            cancel_event,
        ):
            yield event

    def _register_turn(
        self,
        request: TurnRequest,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> threading.Event:
        """Record an incoming turn and return its started event."""
        with self._lock:
            self._run_requests.append(request)
            self._loops[request.turn_id] = asyncio.get_running_loop()
            self._release_events[request.turn_id] = release_event
            self._cancel_events[request.turn_id] = cancel_event
            self._prompt_turns.setdefault(request.prompt, []).append(request.turn_id)
            if request.turn_id in self._cancelled:
                cancel_event.set()
            return self._started.setdefault(request.prompt, threading.Event())

    def _select_script(  # noqa: PLR0911
        self,
        request: TurnRequest,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[EngineEvent]:
        """Select the script generator for a prompt."""
        prompt = request.prompt
        exact: dict[str, Callable[[], AsyncIterator[EngineEvent]]] = {
            "hello": self._script_hello,
            "final-only": lambda: self._script_completed("Authoritative final"),
            "empty": self._script_empty,
            "whitespace": lambda: self._script_completed("   \n"),
            "slow": self._script_slow,
            "activity": self._script_activity,
            "activity-error": self._script_activity_error,
            "activity-secret": lambda: self._script_activity_secret(request),
            "activity-redaction-json": self._script_activity_redaction_json,
            "activity-redaction-folded": self._script_activity_redaction_folded,
            "activity-redaction-summary": self._script_activity_redaction_summary,
            "activity-redaction-nonstring": (self._script_activity_redaction_nonstring),
            "activity-redaction-multiline": (self._script_activity_redaction_multiline),
            "activity-redaction-round5": self._script_activity_redaction_round5,
            "activity-multistep": self._script_activity_multistep,
            "progress-mixed": self._script_progress_mixed,
            "progress-text-write": self._script_progress_text_write,
            "progress-text-check": self._script_progress_text_check,
            "progress-model": self._script_progress_model,
            "progress-invalid": self._script_progress_invalid,
            "progress-repeat": self._script_progress_repeat,
            "progress-control-tool": self._script_progress_control_tool,
            "progress-surrogate": self._script_progress_surrogate,
            "malformed-control-events": self._script_malformed_control_events,
            "surrogate-text": self._script_surrogate_text,
            "surrogate-activity": self._script_surrogate_activity,
        }
        if prompt in exact:
            return exact[prompt]()
        if prompt.startswith("error:"):
            return self._script_error(prompt)
        if prompt == "gate-activity":
            return self._script_gate_activity(release_event, cancel_event)
        if prompt == "progress-gate":
            return self._script_progress_gate(
                request,
                release_event,
                cancel_event,
            )
        if prompt == "progress-model-sensitive":
            return self._script_progress_model_sensitive(request)
        if prompt == "progress-model-expansion":
            return self._script_progress_model_expansion()
        if prompt.startswith("gate-"):
            return self._script_gate(prompt, release_event, cancel_event)
        return self._script_default(prompt)

    async def _script_hello(self) -> AsyncIterator[EngineEvent]:
        """Emit two deltas then completed final text."""
        yield EngineDelta("Hello")
        yield EngineDelta(" world")
        yield EngineCompleted("Hello world")

    async def _script_empty(self) -> AsyncIterator[EngineEvent]:
        """Emit a transient delta then empty completed text."""
        yield EngineDelta("transient")
        yield EngineCompleted("")

    async def _script_completed(self, text: str) -> AsyncIterator[EngineEvent]:
        """Emit a completed outcome with the provided final text."""
        yield EngineCompleted(text)

    async def _script_error(self, prompt: str) -> AsyncIterator[EngineEvent]:
        """Emit a transient delta then an error outcome."""
        parts = prompt.split(":", 2)
        code = parts[1] if len(parts) > 1 else "model_error"
        message = parts[2] if len(parts) > 2 else "Fake engine failure."
        yield EngineDelta("partial ")
        yield EngineError(code, message)

    async def _script_gate(
        self,
        prompt: str,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[EngineEvent]:
        """Block until released or cancelled."""
        yield EngineDelta("working ")
        if cancel_event.is_set():
            yield EngineCancelled()
            return
        release_task = asyncio.create_task(release_event.wait())
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            await asyncio.wait(
                {release_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (release_task, cancel_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(
                release_task,
                cancel_task,
                return_exceptions=True,
            )
        if cancel_event.is_set():
            yield EngineCancelled()
        else:
            yield EngineDelta("done")
            yield EngineCompleted(f"Released: {prompt}")

    async def _script_slow(self) -> AsyncIterator[EngineEvent]:
        """Emit a delta then sleep long enough to trigger timeout tests."""
        yield EngineDelta("slow ")
        await asyncio.sleep(30)
        yield EngineCompleted("late")

    async def _script_activity(self) -> AsyncIterator[EngineEvent]:
        """Emit ordered thinking/tool activity then final assistant text."""
        yield EngineThinkingDelta(1, "plan ")
        yield EngineThinkingDelta(1, "more")
        yield EngineThinkingEnd(1)
        yield EngineToolCall(
            1,
            "toolu_1",
            "read",
            '{"file_path": "requirements.md"}',
        )
        yield EngineToolResult(
            1,
            "toolu_1",
            "read",
            False,
            "requirements text",
        )
        yield EngineDelta("Answer ")
        yield EngineCompleted("Answer text")

    async def _script_activity_error(self) -> AsyncIterator[EngineEvent]:
        """Emit activity then a terminal error outcome."""
        yield EngineThinkingDelta(1, "hmm")
        yield EngineThinkingEnd(1)
        yield EngineToolCall(1, "toolu_e", "bash", "{}")
        yield EngineToolResult(1, "toolu_e", "bash", True, "boom")
        yield EngineError("model_error", "Activity failed.")

    async def _script_activity_secret(
        self, request: TurnRequest
    ) -> AsyncIterator[EngineEvent]:
        """Emit activity containing server secrets, paths, and long text."""
        workspace_path = settings.data_dir / "workspaces" / request.session_id
        secret_text = " ".join(ACTIVITY_BACKEND_SECRETS)
        long_thinking = "T" * 3990 + " " + secret_text + " TAIL"
        arguments = json.dumps(
            {
                "file_path": f"{workspace_path}/app/src/main.tsx",
                "env": f"DEEPSEEK_API_KEY={ACTIVITY_BACKEND_SECRETS[0]}",
                "secret": secret_text,
                "pad": "A" * 4200,
            },
        )
        summary = (
            f"read {workspace_path}/app/src/main.tsx and "
            f"/opt/atoms-demo/.env {secret_text} " + "B" * 1200
        )
        yield EngineThinkingDelta(1, long_thinking)
        yield EngineThinkingEnd(1)
        yield EngineToolCall(1, "toolu_secret", "read", arguments)
        yield EngineToolResult(1, "toolu_secret", "read", True, summary)
        yield EngineCompleted("Done")

    async def _script_activity_redaction_json(self) -> AsyncIterator[EngineEvent]:
        """Emit JSON-quoted credential headers with an unswallowed pad field."""
        arguments = json.dumps(
            {
                "Authorization": "Basic dXNlcjpwYXNz",
                "Proxy-Authorization": "Token token-abc-123",
                "password": 'pw-abc"def-tail',
                "api_key": "sk-live-secret123456",
                "pad": "P" * 4100,
            },
            indent=2,
        )
        yield EngineToolCall(1, "toolu_json", "bash", arguments)
        yield EngineToolResult(1, "toolu_json", "bash", False, "json ok")
        yield EngineCompleted("Done")

    async def _script_activity_redaction_folded(self) -> AsyncIterator[EngineEvent]:
        """Emit folded Authorization/Proxy-Authorization headers with pad."""
        arguments = (
            'Authorization: Digest username="Mufasa",\n'
            '  response="deadbeef"\n'
            "Proxy-Authorization: AWS4-HMAC-SHA256 Credential=AKIA123,\n"
            "  Signature=aws-signature-xyz\n"
            "Authorization: Bearer eyJpart1\n"
            "  eyJpart2\n"
            "  eyJpart3\n"
            "pad: " + ("P" * 4100)
        )
        yield EngineToolCall(1, "toolu_folded", "bash", arguments)
        yield EngineToolResult(1, "toolu_folded", "bash", False, "folded ok")
        yield EngineCompleted("Done")

    async def _script_activity_redaction_summary(self) -> AsyncIterator[EngineEvent]:
        """Emit wrapped summary credentials followed by a kept diagnostic line."""
        summary = (
            "Bearer eyJwrap1\n  eyJwrap2\n"
            "sk-abcdefghij\n  klmnopqrst\n"
            "password=supersec\n  retvalue\n"
            "token=abc123\n  def456\n"
            "Authorization: Basic\n  dXNlcjpwYXNz\n"
            "Authorization: Token\n\ttoken-wrapped-123\n"
            'Authorization: Digest username="Mufasa",\n  response="deadbeef"\n'
            "diagnostic line kept\n" + ("S" * 1200)
        )
        yield EngineToolCall(1, "toolu_summary", "bash", '{"command": "cat"}')
        yield EngineToolResult(1, "toolu_summary", "bash", False, summary)
        yield EngineCompleted("Done")

    async def _script_activity_redaction_nonstring(
        self,
    ) -> AsyncIterator[EngineEvent]:
        """Emit JSON-quoted Authorization with non-string JSON values."""
        arguments = json.dumps(
            {
                "Authorization": None,
                "Proxy-Authorization": {"scheme": "bearer"},
                "after": 1,
            },
        )
        yield EngineToolCall(1, "toolu_nonstring", "bash", arguments)
        yield EngineToolResult(1, "toolu_nonstring", "bash", False, "nonstring ok")
        yield EngineCompleted("Done")

    async def _script_activity_redaction_multiline(
        self,
    ) -> AsyncIterator[EngineEvent]:
        """Emit multiline quoted credential/Authorization shapes with padding."""
        arguments = (
            'password="secret\n  two words"\n'
            '"Authorization": "Basic dXNlcjpwYXNz\n  dGFpbA=="\n'
            "pad: " + ("P" * 4100)
        )
        summary = (
            'password="alpha,beta\n  gamma"\n'
            "'Authorization': 'Digest username=\"Mufasa\",\n"
            '  response="deadbeef"\'\n'
            "diagnostic line kept\n" + ("S" * 1200)
        )
        yield EngineToolCall(1, "toolu_multi", "bash", arguments)
        yield EngineToolResult(1, "toolu_multi", "bash", False, summary)
        yield EngineCompleted("Done")

    async def _script_activity_redaction_round5(
        self,
    ) -> AsyncIterator[EngineEvent]:
        """Emit embedded-quote, qualified-chain, and quoted-key header shapes."""
        arguments = json.dumps(
            {
                "command": 'password=abc"S3CR3T',
                "env": "API_KEY=abc'defS3CR3T",
                "chain": 'config["db"].password="S3CR3T"',
                "quote": 'password=abc\\"defS3CR3T',
                "after": 7,
            },
        )
        summary = (
            "password=abc'defS3CR3T\n"
            'config["db"].password="S3CR3T"\n'
            '"Authorization": Digest username="u", response="S3CR3T"\n'
            "diagnostic line kept\n"
        )
        yield EngineToolCall(1, "toolu_round5", "bash", arguments)
        yield EngineToolResult(1, "toolu_round5", "bash", False, summary)
        yield EngineCompleted("Done")

    async def _script_activity_multistep(self) -> AsyncIterator[EngineEvent]:
        """Emit two ordered activity steps with interleaved tool frames."""
        yield EngineThinkingDelta(1, "step one ")
        yield EngineThinkingDelta(1, "think")
        yield EngineThinkingEnd(1)
        yield EngineToolCall(1, "toolu_a", "read", '{"file_path": "a"}')
        yield EngineToolResult(1, "toolu_a", "read", False, "a text")
        yield EngineThinkingDelta(2, "step two think")
        yield EngineThinkingEnd(2)
        yield EngineToolCall(2, "toolu_b", "bash", '{"command": "ls"}')
        yield EngineToolResult(2, "toolu_b", "bash", True, "oops")
        yield EngineDelta("Final ")
        yield EngineCompleted("Final answer")

    async def _script_gate_activity(
        self,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[EngineEvent]:
        """Emit activity then block until released or cancelled."""
        yield EngineDelta("working ")
        yield EngineThinkingDelta(1, "thinking about it")
        yield EngineThinkingEnd(1)
        yield EngineToolCall(1, "toolu_gate", "read", "{}")
        yield EngineToolResult(1, "toolu_gate", "read", False, "ok")
        if cancel_event.is_set():
            yield EngineCancelled()
            return
        release_task = asyncio.create_task(release_event.wait())
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            await asyncio.wait(
                {release_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (release_task, cancel_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(
                release_task,
                cancel_task,
                return_exceptions=True,
            )
        if cancel_event.is_set():
            yield EngineCancelled()
        else:
            yield EngineThinkingDelta(2, "after reconnect")
            yield EngineThinkingEnd(2)
            yield EngineDelta("done")
            yield EngineCompleted("Released: gate-activity")

    async def _script_progress_mixed(self) -> AsyncIterator[EngineEvent]:
        """Emit tool stages then final text for derived progress coverage."""
        yield EngineDelta("Checking the workspace")
        yield EngineToolCall(1, "toolu_read", "read", '{"file_path":"requirements.md"}')
        yield EngineToolResult(1, "toolu_read", "read", False, "requirements")
        yield EngineToolCall(
            2, "toolu_write", "write", '{"file_path":"app/src/App.tsx"}'
        )
        yield EngineToolResult(2, "toolu_write", "write", False, "written")
        yield EngineToolCall(3, "toolu_bash", "bash", '{"command":"pnpm build"}')
        yield EngineToolResult(3, "toolu_bash", "bash", False, "built")
        yield EngineDelta("All done")
        yield EngineCompleted("Mixed final")

    async def _script_progress_text_write(self) -> AsyncIterator[EngineEvent]:
        """Emit intermediate text before a write tool call in the same step."""
        yield EngineDelta("Let me write the page")
        yield EngineToolCall(1, "toolu_w", "write", '{"file_path":"app/src/App.tsx"}')
        yield EngineToolResult(1, "toolu_w", "write", False, "written")
        yield EngineCompleted("Write final")

    async def _script_progress_text_check(self) -> AsyncIterator[EngineEvent]:
        """Emit assistant text before a bash check after building."""
        yield EngineToolCall(
            1,
            "toolu_w",
            "write",
            '{"file_path":"app/src/App.tsx"}',
        )
        yield EngineToolResult(1, "toolu_w", "write", False, "written")
        yield EngineDelta("Now checking the build")
        yield EngineToolCall(
            2,
            "toolu_b",
            "bash",
            '{"command":"pnpm build"}',
        )
        yield EngineToolResult(2, "toolu_b", "bash", False, "built")
        yield EngineDelta("Final answer text")
        yield EngineCompleted("Text check final")

    async def _script_progress_model(self) -> AsyncIterator[EngineEvent]:
        """Emit valid and invalid model progress around derived-eligible tools."""
        yield EngineToolCall(1, "toolu_read", "read", '{"file_path":"requirements.md"}')
        yield EngineToolResult(1, "toolu_read", "read", False, "requirements")
        yield EngineProgress(
            stage="planning",
            title="Planning the page",
            detail="  Drafting   the layout  ",
            plan=[
                {"id": "analyze", "label": "Understand request", "status": "done"},
                {"id": "build", "label": "Generate pages", "status": "in_progress"},
            ],
        )
        yield EngineProgress(stage="not_a_stage", title="Bad stage")
        yield EngineProgress(stage="building", title="x" * 81)
        yield EngineProgress(
            stage="building",
            title="Two active steps",
            plan=[
                {"id": "a", "label": "One", "status": "in_progress"},
                {"id": "b", "label": "Two", "status": "in_progress"},
            ],
        )
        yield EngineToolCall(
            2, "toolu_write", "write", '{"file_path":"app/src/App.tsx"}'
        )
        yield EngineToolResult(2, "toolu_write", "write", False, "written")
        yield EngineProgress(
            stage="building",
            title="Building the pages",
            detail=None,
            plan=[],
        )
        yield EngineCompleted("Model final")

    async def _script_progress_invalid(self) -> AsyncIterator[EngineEvent]:
        """Emit only invalid model progress; derived progress must still apply."""
        yield EngineProgress(stage="bad", title="Bad")
        yield EngineProgress(stage="planning", title="")
        yield EngineProgress(
            stage="planning",
            title="Duplicate ids",
            plan=[
                {"id": "a", "label": "One", "status": "done"},
                {"id": "a", "label": "Two", "status": "pending"},
            ],
        )
        yield EngineCompleted("Invalid final")

    async def _script_progress_repeat(self) -> AsyncIterator[EngineEvent]:
        """Repeat same-stage tool calls; derived progress must not spam."""
        yield EngineToolCall(1, "r1", "read", '{"file_path":"a"}')
        yield EngineToolResult(1, "r1", "read", False, "a")
        yield EngineToolCall(1, "r2", "glob", '{"pattern":"*"}')
        yield EngineToolResult(1, "r2", "glob", False, "files")
        yield EngineToolCall(2, "w1", "write", '{"file_path":"a"}')
        yield EngineToolResult(2, "w1", "write", False, "written")
        yield EngineToolCall(2, "w2", "edit", '{"file_path":"a"}')
        yield EngineToolResult(2, "w2", "edit", False, "edited")
        yield EngineToolCall(3, "c1", "bash", '{"command":"pnpm build"}')
        yield EngineToolResult(3, "c1", "bash", False, "built")
        yield EngineToolCall(3, "c2", "bash", '{"command":"pnpm test"}')
        yield EngineToolResult(3, "c2", "bash", False, "tested")
        yield EngineCompleted("Repeat final")

    async def _script_progress_model_sensitive(
        self,
        request: TurnRequest,
    ) -> AsyncIterator[EngineEvent]:
        """Emit model progress carrying known secrets and server paths."""
        workspace = settings.data_dir / "workspaces" / request.session_id
        yield EngineProgress(
            stage="building",
            title=("Editing /opt/atoms-demo/data/workspaces/" + request.session_id),
            detail=(f"Workspace {workspace} token {ACTIVITY_BACKEND_SECRETS[0]}"),
            plan=[
                {
                    "id": "clean",
                    "label": f"Remove {ACTIVITY_BACKEND_SECRETS[1]}",
                    "status": "in_progress",
                },
            ],
        )
        yield EngineCompleted("Sensitive final")

    async def _script_progress_model_expansion(self) -> AsyncIterator[EngineEvent]:
        """Emit near-limit model progress whose redaction expands past bounds."""
        secret = settings.deepseek_api_key or "S3CR3T"
        yield EngineProgress(
            stage="building",
            title="A" * (80 - len(secret)) + secret,
            detail="B" * (240 - len(secret)) + secret,
            plan=[
                {
                    "id": "expand",
                    "label": "C" * (60 - len(secret)) + secret,
                    "status": "in_progress",
                },
            ],
        )
        yield EngineCompleted("Expansion final")

    async def _script_progress_control_tool(self) -> AsyncIterator[EngineEvent]:
        """Emit a model progress update plus a control-tool call/result pair."""
        yield EngineProgress(
            stage="planning",
            title="Planning the page",
            detail=None,
            plan=[],
        )
        yield EngineToolCall(
            1,
            "call_progress",
            "report_progress",
            '{"stage":"planning","title":"Planning the page"}',
        )
        yield EngineToolResult(
            1,
            "call_progress",
            "report_progress",
            False,
            '{"ok":true}',
        )
        yield EngineCompleted("Control final")

    async def _script_progress_surrogate(self) -> AsyncIterator[EngineEvent]:
        """Emit model progress containing lone surrogates; server must ignore."""
        high = chr(0xD800)
        low = chr(0xDC00)
        yield EngineProgress(
            stage="planning",
            title=f"bad{high}title",
            detail=f"bad{low}detail",
            plan=[
                {"id": "a", "label": f"bad{high}label", "status": "pending"},
            ],
        )
        yield EngineCompleted("Surrogate progress final")

    async def _script_malformed_control_events(self) -> AsyncIterator[EngineEvent]:
        """Emit malformed tool call/result shapes and valid control-tool events."""
        yield EngineToolCall(
            step=1,
            call_id=cast(str, None),
            name="read",
            arguments="{}",
        )
        yield EngineToolCall(
            step=1,
            call_id=cast(str, 7),
            name="read",
            arguments="{}",
        )
        yield EngineToolResult(
            step=1,
            call_id=cast(str, None),
            name="read",
            is_error=False,
            summary="bad",
        )
        yield EngineToolResult(
            step=1,
            call_id="call_progress",
            name="report_progress",
            is_error=cast(bool, "no"),
            summary="bad",
        )
        yield EngineToolCall(
            step=1,
            call_id="call_progress",
            name="report_progress",
            arguments="{}",
        )
        yield EngineToolResult(
            step=1,
            call_id="call_progress",
            name="report_progress",
            is_error=False,
            summary='{"ok":true}',
        )
        yield EngineCompleted("Malformed final")

    async def _script_surrogate_text(self) -> AsyncIterator[EngineEvent]:
        """Emit assistant/surrogate text to prove turn and frames stay safe."""
        high = chr(0xD800)
        low = chr(0xDC00)
        yield EngineDelta(f"stream{high}delta")
        yield EngineCompleted(f"final{low}text")

    async def _script_surrogate_activity(self) -> AsyncIterator[EngineEvent]:
        """Emit tool activity containing surrogates to prove frames stay safe."""
        high = chr(0xD800)
        low = chr(0xDC00)
        yield EngineToolCall(
            step=1,
            call_id=f"call{high}",
            name="read",
            arguments='{"file_path":"bad' + low + '"}',
        )
        yield EngineToolResult(
            step=1,
            call_id=f"call{high}",
            name="read",
            is_error=False,
            summary=f"sum{low}mary",
        )
        yield EngineCompleted("Activity final")

    async def _script_progress_gate(
        self,
        request: TurnRequest,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[EngineEvent]:
        """Emit one accepted model progress update then wait for release."""
        yield EngineProgress(
            stage="planning",
            title="Planning the page",
            detail="Reviewing the starter",
            plan=[
                {"id": "analyze", "label": "Understand request", "status": "done"},
                {"id": "build", "label": "Generate pages", "status": "in_progress"},
            ],
        )
        if cancel_event.is_set():
            yield EngineCancelled()
            return
        release_task = asyncio.create_task(release_event.wait())
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            await asyncio.wait(
                {release_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (release_task, cancel_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(
                release_task,
                cancel_task,
                return_exceptions=True,
            )
        if cancel_event.is_set():
            yield EngineCancelled()
        else:
            yield EngineDelta("done")
            yield EngineCompleted("Released: progress-gate")

    async def _script_default(self, prompt: str) -> AsyncIterator[EngineEvent]:
        """Echo the prompt in a completed outcome."""
        yield EngineDelta("Echo ")
        yield EngineCompleted(f"Echo: {prompt}")
