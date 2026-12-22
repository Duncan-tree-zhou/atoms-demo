"""Deterministic fake generation engine for backend tests."""

import asyncio
import contextlib
import json
import threading
from collections.abc import AsyncIterator, Callable
from typing import cast

from atoms_backend.constants import SESSION_TOKEN_LIMIT_MESSAGE
from atoms_backend.services.engine import (
    EngineCancelled,
    EngineCompleted,
    EngineDelta,
    EngineError,
    EngineEvent,
    EnginePlan,
    EngineProgress,
    EngineThinkingDelta,
    EngineThinkingEnd,
    EngineToolCall,
    EngineToolResult,
    TurnRequest,
)
from atoms_backend.services.session_limit import SESSION_TOKEN_LIMIT_CODE
from atoms_backend.services.task_context import TASK_DATA_END, TASK_DATA_FENCE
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

    @staticmethod
    def prompt_key(prompt: str) -> str:
        """Extract the last requirement text from a task-context prompt."""
        if TASK_DATA_FENCE in prompt and TASK_DATA_END in prompt:
            start = prompt.index(TASK_DATA_FENCE) + len(TASK_DATA_FENCE)
            end = prompt.index(TASK_DATA_END, start)
            raw = prompt[start:end].strip()
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                return prompt
            if isinstance(data, dict):
                history = data.get("requirement_history")
                if isinstance(history, list) and history:
                    last = history[-1]
                    if isinstance(last, dict) and isinstance(last.get("text"), str):
                        return last["text"]
        return prompt

    @property
    def run_keys(self) -> list[str]:
        """Return the prompt keys of executed turns in order."""
        return [self.prompt_key(request.prompt) for request in self.run_requests]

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
            key = self.prompt_key(request.prompt)
            self._prompt_turns.setdefault(key, []).append(request.turn_id)
            if request.turn_id in self._cancelled:
                cancel_event.set()
            return self._started.setdefault(key, threading.Event())

    def _select_script(  # noqa: C901, PLR0911
        self,
        request: TurnRequest,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[EngineEvent]:
        """Select the script generator for a prompt."""
        prompt = self.prompt_key(request.prompt)
        if request.turn_kind == "planning":
            return self._select_planning_script(
                prompt,
                request,
                release_event,
                cancel_event,
            )
        exact: dict[str, Callable[[], AsyncIterator[EngineEvent]]] = {
            "hello": self._script_hello,
            "final-only": lambda: self._script_completed("Authoritative final"),
            "empty": self._script_empty,
            "whitespace": lambda: self._script_completed("   \n"),
            "slow": self._script_slow,
            "activity": self._script_activity,
            "activity-error": self._script_activity_error,
            "token-limit-mid-turn": self._script_token_limit_mid_turn,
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
            "progress-entities": self._script_progress_entities,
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
        if prompt == "exec-gate":
            return self._script_gate(prompt, release_event, cancel_event)
        if prompt == "progress-model-sensitive":
            return self._script_progress_model_sensitive(request)
        if prompt == "progress-entities-sensitive":
            return self._script_progress_entities_sensitive(request)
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

    async def _script_token_limit_mid_turn(self) -> AsyncIterator[EngineEvent]:
        """Emit completed tool activity then fail at the session token limit."""
        yield EngineThinkingDelta(1, "plan ")
        yield EngineThinkingEnd(1)
        yield EngineToolCall(
            1,
            "toolu_limit",
            "read",
            '{"file_path":"requirements.md"}',
        )
        yield EngineToolResult(
            1,
            "toolu_limit",
            "read",
            False,
            "requirements text",
        )
        yield EngineError(SESSION_TOKEN_LIMIT_CODE, SESSION_TOKEN_LIMIT_MESSAGE)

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

    async def _script_progress_entities(self) -> AsyncIterator[EngineEvent]:
        """Emit model progress containing HTML entities and injection text."""
        yield EngineProgress(
            stage="building",
            title=("Building Chapter &amp; Chat &lt;script&gt;alert(1)&lt;/script&gt;"),
            detail=("Linking &#39;Petal &amp; Pine&#39; &#8212; &#x2019;shop&#x27;"),
            plan=[
                {
                    "id": "review",
                    "label": "Review &amp; polish Chapter &amp; Chat",
                    "status": "done",
                },
                {
                    "id": "verify",
                    "label": "Verify &lt;b&gt;safe&lt;/b&gt; &#x26; numeric",
                    "status": "in_progress",
                },
            ],
        )
        yield EngineCompleted("Assistant says &amp; stays untouched")

    async def _script_progress_entities_sensitive(
        self,
        request: TurnRequest,
    ) -> AsyncIterator[EngineEvent]:
        """Emit entity-encoded secret/server-path model progress."""
        workspace_path = settings.data_dir / "workspaces" / request.session_id / "app"
        workspace = "&#47;" + str(workspace_path).lstrip("/")
        yield EngineProgress(
            stage="building",
            title="Use &#83;3CR3T and &lt;S3C&#82;3T&gt;",
            detail=f"Open {workspace}",
            plan=[
                {
                    "id": "clean",
                    "label": "Remove &#83;3CR3T",
                    "status": "in_progress",
                },
            ],
        )
        yield EngineCompleted("Sensitive entity final")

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

    def _select_planning_script(
        self,
        prompt: str,
        request: TurnRequest,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[EngineEvent]:
        """Select the script generator for a planning turn."""
        planning_exact: dict[str, Callable[[], AsyncIterator[EngineEvent]]] = {
            "plan-happy": self._script_plan_happy,
            "plan-entities": self._script_plan_entities,
            "plan-double-entity": self._script_plan_double_entity,
            "plan-two": self._script_plan_two,
            "plan-revised": self._script_plan_revised,
            "plan-then-cancel": lambda: self._script_plan_then_gate(
                release_event,
                cancel_event,
                "plan-then-cancel",
            ),
            "plan-then-timeout": self._script_plan_then_timeout,
            "plan-then-error": self._script_plan_then_error,
            "token-limit-plan": self._script_token_limit_plan,
            "plan-guard-unavailable": self._script_plan_guard_unavailable,
            "plan-invalid": self._script_plan_invalid,
            "plan-missing": lambda: self._script_completed("No plan final"),
            "plan-gate": lambda: self._script_plan_then_gate(
                release_event,
                cancel_event,
                "plan-gate",
            ),
            "plan-mid-gate": lambda: self._script_plan_mid_gate(
                release_event,
                cancel_event,
            ),
            "planning-blocked-tools": self._script_planning_blocked_tools,
            "planning-padded-tools": self._script_planning_padded_tools,
            "think-long": self._script_think_long,
            "args-long": self._script_args_long,
            "orphan-cap": self._script_orphan_cap,
            "activity-plan": self._script_activity_plan,
            "activity-control": self._script_activity_control,
            "activity-sanitize": lambda: self._script_activity_sanitize(
                request,
            ),
            "assistant-paths": lambda: self._script_assistant_paths(request),
            "assistant-paths-error": lambda: self._script_assistant_paths_error(
                request,
            ),
        }
        if prompt in planning_exact:
            return planning_exact[prompt]()
        if prompt.startswith("error:"):
            return self._script_error(prompt)
        if prompt.startswith("gate-"):
            return self._script_planning_gate(prompt, release_event, cancel_event)
        return self._script_planning_default(prompt)

    @staticmethod
    def _assistant_path_text(session_id: str) -> str:
        """Build an assistant reply containing workspace and host paths."""
        workspace = settings.data_dir / "workspaces" / session_id
        return (
            f"Created [App.jsx]({workspace}/app/src/App.jsx) and updated "
            f"`{workspace}/requirements.md`. Checked {workspace}/app/src/App.jsx "
            f"and /opt/atoms-demo/data/staging/{session_id}/preview.html. "
            f"Kept https://aether.treezh.com/p/{session_id}/, /p/{session_id}/, "
            "/api/health, app/src/App.jsx, and requirements.md."
        )

    async def _script_assistant_paths(
        self,
        request: TurnRequest,
    ) -> AsyncIterator[EngineEvent]:
        """Emit assistant text with absolute paths split across deltas."""
        yield EnginePlan(
            title="Path check plan",
            summary="A plan whose text stays unchanged by assistant sanitization.",
            steps=[
                {"id": "inspect", "title": "Inspect files", "detail": None},
            ],
        )
        full_text = self._assistant_path_text(request.session_id)
        for start in range(0, len(full_text), 7):
            yield EngineDelta(full_text[start : start + 7])
        yield EngineCompleted(full_text)

    async def _script_assistant_paths_error(
        self,
        request: TurnRequest,
    ) -> AsyncIterator[EngineEvent]:
        """Emit partial absolute-path deltas then a terminal error."""
        workspace = settings.data_dir / "workspaces" / request.session_id
        yield EngineDelta(f"Partial [App.jsx]({workspace}")
        yield EngineDelta("/app/src/App.jsx")
        yield EngineDelta(f" trailing {workspace}/")
        yield EngineError("model_error", "Assistant path failure")

    async def _script_plan_happy(self) -> AsyncIterator[EngineEvent]:
        """Emit one valid accepted plan then a short completed answer."""
        yield EnginePlan(
            title="Cozy tea shop landing page",
            summary="A single responsive page with hero, menu, hours, and story.",
            steps=[
                {"id": "inspect", "title": "Review starter", "detail": None},
                {"id": "build", "title": "Build the page", "detail": None},
            ],
        )
        yield EngineCompleted("Plan ready")

    async def _script_plan_entities(self) -> AsyncIterator[EngineEvent]:
        """Emit progress and plan fields containing entities/injection text."""
        yield EngineProgress(
            stage="planning",
            title="Planning Chapter &amp; Chat",
            detail="Drafting &lt;script&gt;alert(1)&lt;/script&gt;",
            plan=[
                {
                    "id": "draft",
                    "label": "Review &amp; plan",
                    "status": "in_progress",
                },
            ],
        )
        yield EnginePlan(
            title="Chapter &amp; Chat neighborhood book club page",
            summary=(
                "A cozy page for &#39;Chapter &amp; Chat&#39; "
                "&lt;script&gt;alert(1)&lt;/script&gt;."
            ),
            steps=[
                {
                    "id": "inspect",
                    "title": "Review Chapter &amp; Chat notes",
                    "detail": (
                        "Check &lt;img src=x onerror=&quot;alert(1)&quot;&gt; "
                        "and &#x2019;quotes&#x2019;"
                    ),
                },
                {
                    "id": "build",
                    "title": "Build &amp; verify &#x26; page",
                    "detail": "Use plain &#39;characters&#39;",
                },
            ],
        )
        yield EngineCompleted("Plan says &amp; untouched in assistant")

    async def _script_plan_double_entity(self) -> AsyncIterator[EngineEvent]:
        """Emit double-encoded entities to prove one-pass/derived consistency."""
        yield EnginePlan(
            title="Double &amp;amp; entity plan",
            summary="Stored once-decoded &amp; kept literal.",
            steps=[
                {
                    "id": "step",
                    "title": "Keep &amp;amp; literal",
                    "detail": "One pass only: &amp;amp;.",
                },
            ],
        )
        yield EngineCompleted("Double entity plan ready")

    async def _script_plan_two(self) -> AsyncIterator[EngineEvent]:
        """Emit two accepted plans; the latest replaces the earlier one."""
        yield EnginePlan(
            title="First plan",
            summary="The first proposal.",
            steps=[{"id": "one", "title": "First step", "detail": None}],
        )
        yield EnginePlan(
            title="Second plan",
            summary="The revised proposal.",
            steps=[{"id": "two", "title": "Second step", "detail": "Detail"}],
        )
        yield EngineCompleted("Two plans")

    async def _script_plan_revised(self) -> AsyncIterator[EngineEvent]:
        """Emit a revised plan for revision-flow tests."""
        yield EnginePlan(
            title="Revised bright blue plan",
            summary="A revised plan matching the requested change.",
            steps=[
                {"id": "hero", "title": "Make the hero bright blue", "detail": None},
            ],
        )
        yield EngineCompleted("Revised plan ready")

    async def _script_plan_then_gate(
        self,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
        _name: str,
    ) -> AsyncIterator[EngineEvent]:
        """Emit an accepted plan then block until released or cancelled."""
        yield EnginePlan(
            title="Gated plan",
            summary="Plan proposed before the turn is cancelled.",
            steps=[{"id": "step", "title": "Step one", "detail": None}],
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
            yield EngineCompleted("Gated plan done")

    async def _script_plan_then_timeout(self) -> AsyncIterator[EngineEvent]:
        """Emit an accepted plan then exceed the turn timeout."""
        yield EnginePlan(
            title="Timed out plan",
            summary="Plan before timing out.",
            steps=[{"id": "step", "title": "Step one", "detail": None}],
        )
        await asyncio.sleep(30)
        yield EngineCompleted("late")

    async def _script_plan_then_error(self) -> AsyncIterator[EngineEvent]:
        """Emit an accepted plan then fail the planning turn."""
        yield EnginePlan(
            title="Failed plan",
            summary="Plan before failure.",
            steps=[{"id": "step", "title": "Step one", "detail": None}],
        )
        yield EngineError("model_error", "Planning failed after plan.")

    async def _script_token_limit_plan(self) -> AsyncIterator[EngineEvent]:
        """Emit an accepted plan then fail the planning turn at the token cap."""
        yield EnginePlan(
            title="Plan before token limit",
            summary="Plan proposed before the fixed per-session token cap.",
            steps=[{"id": "step", "title": "Step one", "detail": None}],
        )
        yield EngineError(SESSION_TOKEN_LIMIT_CODE, SESSION_TOKEN_LIMIT_MESSAGE)

    async def _script_plan_guard_unavailable(self) -> AsyncIterator[EngineEvent]:
        """Fail with the planning guard unavailable error code."""
        yield EngineError(
            "planning_guard_unavailable",
            "Planning mode is unavailable. Please try again.",
        )

    async def _script_plan_invalid(self) -> AsyncIterator[EngineEvent]:
        """Emit malformed plan events that the server must ignore safely."""
        yield EnginePlan(title="", summary="  ", steps=[])
        yield EnginePlan(
            title="bad" + chr(0xD800) + "title",
            summary="surrogate",
            steps=[{"id": "a", "title": "A", "detail": None}],
        )
        yield EnginePlan(
            title="x" * 121,
            summary="too long",
            steps=[{"id": "a", "title": "A", "detail": None}],
        )
        yield EngineCompleted("Invalid plans only")

    async def _script_planning_gate(
        self,
        prompt: str,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[EngineEvent]:
        """Emit an accepted plan when a queued planning gate is released."""
        yield EnginePlan(
            title=f"Plan for {prompt}",
            summary="Queued planning turn plan.",
            steps=[{"id": "step", "title": "Step one", "detail": None}],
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
            yield EngineCompleted(f"Released: {prompt}")

    async def _script_plan_mid_gate(
        self,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[EngineEvent]:
        """Emit activity and a plan, wait, then emit more activity."""
        yield EngineThinkingDelta(1, "first ")
        yield EngineThinkingEnd(1)
        yield EngineToolCall(1, "mid_1", "read", '{"file_path":"a"}')
        yield EngineToolResult(1, "mid_1", "read", False, "a")
        yield EnginePlan(
            title="Mid gate plan",
            summary="Plan accepted before reconnect.",
            steps=[{"id": "mid", "title": "Mid step", "detail": None}],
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
            yield EngineThinkingDelta(1, "second")
            yield EngineThinkingEnd(1)
            yield EngineToolCall(2, "mid_2", "glob", '{"pattern":"*"}')
            yield EngineToolResult(2, "mid_2", "glob", False, "files")
            yield EngineCompleted("Mid final")

    async def _script_planning_blocked_tools(self) -> AsyncIterator[EngineEvent]:
        """Emit blocked write/bash events plus an allowed read and a plan."""
        yield EngineToolCall(1, "blocked_w", "write", '{"file_path":"x"}')
        yield EngineToolResult(1, "blocked_w", "write", True, "blocked")
        yield EngineToolCall(1, "blocked_b", "bash", '{"command":"pnpm build"}')
        yield EngineToolResult(1, "blocked_b", "bash", True, "blocked")
        yield EngineToolCall(2, "allowed_r", "read", '{"file_path":"requirements.md"}')
        yield EngineToolResult(2, "allowed_r", "read", False, "requirements text")
        yield EnginePlan(
            title="Plan with read only",
            summary="Only read is visible publicly.",
            steps=[{"id": "read", "title": "Read requirements", "detail": None}],
        )
        yield EngineCompleted("Blocked tools final")

    async def _script_planning_padded_tools(self) -> AsyncIterator[EngineEvent]:
        """Emit blocked whitespace-padded names that must never leak publicly."""
        padded = (
            ("padded_r1", "read "),
            ("padded_r2", " read"),
            ("padded_r3", "\tread"),
            ("padded_r4", "report_progress "),
            ("padded_r5", "propose_plan "),
        )
        for call_id, name in padded:
            yield EngineToolCall(1, call_id, name, '{"file_path":"requirements.md"}')
            yield EngineToolResult(1, call_id, name, False, "should stay hidden")
        yield EnginePlan(
            title="Padded tools plan",
            summary="Padded blocked names are hidden.",
            steps=[{"id": "read", "title": "Read requirements", "detail": None}],
        )
        yield EngineCompleted("Padded tools final")

    async def _script_think_long(self) -> AsyncIterator[EngineEvent]:
        """Emit thinking chunks that exceed the persisted 8000 code point cap."""
        yield EngineThinkingDelta(1, "A" * 5000)
        yield EngineThinkingDelta(1, "B" * 4000)
        yield EngineThinkingDelta(2, "short thought")
        yield EnginePlan(
            title="Long thinking plan",
            summary="Tests thinking bounds.",
            steps=[{"id": "think", "title": "Think long", "detail": None}],
        )
        yield EngineCompleted("Thinking final")

    async def _script_args_long(self) -> AsyncIterator[EngineEvent]:
        """Emit over-limit tool arguments and summary; markers only, not truncated."""
        yield EngineToolCall(
            1,
            "long_args",
            "read",
            '{"file_path":"' + ("P" * 5000) + '"}',
        )
        yield EngineToolResult(
            1,
            "long_args",
            "read",
            False,
            "S" * 2000,
        )
        yield EnginePlan(
            title="Long args plan",
            summary="Tests tool bounds.",
            steps=[{"id": "args", "title": "Long args", "detail": None}],
        )
        yield EngineCompleted("Args final")

    async def _script_orphan_cap(self) -> AsyncIterator[EngineEvent]:
        """Fill 199 items then leave the 200th tool_call unmatched."""
        yield EngineThinkingDelta(1, "one thinking item")
        for index in range(99):
            call_id = f"cap_{index}"
            yield EngineToolCall(1, call_id, "read", '{"file_path":"a"}')
            yield EngineToolResult(1, call_id, "read", False, "ok")
        yield EngineToolCall(1, "orbit_orphan", "read", '{"file_path":"b"}')
        yield EngineToolResult(1, "orbit_orphan", "read", False, "dropped")
        yield EnginePlan(
            title="Cap plan",
            summary="Tests 200-item cap and orphan call.",
            steps=[{"id": "cap", "title": "Cap", "detail": None}],
        )
        yield EngineCompleted("Cap final")

    async def _script_activity_plan(self) -> AsyncIterator[EngineEvent]:
        """Emit thinking/tool activity followed by a valid plan."""
        yield EngineThinkingDelta(1, "planning thought")
        yield EngineThinkingEnd(1)
        yield EngineToolCall(1, "act_r", "read", '{"file_path":"requirements.md"}')
        yield EngineToolResult(1, "act_r", "read", False, "requirements")
        yield EngineToolCall(2, "act_g", "glob", '{"pattern":"*"}')
        yield EngineToolResult(2, "act_g", "glob", False, "files")
        yield EnginePlan(
            title="Activity plan",
            summary="Plan with persisted activity.",
            steps=[{"id": "act", "title": "Activity", "detail": None}],
        )
        yield EngineCompleted("Activity final")

    async def _script_activity_control(self) -> AsyncIterator[EngineEvent]:
        """Emit report_progress/propose_plan tool frames that must stay private."""
        yield EngineToolCall(
            1,
            "ctrl_progress",
            "report_progress",
            '{"stage":"planning","title":"Private"}',
        )
        yield EngineToolResult(
            1,
            "ctrl_progress",
            "report_progress",
            False,
            '{"ok":true}',
        )
        yield EngineToolCall(
            1,
            "ctrl_plan",
            "propose_plan",
            '{"title":"Private plan"}',
        )
        yield EngineToolResult(
            1,
            "ctrl_plan",
            "propose_plan",
            False,
            '{"ok":true}',
        )
        yield EngineToolCall(2, "visible_r", "read", '{"file_path":"a"}')
        yield EngineToolResult(2, "visible_r", "read", False, "visible")
        yield EnginePlan(
            title="Control plan",
            summary="Control tools stay private.",
            steps=[{"id": "ctrl", "title": "Control", "detail": None}],
        )
        yield EngineCompleted("Control final")

    async def _script_activity_sanitize(
        self, request: TurnRequest
    ) -> AsyncIterator[EngineEvent]:
        """Emit activity with secrets and server paths for persistence checks."""
        workspace_path = settings.data_dir / "workspaces" / request.session_id
        secret = ACTIVITY_BACKEND_SECRETS[0]
        yield EngineThinkingDelta(
            1,
            f"thinking {secret} at {workspace_path}/app",
        )
        yield EngineThinkingEnd(1)
        yield EngineToolCall(
            1,
            "sanitize_r",
            "read",
            json.dumps(
                {
                    "file_path": f"{workspace_path}/app/src/App.tsx",
                    "api_key": secret,
                },
            ),
        )
        yield EngineToolResult(
            1,
            "sanitize_r",
            "read",
            False,
            f"summary {secret} /opt/atoms-demo/data/workspaces/x",
        )
        yield EnginePlan(
            title=f"Sanitized {secret}",
            summary=f"Plan at {workspace_path}",
            steps=[
                {
                    "id": "sanitize",
                    "title": f"Read {secret}",
                    "detail": None,
                },
            ],
        )
        yield EngineCompleted("Sanitize final")

    async def _script_planning_default(self, prompt: str) -> AsyncIterator[EngineEvent]:
        """Default planning script: emit a valid plan then complete."""
        yield EnginePlan(
            title=f"Plan for {prompt}",
            summary="A concise default plan for this request.",
            steps=[
                {"id": "inspect", "title": "Inspect requirements", "detail": None},
                {"id": "build", "title": "Build the result", "detail": None},
            ],
        )
        yield EngineCompleted(f"Planned: {prompt}")

    async def _script_default(self, prompt: str) -> AsyncIterator[EngineEvent]:
        """Echo the prompt in a completed outcome."""
        yield EngineDelta("Echo ")
        yield EngineCompleted(f"Echo: {prompt}")
