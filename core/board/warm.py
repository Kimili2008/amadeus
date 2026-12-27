"""The models of one open board, ready before they are needed.

A board has two lanes, each with a client of its own: `hint` for what nobody asked for (pause hints, stage briefs) and `ask` for the
student's questions, so that a question never waits behind a hint. With a local Claude CLI a lane is one process that stays: it is
started and given one tiny turn when the board opens, and every later turn goes to it. An API client has nothing to start. When a lane
fails, the turn goes to the clients behind it, and the lane starts again in the background.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from core.llm.base import ChatMessage
from core.llm.providers.local_worker import Session

READY = "The board is open. Answer with the one word READY."
ROLL = 18       # turns of one conversation; then the next one is started before it is needed (local_worker.MAX_TURNS is 24)


class LaneBusy(Exception):
    """This lane is in use."""


class Lane:
    def __init__(self, name: str, client: Any, topic: str, system: str, behind: Callable[[], list[Any]], log: Callable[[str], Any]) -> None:
        self.name, self.client, self.topic, self.system, self.behind, self.log = name, client, topic, system, behind, log
        self.warm_s: float | None = None        # how long the last start took; None = not ready
        self.turns = 0
        self.closed = False
        self.lock = threading.Lock()
        self.starts = getattr(client, "pool", None) is not None     # a kept local process; anything else has no start

    def start(self) -> None:
        if self.starts and not self.closed:
            threading.Thread(target=self._start, daemon=True, name=f"board-{self.name}-warm").start()

    def _start(self) -> None:
        with self.lock:
            if self.closed or self.warm_s is not None:
                return
            t0 = time.monotonic()
            try:
                self._stream(READY, (), lambda _p: None, 16)
            except Exception as exc:  # noqa: BLE001 - the first turn then starts it
                self.log(f"board: {self.name} lane not started ahead ({type(exc).__name__})")
                return
            self.warm_s, self.turns = round(time.monotonic() - t0, 2), 0
            self.log(f"board: {self.name} lane warm in {self.warm_s} s")

    def _stream(self, text: str, images: tuple[str, ...], push: Callable[[str], Any], max_tokens: int) -> Any:
        msgs = [ChatMessage("system", self.system), ChatMessage("user", text, images=images)]
        stream = getattr(self.client, "stream", None)
        if not callable(stream):
            out = self.client.complete(msgs, json_mode=False, max_tokens=max_tokens)
            push(out.text)
            return out
        return stream(msgs, push, max_tokens=max_tokens, session=Session(self.topic, self.topic, 1, pictures=True))

    def run(self, text: str, images: tuple[str, ...], push: Callable[[str], Any], max_tokens: int = 900, wait: bool = True) -> dict[str, Any]:
        """One turn -> {"model", "warm"}. Raises LaneBusy at once with wait=False. The clients behind are only asked when nothing of
        the answer has been used yet."""
        if not self.lock.acquire(blocking=wait):
            raise LaneBusy
        used = False

        def pushed(piece: str) -> None:
            nonlocal used
            if piece:
                used = True
                push(piece)

        try:
            warm = self.warm_s is not None or not self.starts
            try:
                out = self._stream(text, images, pushed, max_tokens)
                self.turns += 1
                if self.starts and self.warm_s is None:
                    self.warm_s = 0.0           # this turn itself started it
                if self.starts and self.turns >= ROLL:
                    self._again()
                return {"model": out.model, "warm": warm}
            except Exception as exc:  # noqa: BLE001 - LLMError, SDK errors, time limits alike
                self.log(f"board: {self.name} lane failed ({type(exc).__name__})")
                self._again()
                if used:
                    raise
        finally:
            self.lock.release()
        msgs = [ChatMessage("system", self.system), ChatMessage("user", text, images=images)]
        for client in self.behind():
            if client is self.client:
                continue
            try:
                out = client.complete(msgs, json_mode=False, max_tokens=max_tokens)
            except Exception as exc:  # noqa: BLE001
                self.log(f"board: fallback failed ({type(exc).__name__})")
                continue
            push(out.text)
            return {"model": out.model, "warm": False}
        raise RuntimeError("no model answered")

    def _again(self) -> None:
        """The conversation is over; the next one is made ready in the background. The caller holds the lock."""
        self.warm_s = None
        end = getattr(self.client, "end_topic", None)
        if callable(end):
            end()
        self.start()

    def close(self) -> None:
        self.closed, self.warm_s = True, None
        if self.starts:
            self.client.close()


class Tutor:
    """The two lanes of one open board, until it is closed or nobody has touched it for `idle_s`."""

    def __init__(self, sid: str, system: str, make: Callable[[], Any], behind: Callable[[], list[Any]], idle_s: float,
                 log: Callable[[str], Any], gone: Callable[[str], Any]) -> None:  # fmt: skip
        self.sid, self.system, self.idle_s, self.gone = sid, system, idle_s, gone
        self.lanes = {n: Lane(n, make(), f"board {sid} {n}", system, behind, log) for n in ("ask", "hint")}
        self.current: dict[str, str] = {}       # lane -> the request whose answer is still wanted
        self._timer: threading.Timer | None = None
        for lane in self.lanes.values():
            lane.start()
        self.touch()

    def touch(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(self.idle_s, lambda: self.gone(self.sid))
        self._timer.daemon = True
        self._timer.start()

    def run(self, name: str, *a: Any, **k: Any) -> dict[str, Any]:
        """On its own lane; a question takes the other one when its own is still busy with something nobody wants any more."""
        if name == "ask":
            for n in ("ask", "hint"):
                try:
                    return {**self.lanes[n].run(*a, wait=False, **k), "lane": n}
                except LaneBusy:
                    continue
        return {**self.lanes[name].run(*a, **k), "lane": name}

    def close(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self.current.clear()
        for lane in self.lanes.values():
            lane.close()

    def status(self) -> dict[str, Any]:
        return {n: {"ready": x.warm_s is not None or not x.starts, "warm_s": x.warm_s, "turns": x.turns} for n, x in self.lanes.items()}
