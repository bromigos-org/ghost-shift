"""A ghost's live transcript, the sandbox's side (docs/sessions.md,
"Transcripts").

`work.py run` reads the Claude Code CLI's `stream-json` output as it comes
(`claude_cli.run_print(on_line=...)`), turns each message into the lines a
person would follow (`Lines.of`): what the model says, the commands it runs
and what they print, the files it changes, what it reads; scrubbed of
secrets (`scrub.clean`: every known credential shape, this run's own token
and grants by value, the business's own patterns), cut to a size a screen
can show. A `Sender` thread sends them in batches to the account broker's
`POST /v1/session/transcript`, with the run's session grant; the broker
relays them to the session store for the grant's own session.

Why this path: a shell's only ways out are the lane's egress proxy and the
account broker. The store's ports are closed to every lane, and the
session grant already binds the business, the run and the session. So no
new opening, no new credential, and nothing a shell sends names a business
or a session.

Only when business.yml says `sessions.transcript: true` (config
`sessions_transcript`) and the run has a session grant. Nothing of this
ever reaches the job's log: the log has a count of lines sent, never one
of them.

What is not sent: the model's thinking, a file's contents as the model
read them (a `read` line names the file and its size), the prompt, the
system's own messages to the CLI. Standard library only.
"""

from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from . import scrub

__all__ = ["Lines", "Sender", "secrets_of_run", "skill_text", "MAX_SAY", "MAX_OUTPUT", "MAX_RUN_BYTES"]

MAX_SAY = 4000            # characters of one message of the model
MAX_OUTPUT = 4000         # characters of one command's output: its head and its tail
MAX_COMMAND = 2000
MAX_SUMMARY = 300
MAX_RUN_BYTES = 6 * 1024 * 1024      # one run sends at most this much text (the store keeps 8 MB a session)
BATCH_LINES = 100
BATCH_BYTES = 48 * 1024
FLUSH_SECONDS = 1.5
MAX_PENDING_BYTES = 2 * 1024 * 1024  # held while the broker or the store is away
TIMEOUT_SECONDS = 10

READ_TOOLS = ("Read", "Grep", "Glob", "LS", "NotebookRead")
# The JSONL events of `codex exec --json` (agentlib/codex_cli.py).
CODEX_EVENTS = ("thread.started", "turn.started", "turn.completed", "turn.failed", "item.started", "item.updated", "item.completed")
# OpenCode's `run --format json` events (agentlib/opencode_cli.py): each with
# a `part` (a step, a tool call, a piece of text).
OPENCODE_EVENTS = ("step_start", "step_finish", "tool_use", "text", "error", "retry", "reasoning")
# OpenCode's tools that change a file (the path is `filePath` in their input).
OPENCODE_EDIT_TOOLS = ("edit", "write", "patch", "multiedit")
EDIT_TOOLS = ("Edit", "MultiEdit", "Write", "NotebookEdit")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"


def _cut(text: str, limit: int) -> tuple[str, int]:
    """The text, or its head and tail around a marker when it is longer
    than `limit`; and how many characters were left out."""
    if len(text) <= limit:
        return text, 0
    head, tail = limit * 5 // 8, limit * 3 // 8
    left = len(text) - head - tail
    return f"{text[:head]}\n… {left} characters cut …\n{text[-tail:]}", left


