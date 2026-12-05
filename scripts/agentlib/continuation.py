"""A writer keeps going while its own todo list has open items
(docs/how-it-works.md, "Open todos").

A coding CLI sometimes ends its run with items of its own todo list still
open, and the attempt is spent. When Claude Code or Codex stops so, the work
job goes on in the same session with one short message naming what is still
open, as the lab's OpenCode layer already does inside OpenCode (harness/
opencode-layer, behaviour A1). This is code, not prompt text: no prompt says
to keep going.

  * The todo list is whatever the model last wrote with its own tool:
    Claude Code's `TodoWrite` (`todos: [{content, status}]`, status pending,
    in_progress, completed, cancelled) and Codex's plan (an item of type
    `todo_list`, `items: [{text, completed}]`), read from the CLI's own
    stream of messages as they pass.
  * It goes on only when the run ended on its own (not a limit, a timeout, a
    kill or an owner's stop), no OUT file says it stopped on purpose
    (`blocked.md`, `no-pr.md`, `done-already.md`), the session can be
    resumed, items are open, and enough of the job's time is left.
  * At most MAX_CONTINUES times a run, and never after MAX_STALLS in a row
    that did nothing: no tool call and no change to the list.
  * Every continuation, and why it stopped, is in the run's record
    (`continued`, `continue_stopped`, `continue_turns`).

Standard library only.
"""

from __future__ import annotations

import os
import time

__all__ = ["Todos", "keep_going", "message", "MAX_CONTINUES", "MAX_STALLS"]

MAX_CONTINUES = 5
MAX_STALLS = 3
# A continuation is not started with less of the job's time than this left.
MIN_SECONDS_LEFT = 300
MAX_LISTED = 12
OPEN = ("pending", "in_progress")
STOPPED_ON_PURPOSE = ("blocked.md", "no-pr.md", "done-already.md")


class Todos:
    """The model's own todo list, and how much it did, from the CLI's
    messages (`see`, called with each raw message as it arrives)."""

    def __init__(self):
        self.items: list = []           # [(text, status)]
        self.activity = 0               # tool calls seen, and list changes

    def see(self, message) -> None:
        try:
            self._see(message)
        except Exception:  # noqa: BLE001 - a message of another shape is no todo list, never a failure
            return

    def _see(self, message) -> None:
        if not isinstance(message, dict):
            return
        # Claude Code (stream-json): an assistant message's tool calls.
        body = message.get("message") if isinstance(message.get("message"), dict) else None
        if message.get("type") == "assistant" and body is not None:
            for block in body.get("content") or ():
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                self.activity += 1
                if block.get("name") == "TodoWrite" and isinstance((block.get("input") or {}).get("todos"), list):
                    self._replace([(str(t.get("content") or ""), str(t.get("status") or "pending"))
                                   for t in block["input"]["todos"] if isinstance(t, dict)])
            return
        # Codex (exec --json): items as they start, change and finish.
        item = message.get("item") if isinstance(message.get("item"), dict) else None
        if item is not None and str(message.get("type") or "").startswith("item."):
            if item.get("type") == "todo_list" and isinstance(item.get("items"), list):
                self._replace([(str(t.get("text") or ""), "completed" if t.get("completed") else "pending")
                               for t in item["items"] if isinstance(t, dict)])
            elif message.get("type") == "item.completed" and item.get("type") not in ("agent_message", "reasoning"):
                self.activity += 1

    def _replace(self, items: list) -> None:
        if items != self.items:
            self.activity += 1
        self.items = items

    def open(self) -> list:
        return [(text, status) for text, status in self.items if status in OPEN]


def message(open_items: list) -> str:
    """The one message a continuation sends: what is still open, in the
    model's own words, and what to do with each."""
    shown = open_items[:MAX_LISTED]
    lines = ["Your todo list still has open items:"]
    lines += [f"- [{status.replace('_', ' ')}] {text[:200]}" for text, status in shown]
    if len(open_items) > len(shown):
        lines.append(f"- and {len(open_items) - len(shown)} more")
    lines.append("Take the next one now, and mark each completed in the list when it is done. If one cannot be done, mark it cancelled "
                 "and say why. If the work is finished and the list is out of date, bring the list up to date and finish as your "
                 "instructions say.")
    return "\n".join(lines)


def _merged(results: list) -> dict:
    """One result for the run: the last continuation's state, with every
    part's turns and tokens added up."""
    last = dict(results[-1])
    turns = [r.get("turns") for r in results if isinstance(r.get("turns"), int)]
    last["turns"] = sum(turns) if turns else last.get("turns")
    tokens = {}
    for r in results:
        for key, value in (r.get("tokens") or {}).items() if isinstance(r.get("tokens"), dict) else ():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                tokens[key] = tokens.get(key, 0) + value
    if tokens:
        last["tokens"] = tokens
    if results[0].get("usage_before") and not last.get("usage_before"):
        last["usage_before"] = results[0]["usage_before"]
    return last


def why_not(result: dict, todos: Todos, out_dir: str, deadline: float, now: float) -> str:
    """Why this run does not go on, in fixed words, or "" when it may."""
    if not todos.open():
        return "no_open_todos"
    if result.get("limited"):
        return "limited"
    if result.get("killed"):
        return "killed"
    if result.get("subtype") in ("timeout", "error_max_turns"):
        return result.get("subtype")
    if result.get("stopped"):
        return "stopped"
    if not result.get("session_id"):
        return "no_session"
    if any(os.path.exists(os.path.join(out_dir, name)) for name in STOPPED_ON_PURPOSE):
        return "stopped_on_purpose"
    if deadline - now < MIN_SECONDS_LEFT:
        return "no_time"
    return ""


def keep_going(call, result: dict, todos: Todos, out_dir: str, deadline: float, clock=time.time, stopped=lambda: False) -> tuple[dict, dict]:
    """Go on in the same session while the model's todo list has open items
    (the module's docstring). `call(text, resume=session_id, timeout=s)`
    runs the CLI once more. Returns (the run's result, merged; the record:
    {continued, continue_stopped, continue_turns})."""
    results, continued, stalls = [result], 0, 0
    while True:
        last = results[-1]
        why = "stopped" if stopped() else why_not(last, todos, out_dir, deadline, clock())
        if not why and continued >= MAX_CONTINUES:
            why = "cap"
        if not why and stalls >= MAX_STALLS:
            why = "no_progress"
        if why:
            break
        before = todos.activity
        continued += 1
        results.append(call(message(todos.open()), resume=last["session_id"], timeout=int(max(60, deadline - clock() - 60))))
        stalls = 0 if todos.activity > before else stalls + 1
    merged = _merged(results)
    extra = [r.get("turns") for r in results[1:] if isinstance(r.get("turns"), int)]
    return merged, {"continued": continued, "continue_stopped": why, "continue_turns": sum(extra) if extra else 0}
