"""Tool-error notes: what each tool got wrong in a repository, remembered
from one run to the next (docs/how-it-works.md, "Tool-error notes").

A note is one pair, `{tool, kind}`, for one repository: the tool's exact
name (`TOOLS`) and one kind from a fixed list (`KINDS`). The error's text is
never kept: it can hold a path, a file's content or a secret, and a note is
read back into a later run's prompt.

**Written only from a trusted, tool-reported error.** A note comes from a
`tool_result` block the harness itself flagged `is_error: true`, paired with
the `tool_use` block it answers (`reported_error`). That pair is turned into
a record and signed with HMAC-SHA256 by the source that saw it (`attest`).
The store (`Notes`) holds the keys of the sources it trusts and writes a
record only when its signature matches one of them (`Notes.write`). A record
the writer made up, edited, or signed with a key the store does not know is
refused, as is any record that does not say `is_error: true`, names a tool
outside `TOOLS`, a kind outside `KINDS`, or carries any other field. Which
source holds a key is the wiring's choice; it must be one the writer's own
machine cannot reach (the writer has `sudo` there, docs/security.md).

**Loaded at most N at run start.** `Notes.load(repo, tool)` gives the notes
for that repository and tool only, newest first, at most `LOAD_LIMIT` (or
the `limit` asked). An error seen again moves its note to the newest; the
same run written twice counts once.

Not wired into a run yet: scripts/work.py, which would sign and load these,
is a gated path. Standard library only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import tempfile
from pathlib import Path

__all__ = ["TOOLS", "KINDS", "LOAD_LIMIT", "kind_of", "reported_error", "sign", "attest", "Notes"]

SCHEMA = 1
LOAD_LIMIT = 3
MIN_KEY_BYTES = 32

# Claude Code's own tools, by exact name: never a pattern, so a writer cannot
# put free text into a note as a "tool".
TOOLS = frozenset({
    "Bash", "BashOutput", "Edit", "Glob", "Grep", "KillShell", "LS", "MultiEdit",
    "NotebookEdit", "NotebookRead", "Read", "Skill", "Task", "TodoWrite",
    "WebFetch", "WebSearch", "Write",
})

# (kind, patterns), first match wins; checked in this order.
_KIND_RULES = (
    ("invalid_input", ("string to replace not found", "inputvalidationerror", "invalid input",
                       "invalid parameter", "file has not been read yet", "found multiple matches")),
    ("too_large", ("exceeds maximum", "too large", "too long", "maximum allowed")),
    ("timeout", ("timed out", "timeout")),
    ("permission", ("permission denied", "operation not permitted", "eacces", "not allowed", "denied by")),
    ("not_found", ("no such file", "does not exist", "not found", "enoent", "cannot find")),
    ("network", ("connection refused", "could not resolve", "network is unreachable",
                 "connection reset", "name or service not known", "econnrefused")),
    ("exit_status", ("exit code", "exit status", "non-zero")),
)
KINDS = tuple(kind for kind, _ in _KIND_RULES) + ("other",)

_FIELDS = ("source", "repo", "run", "tool", "kind", "at", "is_error")
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_.][A-Za-z0-9_.-]{0,99}")
_RUN = re.compile(r"[0-9]{1,20}(\.[0-9]{1,4})?")
_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_SOURCE = re.compile(r"[a-z][a-z0-9_-]{0,39}")
_SIG = re.compile(r"[0-9a-f]{64}")


def kind_of(text: str) -> str:
    """The fixed kind an error's text falls under; `other` when none."""
    low = (text or "").lower()
    for kind, patterns in _KIND_RULES:
        if any(p in low for p in patterns):
            return kind
    return "other"


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(part.get("text") or "") for part in content
                         if isinstance(part, dict) and part.get("type") == "text")
    return ""


def reported_error(tool_use: dict, tool_result: dict):
    """`(tool, kind)` when `tool_result` answers `tool_use` and the harness
    flagged it `is_error: true` (the boolean, nothing else); else None."""
    if not isinstance(tool_use, dict) or not isinstance(tool_result, dict):
        return None
    if tool_use.get("type") != "tool_use" or tool_result.get("type") != "tool_result":
        return None
    ident = tool_use.get("id")
    if not isinstance(ident, str) or not ident or tool_result.get("tool_use_id") != ident:
        return None
    if tool_result.get("is_error") is not True:
        return None
    tool = tool_use.get("name")
    if tool not in TOOLS:
        return None
    return tool, kind_of(_content_text(tool_result.get("content")))


