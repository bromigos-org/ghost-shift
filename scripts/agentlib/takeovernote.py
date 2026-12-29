"""The work-state record for taking a ghost's work over on your own computer,
and the "while you drove" note for handing it back (ticket 5691, the agents
part of ticket 81; docs/sessions.md, "Taking work over: the state record").

When the owner takes a ghost's work over, the hand-over file starts with a
record the engine generated from stored state, never from what the agent
says about itself:

  * the files changed, read from git (the checkout against where the work
    started, untracked files included, through a throwaway index: the
    checkout's own index stays as it was);
  * the commands run, the checks passed and failed, the reviewer findings
    and the owner's steers, read from the run's event log.

The agent's own handover.md is attached below it, marked as the agent's
words and shown verbatim in a code block, so nothing in it renders: no
heading that passes for the engine's, no hidden comment, no image, no link.
Handing back writes a matching "while you drove" note, from the diff since
the take and the event log of that time, into the same file; a second hand
back replaces the first note and keeps the rest.

The event log is JSON, one object a line:

    {"kind": "command", "command": "make test", "exit": 0}
    {"kind": "check", "name": "unit tests", "result": "passed"}      (or "failed")
    {"kind": "finding", "by": "reviewer", "text": "..."}
    {"kind": "steer", "by": "owner", "text": "..."}

Each may carry `"at"` (a time, kept as written when it is one line). An
event of another kind or shape is refused whole (Invalid): a record that
quietly drops what it could not read would say less than happened. Every
string is cut to one line, its invisible characters taken out and anything
shaped like a credential redacted (sanitizer.py), before it reaches the
file: the file goes to another computer and is read by people and agents.
Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile

from . import sanitizer

__all__ = ["SCHEMA", "EVENT_KINDS", "Invalid", "files_changed", "read_events", "record", "render", "pack", "drove", "attach"]

SCHEMA = 1
EVENT_KINDS = ("command", "check", "finding", "steer")
CHECK_RESULTS = ("passed", "failed")
MAX_VALUE = 300          # characters a value keeps
MAX_LISTED = 200         # entries a section lists; the rest are counted
MAX_EVENTS = 5000
MAX_EVENT_LINE = 64 * 1024
MAX_HANDOVER = 64 * 1024  # characters of the agent's handover.md that are attached

# The marks that start a generated section. Nothing from outside (a path, a
# command, the agent's words) may carry one: `_neutral` breaks it there, so
# the last mark in a file is always the engine's.
MARK = "<!-- ghost-engine:"
RECORD_MARK = MARK + " take-over record -->"
DROVE_MARK = MARK + " while you drove -->"
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
_STATUS = {"A": "added", "M": "changed", "D": "deleted", "T": "type changed"}


class Invalid(ValueError):
    """An event log or record that may not be read, or a checkout that cannot be."""


def _neutral(text: str) -> str:
    return text.replace(MARK, "<!-- ghost-engine (quoted):")


def _one_line(value, limit: int = MAX_VALUE) -> str:
    """A value as one safe line: control characters shown, invisible ones
    taken out, credentials redacted, cut to `limit`."""
    text = sanitizer.strip_invisible_characters(str(value))
    text = _CONTROL_RE.sub(lambda m: "\\u%04x" % ord(m.group(0)), text)
    text = _neutral(sanitizer.redact_secrets(text))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _code(text: str) -> str:
    """Inline code that holds any text (CommonMark: a fence longer than any
    run of backticks inside)."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") or not text.strip() else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _git(args: list, cwd: str, env: dict | None = None) -> bytes:
    try:
        done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, timeout=120, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise Invalid(f"git {args[0]}: {error}") from None
    if done.returncode != 0:
        raise Invalid(f"git {args[0]}: {done.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return done.stdout


def files_changed(checkout: str, base: str) -> list:
    """The files that differ between commit `base` and the checkout as it is
    now (committed, staged, unstaged and untracked, not ignored), as
    `{"status", "path"}` in path order. Read with NUL separators, so a name
    with a line break in it is one name."""
    base_tree = _git(["rev-parse", "--verify", "-q", f"{base}^{{tree}}"], checkout).decode().strip()
    with tempfile.TemporaryDirectory(prefix="takeover-") as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(scratch, "index")}
        _git(["add", "-A", "--", "."], checkout, env)
        tree = _git(["write-tree"], checkout, env).decode().strip()
    raw = _git(["diff", "--name-status", "--no-renames", "-z", base_tree, tree], checkout)
    parts = raw.split(b"\0")
    out = []
    for status, path in zip(parts[0::2], parts[1::2]):
        if status:
            out.append({"status": status.decode("ascii", "replace")[:1], "path": path.decode("utf-8", "replace")})
    return sorted(out, key=lambda item: item["path"])


