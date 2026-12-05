"""Proposals to a business's admin system (docs/admin.md, "Proposing").

A schedule that reads the admin numbers (`admin-read`) and has `may_propose`
above 0 may suggest proposals (for example a rule saved switched off, for a
person to turn on). The model only writes them in its answer, in one fenced
block labelled `admin-proposals`. The file job checks their shape and the
schedule's cap and writes them into the digest as a request block (an HTML
comment no rendered digest shows). The tick takes a request only from a
digest github-actions[bot] opened for a run of that schedule, writes each
proposal down in the `Admin proposals <yyyy-mm>` ledger once by its key, and
its tracker step hands them to the broker (`POST /v1/admin/propose`), which
calls the business's one proposing tool after checking every field against
its own spec. The model never calls a tool. Standard library only.
"""

from __future__ import annotations

import json
import re

__all__ = ["extract", "check", "block", "requests", "key", "comment", "lines", "TITLE", "BODY", "MONTHS", "MAX_PER_RUN", "MAX_PER_TICK"]

TITLE = "Admin proposals"
BODY = "The proposals the system sent to the business's admin system, one line each, written by the tick before it sends them (docs/admin.md)."
MONTHS = 2
MAX_PER_RUN = 3
MAX_PER_TICK = 3
_FENCE = re.compile(r"```admin-proposals\s*\n(.*?)\n```", re.S)
_BLOCK = re.compile(r"<!-- agent-admin-request schedule=([a-z0-9][a-z0-9-]{0,48}) run=([0-9]{1,15})\n(\[[^\n]{0,40000}\])\nagent-admin-request -->")
_KEY = re.compile(r"schedule/[a-z0-9][a-z0-9-]{0,48}/[0-9]{1,15}/[1-9]")
_LINE = re.compile(r"\A<!-- agent-admin-proposal key=(\S{1,120}) run=([0-9]{1,15}) -->\n```json\n(\{[^\n]{1,20000}\})\n```")
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _value_ok(value) -> bool:
    if isinstance(value, bool) or value is None:
        return True
    if isinstance(value, int):
        return 0 <= value <= 10**9
    if isinstance(value, str):
        return len(value) <= 900 and not _CONTROL.search(value) and "<!--" not in value and "-->" not in value
    if isinstance(value, list):
        return len(value) <= 50 and all(isinstance(v, str) and _value_ok(v) and len(v) <= 200 for v in value)
    return False


def check(entry) -> dict | None:
    """One proposal as the file job takes it: {"arguments": {...}, "why":
    "..."}, the arguments plain values (text, numbers, booleans, lists of
    text). The broker checks each field against the tool's real spec."""
    if not isinstance(entry, dict) or set(entry) - {"arguments", "why"} or not isinstance(entry.get("arguments"), dict):
        return None
    arguments = entry["arguments"]
    if not 1 <= len(arguments) <= 20 or not all(isinstance(k, str) and _FIELD.fullmatch(k) and _value_ok(v) for k, v in arguments.items()):
        return None
    why = entry.get("why", "")
    if not isinstance(why, str) or len(why) > 300 or _CONTROL.search(why) or "<!--" in why or "-->" in why:
        return None
    return {"arguments": arguments, "why": " ".join(why.split())}


def extract(answer: str, cap: int) -> tuple[str, list, list[str]]:
    """(the answer without its `admin-proposals` block, the checked
    proposals, at most `cap`, notes)."""
    notes: list[str] = []
    found = list(_FENCE.finditer(answer or ""))
    if not found:
        return answer or "", [], notes
    match = found[-1]
    text = (answer[:match.start()] + answer[match.end():]).strip()
    try:
        raw = json.loads(match.group(1))
    except ValueError:
        return text, [], ["the admin-proposals block was not JSON"]
    if not isinstance(raw, list):
        return text, [], ["the admin-proposals block was not a list"]
    out = []
    for entry in raw:
        made = check(entry)
        if made is None:
            notes.append("dropped a proposal of another shape")
        elif len(out) >= min(cap, MAX_PER_RUN):
            notes.append(f"dropped a proposal over this job's {min(cap, MAX_PER_RUN)}")
        else:
            out.append(made)
    return text, out, notes


def block(schedule_id: str, run: int, proposals: list) -> str:
    payload = json.dumps(proposals, separators=(",", ":"), ensure_ascii=True).replace("--", "-\\u002d")
    return f"<!-- agent-admin-request schedule={schedule_id} run={int(run)}\n{payload}\nagent-admin-request -->"


def requests(body: str) -> list:
    """[(schedule id, run, [proposal])] of a digest's request blocks."""
    out = []
    for match in _BLOCK.finditer(body or ""):
        try:
            data = json.loads(match.group(3))
        except ValueError:
            continue
        if isinstance(data, list):
            out.append((match.group(1), int(match.group(2)), [made for made in map(check, data[:MAX_PER_RUN]) if made]))
    return out


def key(schedule_id: str, run: int, number: int) -> str:
    return f"schedule/{schedule_id}/{int(run)}/{int(number)}"


def comment(made_key: str, run: int, proposal: dict, note: str) -> str:
    if not _KEY.fullmatch(made_key) or check(proposal) is None:
        raise ValueError("bad Admin proposals ledger line")
    payload = json.dumps(proposal, separators=(",", ":"), ensure_ascii=True).replace("--", "-\\u002d")
    return f"<!-- agent-admin-proposal key={made_key} run={int(run)} -->\n```json\n{payload}\n```\n{' '.join(note.split())[:300]}"


def lines(comments: list, author: str) -> list:
    out = []
    for item in comments:
        if (item.get("user") or {}).get("login") != author:
            continue
        match = _LINE.match(item.get("body") or "")
        if not match or not _KEY.fullmatch(match.group(1)):
            continue
        try:
            proposal = check(json.loads(match.group(3)))
        except ValueError:
            continue
        if proposal is not None:
            out.append({"key": match.group(1), "run": int(match.group(2)), "proposal": proposal})
    return out
