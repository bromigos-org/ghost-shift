"""No live session waits past the prompt cache's lifetime
(docs/how-it-works.md, "Runs end at push").

A model's prompt cache lives about five minutes from its last use. A
session that sits waiting longer than that (on a tool, a person, CI or a
reviewer) pays for its whole conversation again on its next turn: one
fleet found 31% of all its usage came from caches that expired so. So:

  * A work run ends at push. The writer's process ends when its job does;
    the checks, the tests job, the gate, the push and CI all come after it,
    with no model waiting on them. What must wait (CI, a reviewer) is
    handed to a new short run with a written handoff note.
  * Inside a run, no tool of ours holds the live session longer than
    SAFE_WAIT_SECONDS: a question's wait for its answer, a consult, a call
    to the broker. That leaves a minute of the lifetime for the model's own
    turn around the call. The CLIs' own limit for one tool call,
    TOOL_TIMEOUT_SECONDS, is just past it, so our tool always answers first.
  * What the session did wait is measured (`Waits`): the longest time one
    tool call held it, and how many held it past the lifetime. A tool we do
    not own (a long build in the writer's shell) can still do that; the
    run's record says so.

Standard library only.
"""

from __future__ import annotations

import time

__all__ = ["LIFETIME_SECONDS", "SAFE_WAIT_SECONDS", "TOOL_TIMEOUT_SECONDS", "Waits", "checked", "words"]

# The prompt cache's lifetime: five minutes from its last use (Anthropic's
# default; OpenAI's in-memory cache is the same order).
LIFETIME_SECONDS = 300
# The longest any tool of ours may hold a live session.
SAFE_WAIT_SECONDS = 240
# The CLIs' limit for one MCP tool call (Claude Code's MCP_TOOL_TIMEOUT,
# Codex's tool_timeout_sec): past SAFE_WAIT_SECONDS, under the lifetime.
TOOL_TIMEOUT_SECONDS = 270
MAX_SECONDS = 24 * 3600     # anything longer is not a reading
MAX_OPEN = 64               # tool calls tracked at once


class Waits:
    """How long tool calls held the writer's session, from the CLI's own
    messages (`see`, called with each raw message as it arrives):

      * Claude Code: an assistant message's `tool_use` block, then the user
        message whose `tool_result` names it;
      * Codex: `item.started`, then `item.completed` for the same item;
      * OpenCode: a `tool_use` event, whose part carries its own start and
        end (milliseconds).

    `report()` is {longest, over}: seconds, and calls past the lifetime."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.open: dict = {}
        self.longest = 0
        self.over = 0
        self.calls = 0              # tool calls timed

    def see(self, message) -> None:
        try:
            self._see(message)
        except Exception:  # noqa: BLE001 - a message of another shape is no tool call, never a failure
            return

    def _done(self, seconds) -> None:
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or not 0 <= seconds <= MAX_SECONDS:
            return
        self.calls += 1
        self.longest = max(self.longest, int(seconds))
        if seconds > LIFETIME_SECONDS:
            self.over += 1

    def _start(self, ref) -> None:
        if isinstance(ref, str) and ref and len(self.open) < MAX_OPEN:
            self.open.setdefault(ref, self.clock())

    def _end(self, ref) -> None:
        if isinstance(ref, str) and ref in self.open:
            self._done(self.clock() - self.open.pop(ref))

    def _see(self, message) -> None:
        if not isinstance(message, dict):
            return
        kind = message.get("type")
        if kind in ("assistant", "user"):
            for block in (message.get("message") or {}).get("content") or ():
                if not isinstance(block, dict):
                    continue
                if kind == "assistant" and block.get("type") == "tool_use":
                    self._start(block.get("id"))
                elif kind == "user" and block.get("type") == "tool_result":
                    self._end(block.get("tool_use_id"))
        elif kind in ("item.started", "item.completed"):
            item = message.get("item") if isinstance(message.get("item"), dict) else {}
            if item.get("type") in ("agent_message", "reasoning", "todo_list", "error"):
                return
            (self._start if kind == "item.started" else self._end)(item.get("id"))
        elif kind == "tool_use":
            part = message.get("part") if isinstance(message.get("part"), dict) else {}
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            span = state.get("time") if isinstance(state.get("time"), dict) else {}
            start, end = span.get("start"), span.get("end")
            if all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in (start, end)):
                self._done((end - start) / 1000)

    def report(self) -> dict:
        # A call still open when the run ended held the session until then.
        now = self.clock()
        for started in self.open.values():
            self._done(now - started)
        self.open.clear()
        return {"longest": self.longest, "over": self.over}


def checked(value) -> dict | None:
    """The agent job's `waits`, held to its shape (a model's job wrote
    it): {longest, over} as whole numbers in range, or None."""
    if not isinstance(value, dict) or set(value) != {"longest", "over"}:
        return None
    longest, over = value["longest"], value["over"]
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in (longest, over)):
        return None
    if not 0 <= longest <= MAX_SECONDS or not 0 <= over <= 10000:
        return None
    return {"longest": longest, "over": over}


def words(value) -> str:
    """One sentence for the run record when a tool call held the session
    past the cache's lifetime; '' otherwise."""
    value = checked(value)
    if not value or not value["over"]:
        return ""
    minutes = value["longest"] / 60
    return (f"{value['over']} tool call(s) held the writer's session past the {LIFETIME_SECONDS // 60}-minute prompt-cache lifetime, "
            f"the longest {minutes:.1f} min: its next turn paid for the whole conversation again")