def _canonical(body: dict) -> bytes:
    return json.dumps({k: body[k] for k in _FIELDS}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("ascii")


def sign(key: bytes, body: dict) -> str:
    """HMAC-SHA256 of a record's fields (`_FIELDS`), hex."""
    return hmac.new(key, _canonical(body), hashlib.sha256).hexdigest()


def _shape_ok(body: dict) -> bool:
    return (isinstance(body.get("source"), str) and bool(_SOURCE.fullmatch(body["source"]))
            and isinstance(body.get("repo"), str) and bool(_REPO.fullmatch(body["repo"]))
            and isinstance(body.get("run"), str) and bool(_RUN.fullmatch(body["run"]))
            and body.get("tool") in TOOLS
            and body.get("kind") in KINDS
            and isinstance(body.get("at"), str) and bool(_AT.fullmatch(body["at"]))
            and body.get("is_error") is True)


def attest(key: bytes, source: str, *, repo: str, run: str, at: str, tool_use: dict, tool_result: dict):
    """The trusted source's side: a signed record for one tool-reported
    error, or None when the pair is not one (or a field is malformed)."""
    pair = reported_error(tool_use, tool_result)
    if pair is None:
        return None
    body = {"source": source, "repo": repo, "run": run, "tool": pair[0], "kind": pair[1],
            "at": at, "is_error": True}
    if not _shape_ok(body):
        return None
    return {**body, "sig": sign(key, body)}


class Notes:
    """The store: one JSON file, notes keyed by repository, tool and kind."""

    def __init__(self, path, trusted: dict):
        self.path = Path(path)
        self.trusted = {}
        for source, key in (trusted or {}).items():
            if not isinstance(source, str) or not _SOURCE.fullmatch(source):
                raise ValueError(f"bad source name: {source!r}")
            if not isinstance(key, (bytes, bytearray)) or len(key) < MIN_KEY_BYTES:
                raise ValueError(f"the key of {source} must be at least {MIN_KEY_BYTES} bytes")
            self.trusted[source] = bytes(key)

    def _verified(self, record) -> bool:
        if not isinstance(record, dict) or set(record) != set(_FIELDS) | {"sig"}:
            return False
        if not _shape_ok(record):
            return False
        key = self.trusted.get(record["source"])
        sig = record.get("sig")
        if key is None or not isinstance(sig, str) or not _SIG.fullmatch(sig):
            return False
        return hmac.compare_digest(sign(key, record), sig)

    def _read(self) -> dict:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {"schema": SCHEMA, "notes": {}}
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValueError(f"tool notes at {self.path} are damaged: {exc}") from exc
        if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("notes"), dict):
            raise ValueError(f"tool notes at {self.path} are not schema {SCHEMA}")
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".toolnotes-", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, sort_keys=True, indent=1)
                fh.write("\n")
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise

    def write(self, record) -> bool:
        """Keep the note a trusted record carries. True when it is kept (a
        repeat of the same run included), False when the record is refused."""
        if not self._verified(record):
            return False
        data = self._read()
        key = f'{record["repo"]}\n{record["tool"]}\n{record["kind"]}'
        note = data["notes"].get(key)
        if note is None:
            note = {"repo": record["repo"], "tool": record["tool"], "kind": record["kind"],
                    "at": record["at"], "runs": []}
            data["notes"][key] = note
        if record["run"] in note["runs"]:
            return True
        note["runs"] = (note["runs"] + [record["run"]])[-50:]
        note["seen"] = int(note.get("seen", 0)) + 1
        if record["at"] > note["at"]:
            note["at"] = record["at"]
        self._save(data)
        return True

    def load(self, repo: str, tool: str, limit: int = LOAD_LIMIT) -> list:
        """At most `limit` notes for this repository and tool, newest first."""
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be a positive integer")
        notes = [n for n in self._read()["notes"].values()
                 if isinstance(n, dict) and n.get("repo") == repo and n.get("tool") == tool]
        notes.sort(key=lambda n: (n.get("at") or "", n.get("kind") or ""), reverse=True)
        return [{"tool": n["tool"], "kind": n["kind"], "at": n["at"], "seen": int(n.get("seen", 1))}
                for n in notes[:limit]]