def _event(item, where: str) -> dict:
    if not isinstance(item, dict) or item.get("kind") not in EVENT_KINDS:
        raise Invalid(f"{where}: an object whose kind is one of {', '.join(EVENT_KINDS)}")
    kind = item["kind"]
    fields = {"command": {"command": str, "exit": int}, "check": {"name": str, "result": str},
              "finding": {"by": str, "text": str}, "steer": {"by": str, "text": str}}[kind]
    allowed = {"kind", "at", *fields}
    if not set(fields) <= set(item) <= allowed:
        raise Invalid(f"{where}: a {kind} event has {', '.join(sorted(fields))}, and optionally at")
    out = {"kind": kind}
    for name, typ in fields.items():
        value = item[name]
        if type(value) is not typ or (typ is str and not value.strip()):
            raise Invalid(f"{where}: {kind} {name}: {'a whole number' if typ is int else 'a non-empty string'}")
        out[name] = value if typ is int else _one_line(value.strip())
    if kind == "check" and item["result"] not in CHECK_RESULTS:
        raise Invalid(f"{where}: check result: one of {', '.join(CHECK_RESULTS)}")
    if "at" in item:
        if not isinstance(item["at"], str) or not item["at"].strip():
            raise Invalid(f"{where}: at: a non-empty string")
        out["at"] = _one_line(item["at"].strip(), 40)
    return out


def read_events(text: str) -> list:
    """The event log's lines (JSON, one object a line; blank lines skipped),
    checked; Invalid names the first line that is not an event."""
    events = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if len(line) > MAX_EVENT_LINE:
            raise Invalid(f"event log line {number}: longer than {MAX_EVENT_LINE} characters")
        try:
            item = json.loads(line)
        except ValueError as error:
            raise Invalid(f"event log line {number}: not JSON ({error.msg})") from None
        events.append(_event(item, f"event log line {number}"))
        if len(events) > MAX_EVENTS:
            raise Invalid(f"event log: more than {MAX_EVENTS} events")
    return events


def record(task: str, files, events) -> dict:
    """The work-state record: the files changed (from `files_changed`) and
    what the events say was run, checked, found and steered, in their order."""
    if not isinstance(task, str) or not task.strip():
        raise Invalid("task: a non-empty string")
    if isinstance(files, (str, dict)) or not isinstance(files, (list, tuple)):
        raise Invalid("files: a list")
    listed = []
    for item in files:
        if not isinstance(item, dict) or set(item) != {"status", "path"} or not all(isinstance(item[k], str) and item[k] for k in item):
            raise Invalid("files: objects with status and path")
        listed.append({"status": _one_line(item["status"], 2), "path": _one_line(item["path"])})
    events = [_event(item, f"event {n}") for n, item in enumerate(events, 1)]
    checks = {"passed": [], "failed": []}
    for e in events:
        if e["kind"] == "check":
            checks[e["result"]].append(e["name"])
    return {"schema": SCHEMA, "task": _one_line(task.strip(), 120), "files": listed,
            "commands": [{"command": e["command"], "exit": e["exit"]} for e in events if e["kind"] == "command"],
            "checks": checks,
            "findings": [{"by": e["by"], "text": e["text"]} for e in events if e["kind"] == "finding"],
            "steers": [{"by": e["by"], "text": e["text"]} for e in events if e["kind"] == "steer"]}


