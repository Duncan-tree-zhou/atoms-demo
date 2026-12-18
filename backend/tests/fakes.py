"""Deterministic fake generation engine for backend tests."""

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator, Callable

from atoms_backend.services.engine import (
    EngineCancelled,
    EngineCompleted,
    EngineDelta,
    EngineError,
    EngineEvent,
    TurnRequest,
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
            request.prompt,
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

    def _select_script(
        self,
        prompt: str,
        release_event: asyncio.Event,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[EngineEvent]:
        """Select the script generator for a prompt."""
        exact: dict[str, Callable[[], AsyncIterator[EngineEvent]]] = {
            "hello": self._script_hello,
            "final-only": lambda: self._script_completed("Authoritative final"),
            "empty": self._script_empty,
            "whitespace": lambda: self._script_completed("   \n"),
            "slow": self._script_slow,
        }
        if prompt in exact:
            return exact[prompt]()
        if prompt.startswith("error:"):
            return self._script_error(prompt)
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

    async def _script_default(self, prompt: str) -> AsyncIterator[EngineEvent]:
        """Echo the prompt in a completed outcome."""
        yield EngineDelta("Echo ")
        yield EngineCompleted(f"Echo: {prompt}")