def _one_line(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _count(text) -> int:
    return len(str(text or "").splitlines()) if text else 0


def skill_text(name) -> str:
    """A skill tool's line: "skill: <name>" (the skills library's uses are read from it)."""
    return f"skill: {_one_line(name, 64)}"


def secrets_of_run(token: str, temp: str) -> tuple:
    """The run's own secret values, redacted by value wherever they appear:
    the account's token and the grants the broker handed this run."""
    values = [token] if token else []
    for part in ("agent-session", "agent-media", "agent-egress"):
        try:
            with open(os.path.join(temp, part, "grant.json"), encoding="utf-8") as handle:
                grant = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(grant, dict) and isinstance(grant.get("grant"), str):
            values.append(grant["grant"])
    return tuple(values)


class Lines:
    """Turns the CLI's messages into transcript lines (dicts without `k`,
    which the Sender numbers)."""

    def __init__(self, workdir: str = "", exact=(), extra=()):
        self.workdir = os.path.realpath(workdir) + os.sep if workdir else ""
        self.exact, self.extra = tuple(exact), tuple(extra)
        self.refs: dict = {}        # tool_use id -> (ref, tool)

    def _clean(self, text) -> str:
        return scrub.clean(str(text or ""), self.exact, self.extra)

    def _path(self, path) -> str | None:
        if not isinstance(path, str) or not path:
            return None
        if self.workdir and path.startswith(self.workdir):
            path = path[len(self.workdir):]
        return _one_line(self._clean(path), 300) or None

    def _ref(self, tool_id, tool: str) -> str:
        ref = f"t{len(self.refs) + 1}"
        if isinstance(tool_id, str):
            self.refs[tool_id] = (ref, tool)
        return ref

    def of(self, message) -> list:
        if not isinstance(message, dict):
            return []
        kind = message.get("type")
        if kind in CODEX_EVENTS:
            return self._codex(message)
        if kind in OPENCODE_EVENTS and ("part" in message or kind in ("error", "retry")):
            return self._opencode(message)
        if kind == "system" and message.get("subtype") == "init":
            model = _one_line(message.get("model"), 60)
            return [{"kind": "system", "text": f"The ghost's run started{f' on {model}' if model else ''}."}]
        if kind == "assistant":
            return self._assistant(message.get("message") or {})
        if kind == "user":
            return self._results(message.get("message") or {})
        if kind == "result":
            turns = message.get("num_turns")
            how = "finished" if message.get("subtype") == "success" and not message.get("is_error") else "stopped"
            return [{"kind": "system", "text": f"The ghost {how}{f' after {turns} turns' if isinstance(turns, int) else ''}."}]
        return []

    def _opencode(self, event: dict) -> list:
        """A run through OpenCode (agentlib/opencode_cli.py, the lab's model or
        GPT): its JSON events, as the same lines the other harnesses give."""
        kind = event.get("type")
        part = event.get("part") if isinstance(event.get("part"), dict) else {}
        if kind == "step_start":
            if getattr(self, "_opencode_started", False):
                return []
            self._opencode_started = True
            return [{"kind": "system", "text": "The ghost's run started (OpenCode)."}]
        if kind == "step_finish":
            return [{"kind": "system", "text": "The ghost finished."}] if part.get("reason") == "stop" else []
        if kind == "error":
            said = event.get("error")
            why = _one_line(self._clean(said.get("message") if isinstance(said, dict) else said), MAX_SUMMARY)
            return [{"kind": "system", "text": "The ghost stopped" + (f": {why}" if why else ".")}]
        if kind == "text" and str(part.get("text") or "").strip():
            text, cut = _cut(self._clean(part["text"]).strip(), MAX_SAY)
            return [{"kind": "say", "text": text, **({"cut": cut} if cut else {})}]
        if kind != "tool_use":
            return []
        tool = re.sub(r"[^A-Za-z0-9_.:-]", "_", str(part.get("tool") or "tool"))[:64] or "tool"
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        args = state.get("input") if isinstance(state.get("input"), dict) else {}
        ref = self._ref(part.get("callID") or part.get("id"), tool)
        if tool in ("bash", "shell"):
            text, cut = _cut(self._clean(args.get("command")), MAX_COMMAND)
            out = [{"kind": "run", "tool": "shell", "ref": ref, "text": text, **({"cut": cut} if cut else {})}]
            if state.get("status") in ("completed", "error"):
                output, cut = _cut(self._clean(state.get("output") if state.get("status") == "completed" else state.get("error")).rstrip(), MAX_OUTPUT)
                line = {"kind": "output", "tool": "shell", "ref": ref, "text": output, **({"cut": cut} if cut else {})}
                if state.get("status") == "error":
                    line["error"] = True
                out.append(line)
            return out
        if tool in OPENCODE_EDIT_TOOLS:
            return [{"kind": "edit", "tool": tool, "ref": ref, "path": self._path(args.get("filePath") or args.get("path")),
                     "text": "wrote the file" if tool == "write" else "changed the file"}]
        if tool == "skill":
            # OpenCode's skill tool (its input names the skill `id` in 2.4): the skill the model loaded (agentlib/skilllibrary.py `Uses`).
            return [{"kind": "tool", "tool": "skill", "ref": ref, "text": skill_text(self._clean(args.get("id") or args.get("name")))}]
        try:
            summary = json.dumps(args, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            summary = ""
        return [{"kind": "tool", "tool": tool, "ref": ref, "text": _one_line(self._clean(summary), MAX_SUMMARY)}]

    def _codex(self, event: dict) -> list:
        """A run on GPT through Codex (agentlib/codex_cli.py): its JSONL
        events, as the same lines a Claude Code run gives."""
        kind = event.get("type")
        if kind == "thread.started":
            return [{"kind": "system", "text": "The ghost's run started on GPT (Codex)."}]
        if kind == "turn.completed":
            return [{"kind": "system", "text": "The ghost finished."}]
        if kind == "turn.failed":
            why = _one_line(self._clean(((event.get("error") or {}) if isinstance(event.get("error"), dict) else {}).get("message")), MAX_SUMMARY)
            return [{"kind": "system", "text": "The ghost stopped" + (f": {why}" if why else ".")}]
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        what, item_id = item.get("type"), item.get("id")
        if kind == "item.started" and what == "command_execution":
            ref = self._ref(item_id, "shell")
            text, cut = _cut(self._clean(item.get("command")), MAX_COMMAND)
            return [{"kind": "run", "tool": "shell", "ref": ref, "text": text, **({"cut": cut} if cut else {})}]
        if kind != "item.completed":
            return []
        if what == "agent_message" and str(item.get("text") or "").strip():
            text, cut = _cut(self._clean(item["text"]).strip(), MAX_SAY)
            return [{"kind": "say", "text": text, **({"cut": cut} if cut else {})}]
        if what == "command_execution":
            ref, _tool = self.refs.get(item_id, (None, None))
            out = []
            if ref is None:
                ref = self._ref(item_id, "shell")
                text, cut = _cut(self._clean(item.get("command")), MAX_COMMAND)
                out.append({"kind": "run", "tool": "shell", "ref": ref, "text": text, **({"cut": cut} if cut else {})})
            text, cut = _cut(self._clean(item.get("aggregated_output")).rstrip(), MAX_OUTPUT)
            line = {"kind": "output", "tool": "shell", "ref": ref, "text": text}
            if cut:
                line["cut"] = cut
            if isinstance(item.get("exit_code"), int) and item["exit_code"] != 0:
                line["error"] = True
            return out + [line]
        if what == "file_change":
            changes = item.get("changes") if isinstance(item.get("changes"), list) else []
            return [{"kind": "edit", "tool": "apply_patch", "ref": self._ref(None, "apply_patch"), "path": self._path(c.get("path")),
                     "text": {"add": "added the file", "delete": "deleted the file"}.get(c.get("kind"), "changed the file")}
                    for c in changes[:50] if isinstance(c, dict)]
        if what == "mcp_tool_call":
            tool = re.sub(r"[^A-Za-z0-9_.:-]", "_", f"{item.get('server') or 'mcp'}:{item.get('tool') or 'tool'}")[:64]
            try:
                summary = json.dumps(item.get("arguments"), ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                summary = ""
            return [{"kind": "tool", "tool": tool, "ref": self._ref(item_id, tool), "text": _one_line(self._clean(summary), MAX_SUMMARY)}]
        if what == "web_search":
            return [{"kind": "tool", "tool": "web_search", "ref": self._ref(item_id, "web_search"), "text": _one_line(self._clean(item.get("query")), MAX_SUMMARY)}]
        if what == "todo_list":
            items = item.get("items") if isinstance(item.get("items"), list) else []
            text = "\n".join(f"{'[x]' if t.get('completed') else '[ ]'} {_one_line(self._clean(t.get('text')), 200)}" for t in items[:30] if isinstance(t, dict))
            return [{"kind": "tool", "tool": "todo_list", "ref": self._ref(item_id, "todo_list"), "text": f"Plan:\n{text}" if text else "Plan updated."}]
        if what == "error":
            return [{"kind": "system", "text": _one_line(self._clean(item.get("message")), MAX_SUMMARY)}]
        return []

    def _assistant(self, body: dict) -> list:
        out = []
        for block in body.get("content") or ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and str(block.get("text") or "").strip():
                text, cut = _cut(self._clean(block["text"]).strip(), MAX_SAY)
                out.append({"kind": "say", "text": text, **({"cut": cut} if cut else {})})
            elif block.get("type") == "tool_use":
                out.append(self._tool_use(block))
        return out

    def _tool_use(self, block: dict) -> dict:
        tool = str(block.get("name") or "tool")
        tool = re.sub(r"[^A-Za-z0-9_.:-]", "_", tool)[:64] or "tool"
        args = block.get("input") if isinstance(block.get("input"), dict) else {}
        ref = self._ref(block.get("id"), tool)
        line = {"tool": tool, "ref": ref}
        if tool == "Bash":
            text, cut = _cut(self._clean(args.get("command")), MAX_COMMAND)
            return {**line, "kind": "run", "text": text, **({"cut": cut} if cut else {})}
        if tool in EDIT_TOOLS:
            path = self._path(args.get("file_path") or args.get("notebook_path"))
            if tool == "Write":
                words = f"wrote {_count(args.get('content'))} lines"
            elif tool == "MultiEdit":
                edits = args.get("edits") if isinstance(args.get("edits"), list) else []
                added = sum(_count(e.get("new_string")) for e in edits if isinstance(e, dict))
                removed = sum(_count(e.get("old_string")) for e in edits if isinstance(e, dict))
                words = f"+{added} −{removed} in {len(edits)} places"
            elif tool == "Edit":
                words = f"+{_count(args.get('new_string'))} −{_count(args.get('old_string'))}"
            else:
                words = "changed a notebook cell"
            return {**line, "kind": "edit", "path": path, "text": words}
        if tool in READ_TOOLS:
            path = self._path(args.get("file_path") or args.get("path") or args.get("notebook_path"))
            pattern = args.get("pattern")
            text = _one_line(self._clean(pattern), MAX_SUMMARY) if pattern else None
            return {**line, "kind": "read", "path": path, "text": text}
        if tool == "TodoWrite":
            todos = args.get("todos") if isinstance(args.get("todos"), list) else []
            marks = {"completed": "[x]", "in_progress": "[>]"}
            text = "\n".join(f"{marks.get(t.get('status'), '[ ]')} {_one_line(self._clean(t.get('content')), 200)}" for t in todos[:30] if isinstance(t, dict))
            return {**line, "kind": "tool", "text": f"Plan:\n{text}" if text else "Plan updated."}
        if tool in ("WebFetch", "WebSearch"):
            return {**line, "kind": "tool", "text": _one_line(self._clean(args.get("url") or args.get("query")), MAX_SUMMARY)}
        if tool == "Task":
            return {**line, "kind": "tool", "text": _one_line(self._clean(args.get("description")), MAX_SUMMARY)}
        if tool == "Skill":
            # Claude Code's Skill tool: the skill the model loaded (agentlib/skilllibrary.py `Uses`).
            return {**line, "kind": "tool", "text": skill_text(self._clean(args.get("skill") or args.get("name")))}
        try:
            summary = json.dumps(args, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            summary = ""
        return {**line, "kind": "tool", "text": _one_line(self._clean(summary), MAX_SUMMARY)}

    def _results(self, body: dict) -> list:
        out = []
        for block in body.get("content") or () if isinstance(body.get("content"), list) else ():
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            ref, tool = self.refs.get(block.get("tool_use_id"), (None, None))
            content = block.get("content")
            if isinstance(content, list):
                content = "\n".join(str(part.get("text") or "") for part in content if isinstance(part, dict) and part.get("type") == "text")
            content = str(content or "")
            error = bool(block.get("is_error"))
            if tool in READ_TOOLS and not error:
                # What the model read is the repository's own text: named, not copied.
                out.append({"kind": "output", "tool": tool, "ref": ref, "text": f"({_count(content)} lines)"})
                continue
            text, cut = _cut(self._clean(content).rstrip(), MAX_OUTPUT)
            line = {"kind": "output", "tool": tool, "ref": ref, "text": text}
            if cut:
                line["cut"] = cut
            if error:
                line["error"] = True
            out.append({k: v for k, v in line.items() if v is not None})
        return out


def _mtime(path: str) -> float:
    try:
        return os.stat(path).st_mtime_ns / 1e9
    except OSError:
        return 0.0


class Sender:
    """Numbers the lines and sends them in batches from a thread of its
    own, so the CLI's output is never held up. What the broker or the store
    cannot take now is kept (up to MAX_PENDING_BYTES) and sent again with the
    same numbers, so a retry never doubles a line; past that, the oldest go
    and one `trimmed` line says how many."""

    def __init__(self, grant: dict, post=None, clock=time.monotonic, sleep=time.sleep):
        self.grant = grant
        self.post = post or self._post
        self.clock, self.sleep = clock, sleep
        self.queue: queue.Queue = queue.Queue()
        self.k = 0
        self.sent_bytes = 0
        self.lost = 0
        self.stopped = ""        # why nothing more is sent: trimmed, refused, run_limit
        self.counts = {"sent": 0, "kept": 0, "duplicate": 0, "lost": 0}
        self._thread = threading.Thread(target=self._run, name="transcript", daemon=True)
        self._thread.start()

    @classmethod
    def from_grant_file(cls, path: str, **kwargs) -> "Sender | None":
        try:
            with open(path, encoding="utf-8") as handle:
                grant = json.load(handle)
        except (OSError, ValueError):
            return None
        if (not isinstance(grant, dict) or not isinstance(grant.get("grant"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", grant["grant"])
                or not isinstance(grant.get("url"), str) or not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?", grant["url"])):
            return None
        sender = cls(grant, **kwargs)
        sender.grant_file = path
        sender.grant_mtime = _mtime(path)
        return sender

    grant_file = ""
    grant_mtime = 0.0

    def _fresh(self) -> None:
        """The always-on desk renews its grant while the call is on and
        rewrites the file (docs/desk-always-on.md, "Renewing"): a newer file
        with a grant of the same shape replaces the one held."""
        if not self.grant_file:
            return
        mtime = _mtime(self.grant_file)
        if mtime == self.grant_mtime:
            return
        self.grant_mtime = mtime
        try:
            with open(self.grant_file, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and isinstance(data.get("grant"), str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", data["grant"]):
            self.grant["grant"] = data["grant"]

    def add(self, line: dict) -> None:
        if self.stopped:
            return
        self.k += 1
        line = {"k": self.k, "at": _now(), **{key: value for key, value in line.items() if value is not None}}
        self.queue.put(line)

    def close(self, words: str = "", timeout: float = 20.0) -> dict:
        """The run's last line (`end`: the run stopped talking), then
        everything held is sent, for at most `timeout` seconds."""
        if words:
            self.add({"kind": "system", "text": words, "end": True})
        self.queue.put(None)
        self._thread.join(timeout)
        return dict(self.counts, stopped=self.stopped)

    def _post(self, body: bytes) -> tuple[int, dict]:
        self._fresh()
        request = urllib.request.Request(self.grant["url"] + "/v1/session/transcript", data=body, method="POST",
                                         headers={"Authorization": f"Bearer {self.grant['grant']}", "Content-Type": "application/json",
                                                  "Accept": "application/json", "User-Agent": "ghost-transcript"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                status, raw = response.status, response.read(65536)
        except urllib.error.HTTPError as error:
            with error:
                status, raw = error.code, error.read(65536)
        except (urllib.error.URLError, OSError, ValueError):
            return 0, {}
        try:
            answer = json.loads(raw.decode("utf-8"))
        except ValueError:
            answer = {}
        return status, answer if isinstance(answer, dict) else {}

    def _run(self) -> None:
        pending: list = []
        closing = False
        last_flush = self.clock()
        backoff = 0.0
        while True:
            try:
                item = self.queue.get(timeout=0.25)
                if item is None:
                    closing = True
                else:
                    pending.append(item)
            except queue.Empty:
                pass
            while not closing:
                try:
                    item = self.queue.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    closing = True
                else:
                    pending.append(item)
            pending = self._bound(pending)
            size = sum(len(json.dumps(line, ensure_ascii=False)) for line in pending)
            due = closing or len(pending) >= BATCH_LINES or size >= BATCH_BYTES or (pending and self.clock() - last_flush >= FLUSH_SECONDS)
            if pending and due and not self.stopped and self.clock() >= backoff:
                pending, ok = self._send(pending)
                last_flush = self.clock()
                if not ok:
                    if closing:
                        # Once more after a short wait, then whatever is left is lost.
                        self.sleep(2.0)
                        pending, ok = self._send(pending)
                        if not ok:
                            self.counts["lost"] += len(pending)
                            return
                    backoff = self.clock() + 5.0
                    continue
            if self.stopped:
                pending = []
            if closing and not pending:
                return

    def _bound(self, pending: list) -> list:
        """At most MAX_PENDING_BYTES held: the oldest go first, and one
        `trimmed` line in their place says how many."""
        size = sum(len(json.dumps(line, ensure_ascii=False)) for line in pending)
        dropped = 0
        while pending and size > MAX_PENDING_BYTES:
            gone = pending.pop(0)
            size -= len(json.dumps(gone, ensure_ascii=False))
            dropped += 1
        if dropped:
            self.lost += dropped
            self.counts["lost"] += dropped
            self.k += 1
            pending.insert(0, {"k": self.k, "at": _now(), "kind": "trimmed",
                               "text": f"{self.lost} lines were lost here: the session store could not be reached for a while."})
        return pending

    def _send(self, pending: list) -> tuple[list, bool]:
        """One batch from the front of `pending`: (what is left, whether the
        broker took it)."""
        batch, size = [], 0
        for line in pending:
            length = len(json.dumps(line, ensure_ascii=False).encode("utf-8"))
            if batch and (len(batch) >= BATCH_LINES or size + length > BATCH_BYTES):
                break
            batch.append(line)
            size += length
        text_bytes = sum(len((line.get("text") or "").encode("utf-8")) for line in batch)
        if self.sent_bytes + text_bytes > MAX_RUN_BYTES:
            self.stopped = "run_limit"
            return [], True
        status, answer = self.post(json.dumps({"lines": batch}, ensure_ascii=False).encode("utf-8"))
        if status == 200:
            self.sent_bytes += text_bytes
            self.counts["sent"] += len(batch)
            self.counts["kept"] += int(answer.get("kept") or 0)
            self.counts["duplicate"] += int(answer.get("duplicate") or 0)
            if answer.get("status") == "trimmed":
                self.stopped = "trimmed"
                return [], True
            return pending[len(batch):], True
        if status in (0, 409, 429, 502, 503):
            # Away, or the session not open yet: the same lines again later.
            return pending, False
        # Refused (the grant gone, transcripts off, a line the store would
        # not take): nothing more is sent for this run.
        self.stopped = f"refused_{status}"
        return [], True
