"""A run that went quiet while its engine still runs (docs/shift-doctor.md,
"Silent waits").

On 2026-12-03 two ghost runs sat for their whole time limit printing
nothing: one behind a prompt nobody could see, one on a test that never
ended. The engine's process was alive and the job looked busy. `QuietWatch`
runs beside the engine (Claude Code, Codex, OpenCode) in a ghost's run or a
scheduled job: it is shown every message of the engine's output
(`see`) and the engine's process (`attach`), and once the process has
printed nothing for QUIET_SECONDS while it is still running it tells the
account broker, with the run's session grant, every REPORT_SECONDS while
the quiet lasts (`POST /v1/session/quiet`): for how long, and the step the
engine was on (its last tool call: the tool's name and its description or
the first words of its command, scrubbed of secrets). In a ghost's run it is
fed the live transcript's lines (`add`, already scrubbed, agentlib/
transcript.py), one more reader of `claims.Tee`; without an attached
process, the engine counts as running from `start` to `close`. When output comes
again it says so once (`quiet_seconds: 0`). The broker keeps the newest
per grant and lists the quiet runs in its observe answer; the shift
doctor's `silent_waits` check flags each (agentlib/doctor.py).

It never stops or changes the run, and never sends output. Without a
grant it does nothing. Standard library only.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request

from . import scrub

__all__ = ["QuietWatch", "step_of", "load_grant", "QUIET_SECONDS", "REPORT_SECONDS", "MAX_STEP"]

QUIET_SECONDS = 15 * 60
REPORT_SECONDS = 60
MAX_STEP = 160
TIMEOUT_SECONDS = 10


def load_grant(path: str) -> dict | None:
    """The run's session grant (`url`, `grant`), or None: no watch without it."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if (not isinstance(data, dict) or not isinstance(data.get("grant"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", data["grant"])
            or not isinstance(data.get("url"), str) or not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?", data["url"])):
        return None
    return {"url": data["url"], "grant": data["grant"]}


def _words(value, most: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= most else text[: most - 1] + "…"


def _tool_words(name: str, args) -> str:
    args = args if isinstance(args, dict) else {}
    detail = args.get("description") or args.get("command") or args.get("file_path") or args.get("filePath") or args.get("pattern") or ""
    if isinstance(detail, list):
        detail = " ".join(str(part) for part in detail)
    return f"{name}: {detail}" if detail else name


def step_of(message) -> str:
    """The step an engine message starts, or '': a tool call of Claude Code
    (`assistant` content `tool_use`), Codex (`item.started` of a command or a
    tool) or OpenCode (`tool_use`)."""
    if not isinstance(message, dict):
        return ""
    kind = message.get("type")
    if kind == "assistant":
        content = (message.get("message") or {}).get("content")
        for part in reversed(content if isinstance(content, list) else []):
            if isinstance(part, dict) and part.get("type") == "tool_use":
                return _tool_words(str(part.get("name") or "tool"), part.get("input"))
        return ""
    if kind == "item.started":
        item = message.get("item") if isinstance(message.get("item"), dict) else {}
        if item.get("type") == "command_execution":
            return _tool_words("command", {"command": item.get("command")})
        if item.get("type") in ("mcp_tool_call", "web_search", "file_change"):
            return _tool_words(str(item.get("tool") or item.get("type")), item.get("arguments"))
        return ""
    if kind == "tool_use":
        part = message.get("part") if isinstance(message.get("part"), dict) else {}
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        return _tool_words(str(part.get("tool") or "tool"), state.get("input"))
    return ""


class QuietWatch:
    def __init__(self, grant: dict | None, phase: str, post=None, clock=time.monotonic, wait=None,
                 quiet_seconds: float = QUIET_SECONDS, report_seconds: float = REPORT_SECONDS, secrets=()):
        self.grant, self.phase = grant, _words(phase, 40)
        self.post = post or self._post
        self.clock = clock
        self.quiet_seconds, self.report_seconds = quiet_seconds, report_seconds
        self.secrets = tuple(s for s in secrets if s)
        self.process = None
        self.last = clock()
        self.step = ""
        self.reported = False
        self.reports = 0
        self._stop = threading.Event()
        self._wait = wait or self._stop.wait
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="quiet-watch", daemon=True) if grant else None

    def start(self) -> "QuietWatch":
        if self._thread is not None:
            self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(5)

    def attach(self, process) -> None:
        """The engine's process, once it runs (its quiet counts from now)."""
        with self._lock:
            self.process = process
            self.last = self.clock()

    def see(self, message) -> None:
        """Each message of the engine's output: output again, and its step."""
        step = step_of(message)
        resumed = False
        with self._lock:
            self.last = self.clock()
            if step:
                self.step = _words(scrub.clean(step, self.secrets), MAX_STEP)
            if self.reported:
                self.reported, resumed = False, True
        if resumed:
            self._send(0)

    def add(self, line) -> None:
        """A line of the live transcript (agentlib/transcript.py `Lines`):
        output again, and a command or a tool call is the step."""
        step = ""
        if isinstance(line, dict) and line.get("kind") in ("run", "tool", "read", "edit"):
            tool = str(line.get("tool") or line.get("kind"))
            step = f"{tool}: {line.get('text') or line.get('path') or ''}".strip().rstrip(":")
        resumed = False
        with self._lock:
            self.last = self.clock()
            if step:
                self.step = _words(step, MAX_STEP)
            if self.reported:
                self.reported, resumed = False, True
        if resumed:
            self._send(0)

    def alive(self) -> bool:
        """The engine still runs: its process when attached, else the watch is open."""
        process = self.process
        if process is not None:
            return process.poll() is None
        return not self._stop.is_set()

    def tick(self) -> None:
        """One look: quiet past the limit while the process runs, report it."""
        with self._lock:
            quiet = self.clock() - self.last
        if self.alive() and quiet >= self.quiet_seconds:
            with self._lock:
                self.reported = True
            self._send(int(quiet))

    def _run(self) -> None:
        while not self._wait(self.report_seconds):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the watch never changes the run
                pass

    def _send(self, seconds: int) -> None:
        body = {"quiet_seconds": max(0, int(seconds)), "step": self.step[:MAX_STEP], "phase": self.phase}
        try:
            self.post(body)
            self.reports += 1
        except Exception:  # noqa: BLE001 - the watch never changes the run
            pass

    def _post(self, body: dict) -> None:
        request = urllib.request.Request(self.grant["url"] + "/v1/session/quiet", data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {self.grant['grant']}", "Content-Type": "application/json",
                                                  "Accept": "application/json", "User-Agent": "ghost-quiet-watch"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                response.read(4096)
        except urllib.error.HTTPError as error:
            with error:
                error.read(4096)
