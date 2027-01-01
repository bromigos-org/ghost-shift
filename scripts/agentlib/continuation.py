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

The contract's checks (ticket 1880; docs/how-it-works.md, "The contract's
checks before the run ends"). When the run has ended on its own, the work job
runs the `check:` lines of the writer's OUT/acceptance.md on a fresh clone of
its commits, with the tests job's own code (scripts/work.py
`contract_precheck`). If lines the system can judge fail, the session goes on
with all of them and their output (`fix_contract`), while its context is
still there, instead of a send-back and a new round; the lines are then run
once more, and it goes on a last time. What fails after that goes to the
system's checks as before. In a fix round the lines are those of the contract
the attempt began with, which the writer may not change (since 2026-12-27:
before, only OUT/acceptance.md was read, which a fix round does not have, and
21 of the 35 runs the tests job refused in the 25 hours before were fix rounds
whose writer had been told nothing).

The hand-over's form, at most MAX_HANDOVER_FIXES times (docs/how-it-works.md,
"When the work belongs in another repository"). A run that wrote
OUT/other-repo.json stopped on purpose, and yet its file may be refused for
its form alone, which it would never hear: in the two days to 24 December
2026, 15 of 28 hand-overs were, and their tickets started 21 more times. So
the work job reads the file with the finish job's own code, and the session
gets every fault back while it can still correct it (`fix_handover`).