def _section(title: str, lines: list) -> list:
    out = [f"### {title} ({len(lines)})", ""]
    if not lines:
        return out + ["None recorded.", ""]
    out += lines[:MAX_LISTED]
    if len(lines) > MAX_LISTED:
        out.append(f"- and {len(lines) - MAX_LISTED} more")
    return out + [""]


def render(rec: dict) -> str:
    """The record's sections as Markdown: every value in a code span or as
    plain one-line text, so none of it can start a heading or a block."""
    files = [f"- {_STATUS.get(f['status'], _one_line(f['status'], 2))}: {_code(f['path'])}" for f in rec["files"]]
    commands = [f"- {_code(c['command'])}: exit {c['exit']}" for c in rec["commands"]]
    checks = [f"- passed: {_code(n)}" for n in rec["checks"]["passed"]] + [f"- failed: {_code(n)}" for n in rec["checks"]["failed"]]
    findings = [f"- {_code(f['by'])}: {_code(f['text'])}" for f in rec["findings"]]
    steers = [f"- {_code(s['by'])}: {_code(s['text'])}" for s in rec["steers"]]
    lines = (_section("Files changed", files) + _section("Commands run", commands) + _section("Checks", checks)
             + _section("Reviewer findings", findings) + _section("Steers", steers))
    return "\n".join(lines).rstrip() + "\n"


def _agents_words(text: str) -> str:
    text = sanitizer.redact_secrets(sanitizer.strip_invisible_characters(text or ""))
    cut = len(text) > MAX_HANDOVER
    text = _neutral(text[:MAX_HANDOVER]).replace("\r\n", "\n").replace("\r", "\n")
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    body = f"{fence}text\n{text.rstrip(chr(10))}\n{fence}\n"
    return body + (f"\n(Cut at {MAX_HANDOVER} characters.)\n" if cut else "")


def pack(rec: dict, handover_text: str | None) -> str:
    """The hand-over file for a take-over: the engine's record first, the
    agent's handover.md attached below it as the agent's words."""
    out = [f"# Take-over of {_code(rec['task'])}", "", RECORD_MARK,
           "## What the engine recorded", "",
           "Generated by the ghost engine from stored state (git and the run's event log), not written by the agent.", "",
           render(rec),
           "## The agent's handover.md", "",
           "The agent's own words, shown as written and not checked by the engine.", ""]
    out.append(_agents_words(handover_text) if handover_text and handover_text.strip() else "The agent left no handover.md.\n")
    return "\n".join(out)


def drove(rec: dict) -> str:
    """The "while you drove" note for a hand-back, in the record's format."""
    return "\n".join([DROVE_MARK, "## While you drove", "",
                      "Generated by the ghost engine from the diff since you took the work and the event log of that time.", "",
                      render(rec)])


def attach(path: str, note: str) -> str:
    """Attach a "while you drove" note to the hand-over file at `path`: it
    replaces an earlier note (from the engine's last mark on), and keeps the
    pack before it. Written whole through a temporary file; returns the text."""
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    if RECORD_MARK not in text:
        raise Invalid(f"{path}: not a take-over hand-over file (no engine record in it)")
    at = text.rfind(DROVE_MARK)
    kept = (text[:at] if at > text.rfind(RECORD_MARK) else text).rstrip("\n")
    new = kept + "\n\n" + note
    folder = os.path.dirname(os.path.abspath(path))
    fd, scratch = tempfile.mkstemp(prefix=".handover-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(new)
        os.replace(scratch, path)
    except BaseException:
        if os.path.exists(scratch):
            os.unlink(scratch)
        raise
    return new
