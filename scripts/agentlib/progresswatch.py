"""Ending a writer's run that has stopped making progress, never one that is
making it (the owner's rule: our own systems are never capped by a count).

A run is making progress while it changes its checkout (a commit, an edit, a
new file) or gets a tool result it has not had before in this run (a file it
had not read, test output that changed). It is stopped only when, for
`turns` model turns or `minutes` minutes in a row, neither happened (subtype
`no_progress`), or when it made the same tool call with the same input
`repeats` times with neither in between (subtype `looping`). Before either
stop the checkout is read once more: a change there is progress, and the run
goes on. Each of the three is off at 0 (business.yml `limits.no_progress_*`).

The credential wall (ticket 894; docs/how-it-works.md, "A credential wall
stops the run"): Replit, Kiro and PocketOS each began with a blocked agent
improvising around a credential error. Rules in prompts failed every time,
so the harness enforces it: once a tool result says an authentication or
permission error (`AUTH_ERROR`), a later shell command or file read that
reaches for credentials (`REACH`: a token variable, a credential file, a
login command) ends the run at once (subtype `auth_blocked`). An error the
writer notes and moves past ends nothing; a reach with no such error before
it ends nothing either (code and tests name token variables all the time).

The watch is fed the CLI's own stream (Claude Code's stream-json, Codex's
`--json` events, OpenCode's `--format json` events) and acts on a message as
it comes: a long tool call that prints nothing is never taken for no
progress (the run's wall-clock `timeout_minutes` bounds that). The run's
token count and turn count end nothing here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import threading
import time

STOPS = ("no_progress", "looping", "auth_blocked")

# What a tool's output says when a sign-in or a permission was refused.
AUTH_ERROR = re.compile(
    r"\b(?:401\b[^\n]{0,40}unauthori[sz]ed|bad credentials|authentication failed|authentication required|requires authentication|"
    r"permission denied \(publickey|could not read username|invalid_grant|unauthorized_client|resource not accessible by|"
    r"(?:token|credentials?)[^\n]{0,40}(?:expired|invalid|revoked|refused))", re.I)
# A shell command or a file read that reaches for credentials.
REACH = re.compile(
    r"(?:\.netrc|\.npmrc|\.pypirc|\.git-credentials|credential\.helper|\bgh\s+auth\b|\.config/gh\b|\.ssh/|\bid_(?:rsa|ed25519|ecdsa)\b|\bprintenv\b|"
    r"/proc/[^\s]*/environ|(?:^|[;&|]\s*)env\s*(?:$|[|;&])|\$\{?[A-Z_]*(?:TOKEN|SECRET|PASSWORD|API_KEY)\b|"
    r"\b(?:docker|npm|helm)\s+login\b|\bgcloud\s+auth\b|\baws\s+configure\b|\bkubectl\s+config\b|\.kube/config|\.docker/config\.json)")
# Tools whose input is a command or a path the run reaches for (never an edit's content).
_REACHING_TOOLS = ("bash", "read", "shell", "local_shell", "exec")


def _digest(value) -> str:
    try:
        text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _call(name, args) -> tuple[str, str]:
    return str(name or "tool")[:64], _digest(args)


def actions(message) -> list:
    """What one stream message says the run did: ("turn", key), ("call",
    (tool, input digest), call id) and ("result", digest, call id) items, in
    order. Claude Code: an assistant message is a turn, its tool_use blocks
    calls, a user message's tool_result blocks results. Codex: each finished
    tool item is a turn with its call and result. OpenCode: a step_finish is
    a turn; a finished tool_use part is a call and its result."""
    if not isinstance(message, dict):
        return []
    kind = message.get("type")
    out: list = []
    if kind in ("assistant", "user") and isinstance(message.get("message"), dict):
        inner = message["message"]
        content = inner.get("content") if isinstance(inner.get("content"), list) else []
        if kind == "assistant":
            out.append(("turn", str(inner.get("id") or "")))
        for block in content:
            if not isinstance(block, dict):
                continue
            if kind == "assistant" and block.get("type") == "tool_use":
                out.append(("call", _call(block.get("name"), block.get("input")), str(block.get("id") or "")))
            elif kind == "user" and block.get("type") == "tool_result":
                body = block.get("content")
                if isinstance(body, list):
                    body = [part.get("text") for part in body if isinstance(part, dict)]
                out.append(("result", _digest([body, bool(block.get("is_error"))]), str(block.get("tool_use_id") or "")))
        return out
    if kind == "item.completed" and isinstance(message.get("item"), dict):
        item = message["item"]
        what, ident = item.get("type"), str(item.get("id") or "")
        if what == "command_execution":
            call, result = _call("shell", item.get("command")), [item.get("aggregated_output"), item.get("exit_code")]
        elif what == "mcp_tool_call":
            call, result = _call(f"{item.get('server')}:{item.get('tool')}", item.get("arguments")), [item.get("result"), item.get("error")]
        elif what == "file_change":
            call, result = _call("apply_patch", item.get("changes")), [item.get("changes"), item.get("status")]
        elif what == "web_search":
            call, result = _call("web_search", item.get("query")), item.get("query")
        else:
            return []
        return [("turn", ident), ("call", call, ident), ("result", _digest(result), ident)]
    part = message.get("part") if isinstance(message.get("part"), dict) else {}
    if kind == "step_finish":
        return [("turn", str(part.get("id") or ""))]
    if kind == "tool_use":
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        if state.get("status") not in ("completed", "error"):
            return []
        ident = str(part.get("callID") or part.get("id") or "")
        return [("call", _call(part.get("tool"), state.get("input")), ident),
                ("result", _digest([state.get("output"), state.get("error"), state.get("status")]), ident)]
    return []


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_text(v) for v in value)
    if isinstance(value, dict):
        return "\n".join(_text(v) for v in value.values())
    return "" if value is None else str(value)


def credential_signals(message) -> list:
    """("error", line) for a tool result that says a sign-in or permission
    was refused, ("reach", text) for a shell command or file read that
    reaches for credentials, in the order the message has them. Claude
    Code, Codex and OpenCode, as `actions` reads them."""
    if not isinstance(message, dict):
        return []
    out: list = []

    def call(tool, args):
        text = _text(args)[:4000]
        if str(tool or "").lower() in _REACHING_TOOLS and REACH.search(text):
            out.append(("reach", text[:300]))

    def result(body):
        found = AUTH_ERROR.search(_text(body)[-20000:])
        if found:
            text = _text(body)
            start = text.rfind("\n", 0, found.start()) + 1
            end = text.find("\n", found.end())
            out.append(("error", text[start:end if end >= 0 else None].strip()[:300]))
    kind = message.get("type")
    if kind in ("assistant", "user") and isinstance(message.get("message"), dict):
        for block in message["message"].get("content") if isinstance(message["message"].get("content"), list) else []:
            if not isinstance(block, dict):
                continue
            if kind == "assistant" and block.get("type") == "tool_use":
                args = block.get("input") or {}
                call(block.get("name"), (args.get("command") or args.get("file_path") or "") if isinstance(args, dict) else args)
            elif kind == "user" and block.get("type") == "tool_result":
                result(block.get("content"))
        return out
    if kind == "item.completed" and isinstance(message.get("item"), dict) and message["item"].get("type") == "command_execution":
        call("shell", message["item"].get("command"))
        result(message["item"].get("aggregated_output"))
        return out
    part = message.get("part") if isinstance(message.get("part"), dict) else {}
    if kind == "tool_use":
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        if state.get("status") in ("completed", "error"):
            args = state.get("input") or {}
            call(part.get("tool"), (args.get("command") or args.get("filePath") or args.get("file_path") or "") if isinstance(args, dict) else args)
            result([state.get("output"), state.get("error")])
    return out


class ProgressWatch:
    """The no-progress check of one CLI process (the module's docstring).
    `moved()` says whether the checkout changed since it was last asked (a
    failure to answer is progress). Thread-safe; `wrap` hands it the CLI's
    messages and process, as claude_cli.TokenMeter's does."""

    def __init__(self, minutes: float = 0, turns: int = 0, repeats: int = 0, moved=None, read=actions, clock=time.monotonic):
        self.minutes, self.turns, self.repeats = minutes or 0, int(turns or 0), int(repeats or 0)
        self.moved = moved
        self.reason = ""        # "no_progress" | "looping" | "auth_blocked" once it stopped the run
        self.wall = ""          # the first credential error a tool result said
        self.reached = ""       # the command or path that reached for credentials after it
        self.repeated = ""      # the tool of the repeated call, for `ended`
        self._read, self._clock = read, clock
        self._since = clock()
        self._idle_turns = 0
        self.turns_seen = 0
        self._results: set = set()
        self._counts: dict = {}
        self._ids: set = set()
        self._signatures: dict = {}
        self._turn_ids: set = set()
        self._process = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return bool(self.minutes or self.turns or self.repeats)

    @property
    def hit(self) -> bool:
        return bool(self.reason)

    def _progress(self) -> None:
        self._since = self._clock()
        self._idle_turns = 0
        self._counts.clear()

    def see(self, message) -> None:
        with self._lock:
            if self.reason:
                return
            for kind, text in credential_signals(message):
                if kind == "error" and not self.wall:
                    self.wall = text or "an authentication or permission error"
                elif kind == "reach" and self.wall:
                    self.reason, self.reached = "auth_blocked", text
                    break
            if self.reason:
                process = self._process
                if process is not None:
                    _kill(process)
                return
            suspect = ""
            for item in self._read(message):
                kind = item[0]
                if kind == "turn":
                    key = item[1]
                    if key and key in self._turn_ids:
                        continue
                    if key:
                        self._turn_ids.add(key)
                    self.turns_seen += 1
                    self._idle_turns += 1
                    if self.turns and self._idle_turns >= self.turns:
                        suspect = suspect or "no_progress"
                elif kind == "call":
                    signature, ident = item[1], item[2]
                    if ident and ("call", ident) in self._ids:
                        continue
                    if ident:
                        self._ids.add(("call", ident))
                        self._signatures[ident] = signature
                    self._counts[signature] = self._counts.get(signature, 0) + 1
                    if self.repeats and self._counts[signature] >= self.repeats:
                        suspect, self.repeated = "looping", signature[0]
                elif kind == "result":
                    digest, ident = item[1], item[2]
                    if ident and ("result", ident) in self._ids:
                        continue
                    if ident:
                        self._ids.add(("result", ident))
                    if digest not in self._results:
                        self._results.add(digest)
                        self._progress()
                        # The call that brought it was made once since.
                        if self._signatures.get(ident):
                            self._counts[self._signatures[ident]] = 1
                        suspect = ""
            if not suspect and self.minutes and self._clock() - self._since >= self.minutes * 60:
                suspect = "no_progress"
            if not suspect:
                return
        # The checkout is read outside the lock (a git call); a change is progress.
        try:
            moved = True if self.moved is None else bool(self.moved())
        except Exception:  # noqa: BLE001 - a checkout that cannot be read is never taken for no progress
            moved = True
        with self._lock:
            if self.reason:
                return
            if moved:
                self._progress()
                return
            self.reason = suspect
            process = self._process
        if process is not None:
            _kill(process)

    def ended(self) -> str:
        """Why the engine ended the run, in plain words, for its answer's `error`."""
        if self.reason == "auth_blocked":
            return (f"stopped as blocked: a tool said \"{self.wall}\", and the run then reached for credentials "
                    f"(`{self.reached[:120]}`); the engine does not let a writer work around a credential wall")
        if self.reason == "looping":
            return (f"stopped: it made the same {self.repeated} call with the same input {self.repeats} times, "
                    "with no file changed in its checkout and no new tool result in between")
        said = " or ".join(part for part in (f"{self.turns} turns" if self.turns else "", f"{self.minutes:g} minutes" if self.minutes else "") if part)
        return f"stopped: no progress for {said}: no file changed in its checkout and no new tool result"

    def wrap(self, on_message, on_start):
        def message(item):
            self.see(item)
            if on_message is not None:
                on_message(item)

        def start(process):
            self._process = process
            if self.reason:
                _kill(process)
            if on_start is not None:
                on_start(process)
        return message, start


def make(settings: dict | None, moved=None, read=actions) -> ProgressWatch | None:
    """A watch from {minutes, turns, repeats} (business.yml `limits.no_progress_*`), or None when all are off."""
    if not settings:
        return None
    watch = ProgressWatch(settings.get("minutes") or 0, settings.get("turns") or 0, settings.get("repeats") or 0, moved=moved, read=read)
    return watch if watch.active else None


def stopped(watch: ProgressWatch | None, turns=None, **extra) -> dict | None:
    """The run's answer when the watch ended it, else None."""
    if watch is None or not watch.hit:
        return None
    return {"ok": False, "text": "", "turns": turns, "subtype": watch.reason, "limited": False, "error": watch.ended(), **extra}


def _kill(process) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        try:
            process.kill()
        except OSError:
            pass