Standard library only.
"""

from __future__ import annotations

import os
import time

__all__ = ["Todos", "keep_going", "message", "MAX_CONTINUES", "MAX_STALLS", "fix_contract", "contract_message", "fix_once", "Budget", "MAX_CHECK_TURNS", "fix_handover",
           "MAX_HANDOVER_FIXES"]

MAX_CONTINUES = 5
MAX_STALLS = 3
# A continuation is not started with less of the job's time than this left.
MIN_SECONDS_LEFT = 300
MAX_LISTED = 12
OPEN = ("pending", "in_progress")
STOPPED_ON_PURPOSE = ("blocked.md", "other-repo.json", "no-pr.md", "done-already.md")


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
    return why_ended(result, out_dir, deadline, now)


def why_ended(result: dict, out_dir: str, deadline: float, now: float, purpose: bool = True) -> str:
    """Why this run may not be resumed, whatever is left to do, in fixed
    words, or "" when it ended on its own with time to go on. `purpose`
    False: a run that stopped on purpose may go on too (`fix_handover`)."""
    if result.get("limited"):
        return "limited"
    if result.get("killed"):
        return "killed"
    if result.get("subtype") in ("timeout", "error_max_turns", "token_limit", "no_progress", "looping", "auth_blocked"):
        return result.get("subtype")
    if result.get("stopped"):
        return "stopped"
    if not result.get("session_id"):
        return "no_session"
    if purpose and any(os.path.exists(os.path.join(out_dir, name)) for name in STOPPED_ON_PURPOSE):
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


MAX_CONTRACT_OUTPUT = 3000
# The other failing lines beside the first, and how much of each one's output is shown.
MAX_MORE_LINES = 5
MAX_MORE_OUTPUT = 1000
# How often the contract's lines may send one session on; the check turns of a session together stay MAX_CHECK_TURNS.
MAX_CONTRACT_FIXES = 2
JUDGED_AFTER = "After you stop, the clean runner runs the same lines again and decides."
# What `fix_contract` records when the checks ran (anything else: why they did not).
CONTRACT_RAN = ("no_failing_line", "resumed")
_FENCE = "~~~~"


def _failed_line(row: dict, output_chars: int) -> list[str]:
    """One failed line as the message shows it: its check, its pass condition, its exit, and the end of its output as fenced data."""
    code = row.get("exit")
    return [
        f"- line {row.get('n')}: check: {str(row.get('check') or '')[:400]}",
        f"- pass: {str(row.get('pass') or '')[:400]}",
        f"- exit: {code if code is not None else 'none (it did not finish)'}",
        "Its output (the end of it, as data):",
        _FENCE, str(row.get("output") or "")[-output_chars:].replace(_FENCE, "~ ~ ~ ~"), _FENCE,
    ]


def contract_message(failing: dict) -> str:
    """The message sent when contract lines failed before the run ended: each
    line, its pass condition, its exit and the end of its output (the first
    one's, then `more`'s, shorter). The output is the writer's own command's:
    data, fenced. `carried`: the contract is the one the attempt began with,
    which this writer may not change."""
    if failing.get("fault"):
        return "\n".join([
            f"Before your run ends, the system read your OUT/{failing.get('file')}. It can't be kept: {failing['fault']}.",
            "Shorten it now, while you have the context: one line for each behaviour and its check, nothing said twice, no account of how you did it "
            "(that belongs in OUT/pr-body.md). Don't drop a part the issue asks for. Left as it is, the reviewer gets no contract of yours.",
            f"Then finish as your instructions say. {JUDGED_AFTER}",
        ])
    cannot = str(failing.get("cannot") or "")[:400]
    rewrite = ("This line cannot pass as written: " + cannot + ". Rewrite it in your OUT/acceptance.md now, while the contract is still "
               "yours: after this round it is carried as it stands, and a fix round's writer may not change it.") if cannot else ""
    if failing.get("holds"):
        # The line holds on these commits; only its words cannot hold once a fix round carries it.
        return "\n".join([
            "Before your run ends, the system read the `check:` lines of your OUT/acceptance.md. This one holds now, but not as written "
            "once a fix round carries it:",
            f"- line {failing.get('n')}: check: {str(failing.get('check') or '')[:400]}",
            f"- pass: {str(failing.get('pass') or '')[:400]}",
            rewrite,
            f"Then finish as your instructions say. {JUDGED_AFTER}",
        ])
    more = [part for row in (failing.get("more") or [])[:MAX_MORE_LINES] for part in _failed_line(row, MAX_MORE_OUTPUT)]
    unshown = int(failing.get("unshown") or 0) + max(0, len(failing.get("more") or []) - MAX_MORE_LINES)
    if unshown:
        more.append(f"{unshown} more line(s) failed too and are not shown: run every `check:` line yourself on a clean clone.")
    if failing.get("carried"):
        return "\n".join([
            "Before your run ends, the system ran the `check:` lines of the acceptance contract this work is judged by on a fresh clone of "
            f"your commits, the way the clean runner will after you stop. {'These' if more else 'This one'} failed:",
            *_failed_line(failing, MAX_CONTRACT_OUTPUT), *more,
            "Fix it now, while you have the context: the change, never the contract, which is carried as it stands. A clean clone has only "
            "what you committed, so commit everything the check needs. If no commit of yours can make a line pass (for example, it compares "
            "with an old commit and the default branch's own changes are in between), stop on purpose instead: write OUT/blocked.md naming the "
            "line and why, and commit nothing more. It goes to the Lead, who can change the line; as it stands the clean runner sends the work back "
            f"for it again. Otherwise finish as your instructions say. {JUDGED_AFTER}",
        ])
    return "\n".join([
        "Before your run ends, the system ran the `check:` lines of your OUT/acceptance.md on a fresh clone of your commits, "
        f"the way the clean runner will after you stop. {'These' if more else 'This one'} failed:",
        *_failed_line(failing, MAX_CONTRACT_OUTPUT),
        *([rewrite] if rewrite else []),
        *more,
        "Fix it now, while you have the context: the code, or the check line if it is the line that is wrong. A clean clone has only "
        "what you committed, so commit everything the check needs. If the line cannot pass on a clean machine, say why in the contract. "
        f"Then finish as your instructions say. {JUDGED_AFTER}",
    ])


def fix_contract(call, result: dict, out_dir: str, deadline: float, check, clock=time.time, stopped=lambda: False,
                 budget: "Budget | None" = None) -> tuple[dict, dict]:
    """When the run ended on its own (`why_ended`), run the contract's
    checks (`check()`: the first failing line the system can judge, {n,
    check, pass, exit, output, more}, or None) and, if one failed, go on in
    the same session with `contract_message`; then once more, at most
    MAX_CONTRACT_FIXES times and only while the session has a check turn
    left. `call(text, resume=session_id, timeout=s)` runs the CLI once more.
    Returns (the run's result, merged; the record: {contract_precheck, and
    for a failing line contract_line, contract_turns, and once the lines were
    run a second time contract_again: what that found}). The check never
    fails the run: an error in it is recorded and the run ends as it would
    have."""
    out: dict = {}
    for fix in range(MAX_CONTRACT_FIXES):
        if fix and budget is not None and budget.left <= 0:
            break    # nothing could follow from what it finds, and the lines may take minutes
        result, record = fix_once(call, result, out_dir, deadline, check, contract_message, clock=clock, stopped=stopped, nothing="no_failing_line",
                                  budget=budget)
        if fix:
            out["contract_again"] = record["state"]
            out["contract_turns"] += record.get("turns", 0)
        else:
            out["contract_precheck"] = record["state"]
            if "found" in record:
                out.update(contract_line=record["found"].get("n"), contract_turns=record["turns"])
                if record["found"].get("cannot"):
                    # A line that cannot pass as written once a fix round carries it (contract.cannot_hold): "held" when it holds now.
                    out["contract_cannot"] = "held" if record["found"].get("holds") else "failed"
        if record["state"] != "resumed":
            break
    return result, out


class Budget:
    """How many more times the checks before hand-in may send one session on, between them: the hand-over file's,
    the check before hand-in's, the stand-in question's, the contract's and the tests-on-the-base check's (MAX_CHECK_TURNS). Each takes one
    turn when it goes on; past the last, a finding is recorded as `capped` and the session ends as it would have."""

    def __init__(self, most: int | None = None):
        self.left = MAX_CHECK_TURNS if most is None else most

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left -= 1
        return True


def fix_once(call, result: dict, out_dir: str, deadline: float, check, words, clock=time.time, stopped=lambda: False,
             nothing: str = "nothing_found", purpose: bool = True, budget: Budget | None = None) -> tuple[dict, dict]:
    """One check before the run ends, and one more turn of the same session
    when it finds something: when the run ended on its own (`why_ended`),
    `check()` gives a finding (a dict) or None; with a finding and time
    left, `call(words(finding), resume=session_id, timeout=s)`. Returns (the
    run's result, merged; {state, and with a finding: found, turns}): state
    is why it did not go on, `nothing`, an `error:<type>` of the check
    (never a failure of the run), or `resumed`."""
    why = "stopped" if stopped() else why_ended(result, out_dir, deadline, clock(), purpose)
    if why:
        return result, {"state": why}
    try:
        found = check()
    except Exception as error:  # noqa: BLE001 - a check before the end is a help, never a new way to fail
        return result, {"state": f"error:{type(error).__name__}"}
    if not found:
        return result, {"state": nothing}
    record = {"state": "", "found": found, "turns": 0}
    why = "stopped" if stopped() else ("no_time" if deadline - clock() < MIN_SECONDS_LEFT else "")
    if not why and budget is not None and not budget.take():
        why = "capped"
    if why:
        record["state"] = why
        return result, record
    again = call(words(found), resume=result["session_id"], timeout=int(max(60, deadline - clock() - 60)))
    record.update(state="resumed", turns=again.get("turns") if isinstance(again.get("turns"), int) else 0)
    return _merged([result, again]), record


MAX_HANDOVER_FIXES = 2
# The turns all checks before hand-in may add to one session, together (Budget; 2026-12-24: four checks, up to five turns).
MAX_CHECK_TURNS = 2


def fix_handover(call, result: dict, out_dir: str, deadline: float, check, words, clock=time.time, stopped=lambda: False,
                 budget: Budget | None = None) -> tuple[dict, dict]:
    """The run's own hand-over file, read before the run ends: while
    `check()` finds something wrong with it, on in the same session with
    `words(finding)`, at most MAX_HANDOVER_FIXES times. Stopping on purpose
    is no reason not to: the file is what the run stopped for. Returns (the
    run's result, merged; {handover, and once it went on: handover_fixes,
    handover_turns}): `handover` is "ok" when nothing is wrong with it in the
    end, else "refused:<why it did not go on>", or `error:<type>`."""
    fixes = turns = 0
    while True:
        result, one = fix_once(call, result, out_dir, deadline, check if fixes < MAX_HANDOVER_FIXES else lambda: None, words, clock=clock,
                               stopped=stopped, nothing="ok", purpose=False, budget=budget)
        if one["state"] != "resumed":
            break
        fixes, turns = fixes + 1, turns + one["turns"]
    state = one["state"]
    if not state.startswith("error:"):
        try:
            state = "ok" if not check() else "refused:" + ("cap" if state == "ok" else state)
        except Exception as error:  # noqa: BLE001 - as in fix_once: never a new way to fail
            state = f"error:{type(error).__name__}"
    return result, {"handover": state, **({"handover_fixes": fixes, "handover_turns": turns} if fixes else {})}
