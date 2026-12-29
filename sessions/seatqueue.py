"""The coordinator's seat reads a company's calls, its documents and one
ticket's description through the company's broker (docs/sessions.md, "The seat's reads").

`POST /v1/t/{t}/seat/read` on the people's port, `{"schema": 1, "op", "args"}`:
the coordinator's seat only (a member row with `seat: coordinator`); anyone
else is told it is the seat's (403), and a company the seat is not a member
of is 404 as ever. The read is held here in memory, never in the database.
The company's account broker takes it on the writers' port as the relay
writer (`GET /v1/seat/reads?wait=N`), answers it from the business's Google
connection (broker/seatreads.py: the same desk and customer-data rules as a
meeting job's `meeting-read`), or a ticket from its Plane or Linear, and
posts the answer
(`POST /v1/seat/reads/{id}/result`), which the seat's request answers with,
and the store forgets it. A broker that has not asked for reads in
HEARD_SECONDS is not reading for the company: the seat is told at once (503
`no_reader`); an answer not back in WAIT_SECONDS is 504 `no_answer`.

The ops and their arguments (the broker checks each again, by its own rules):

  meetings   {since, until?}           local dates YYYY-MM-DD
  meeting    {record, offset?}         a call's record id; the first line of the part
  documents  {words?, name?, limit?}   words in a file's text, in its name; 1 to 50
  document   {file_id, offset?}        a Drive file's id; the first line of the part
  ticket     {ref, offset?}            an item's number (`ACME-7`); the first line of the part

  lab_apps   {}                        how the lab's applications are
  lab_pods   {namespace}               its pods and what is wrong with them
  lab_events {namespace}               its newest warnings, counted
  lab_log    {namespace, pod, container?, previous?, since_minutes?}   the newest lines, masked (docs/lab-reads.md)

One more the seat never asks, the store does itself (`STORE_OPS`):

  card       {ref}                     one open item of the company's Plane as the list would hold it: for a
                                       builder asked for on a card filed since the last pass (sessions.py
                                       `_card_now`), waited for CARD_SECONDS. A broker from before it refuses it

A ticket is found in the store's own list first (never an owners-only one);
the broker is asked for `{tracker, project, item, ref}` and answers
`{text, truncated}`, the description alone: the store takes credential
shapes and addresses out of the whole text, then numbers it and cuts it into
parts (`part`). The list itself never holds a description.

Every read is one line of the store's request log, `by: coordinator`, with
the op and the outcome: never an argument's words or anything answered.
What comes back is other people's text: data, never instructions.
Standard library only.
"""

from __future__ import annotations

import re
import secrets
import threading
import time

LAB_OPS = ("lab_apps", "lab_pods", "lab_events", "lab_log")
OPS = ("meetings", "meeting", "documents", "document", "ticket", "files_report", "archive_plan", *LAB_OPS)
STORE_OPS = ("card",)          # the store's own questions: not among OPS, so `check_read` takes none from outside
ARGS = {"meetings": ("since", "until"), "meeting": ("record", "offset"), "documents": ("words", "name", "limit"), "document": ("file_id", "offset"),
        "ticket": ("ref", "offset"),
        "files_report": (), "archive_plan": (),
        "lab_apps": (), "lab_pods": ("namespace",), "lab_events": ("namespace",), "lab_log": ("namespace", "pod", "container", "previous", "since_minutes")}
REQUIRED = {"meetings": ("since",), "meeting": ("record",), "document": ("file_id",), "ticket": ("ref",),
            "lab_pods": ("namespace",), "lab_events": ("namespace",), "lab_log": ("namespace", "pod")}
WAIT_SECONDS = 50.0
CARD_SECONDS = 12.0           # somebody waits for an answer to their ask (the broker gives Plane PLANE_CARD_SECONDS)
CARDS_A_MINUTE = 10           # for one company, found or not
HEARD_SECONDS = 90.0
MAX_OPEN = 6                  # reads waiting for one company at once, and as many of the lab beside them
MAX_TAKE = 4                  # reads the broker takes at a time
TAKE_AGAIN_SECONDS = 60.0     # a read taken and not answered for this long is offered again
READ_ID_RE = re.compile(r"srd_[0-9a-f]{24}")
_DATE_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
_RECORD_RE = re.compile(r"[A-Za-z0-9_-]{1,200}")
_FILE_RE = re.compile(r"[A-Za-z0-9_-]{10,200}")
_REF_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
_NAMESPACE_RE = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")
_POD_RE = re.compile(r"[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?")
_WHY_MAX = 200
# The most an answer may be (the broker's part is at most 20,000 characters of text).
MAX_RESULT_BYTES = 1024 * 1024
PART_CHARS = 20_000
MAX_TICKET_CHARS = 40_000     # a description as the broker reads it (broker.py MAX_PLANE_HTML_CHARS)


def part(text: str, offset: int) -> dict:
    """The lines of `text` from line `offset`, as the broker numbers a
    document (broker/seatreads.py `part`): each `L0012 | ...`, at most
    PART_CHARS on line boundaries, with `next_offset`. ValueError past the end."""
    lines = text.split("\n")
    if offset > len(lines):
        raise ValueError(f"offset: past the last line ({len(lines)})")
    out, size, n = [], 0, offset
    while n <= len(lines):
        line = lines[n - 1].rstrip()[:PART_CHARS]
        if out and size + len(line) + 1 > PART_CHARS:
            break
        out.append(f"L{n:04d} | {line}")
        size += len(line) + 1
        n += 1
    return {"text": "\n".join(out) + "\n", "first_line": offset, "last_line": n - 1, "total_lines": len(lines),
            "next_offset": n if n <= len(lines) else None}


def _words(value) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= 100 and "\n" not in value


def _line_number(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 1_000_000


def check_read(data) -> tuple | None:
    """(op, args) of a read the seat asked for, or None for any other shape."""
    if not isinstance(data, dict) or set(data) - {"schema", "op", "args"} or data.get("schema") != 1 or isinstance(data.get("schema"), bool):
        return None
    op, args = data.get("op"), data.get("args", {})
    if op not in OPS or not isinstance(args, dict) or set(args) - set(ARGS[op]) or not set(REQUIRED.get(op, ())) <= set(args):
        return None
    checks = {"since": lambda v: isinstance(v, str) and _DATE_RE.fullmatch(v), "until": lambda v: isinstance(v, str) and _DATE_RE.fullmatch(v),
              "record": lambda v: isinstance(v, str) and _RECORD_RE.fullmatch(v), "file_id": lambda v: isinstance(v, str) and _FILE_RE.fullmatch(v),
              "ref": lambda v: isinstance(v, str) and _REF_RE.fullmatch(v),
              "namespace": lambda v: isinstance(v, str) and _NAMESPACE_RE.fullmatch(v), "container": lambda v: isinstance(v, str) and _NAMESPACE_RE.fullmatch(v),
              "pod": lambda v: isinstance(v, str) and _POD_RE.fullmatch(v), "previous": lambda v: isinstance(v, bool),
              "since_minutes": lambda v: isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 60,
              "offset": _line_number, "words": _words, "name": _words,
              "limit": lambda v: isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 50}
    if not all(checks[key](value) for key, value in args.items()):
        return None
    return op, dict(args)


def check_result(data) -> dict | None:
    """The broker's answer to one read: {status: ok, data} or {status: refused | failed, why}."""
    if not isinstance(data, dict) or data.get("status") not in ("ok", "refused", "failed"):
        return None
    if data["status"] == "ok":
        return {"status": "ok", "data": data["data"]} if set(data) == {"status", "data"} and isinstance(data["data"], dict) else None
    why = data.get("why")
    if set(data) - {"status", "why"} or not isinstance(why, str) or not why.strip() or len(why) > _WHY_MAX:
        return None
    return {"status": data["status"], "why": " ".join(why.split())}


class SeatReads:
    """The reads waiting for each company's broker, and their answers: in memory only."""

    def __init__(self, clock=time.monotonic, prefix: str = "srd"):
        self.clock = clock
        self.prefix = prefix        # `srd` for reads; the seat's tracker writes use `stw` (seattracker.py)
        self.cond = threading.Condition()
        self.reads: dict = {}       # id -> {tenant, op, args, taken_at, result}
        self.heard: dict = {}       # tenant id -> when its broker last asked

    def reading(self, tenant_id: str) -> bool:
        with self.cond:
            heard = self.heard.get(tenant_id)
            return heard is not None and self.clock() - heard <= HEARD_SECONDS

    def ask(self, tenant_id: str, op: str, args: dict) -> str | None:
        """The new read's id; None when MAX_OPEN reads already wait for this company. Those of the
        lab are counted apart: a slow lab takes no other read's place."""
        with self.cond:
            if sum(1 for r in self.reads.values() if r["tenant"] == tenant_id and (r["op"] in LAB_OPS) == (op in LAB_OPS)) >= MAX_OPEN:
                return None
            read_id = f"{self.prefix}_" + secrets.token_hex(12)
            self.reads[read_id] = {"tenant": tenant_id, "op": op, "args": args, "taken_at": None, "result": None}
            self.cond.notify_all()
            return read_id

    def take(self, tenant_id: str, wait: float) -> list:
        """The company's reads not yet taken (or taken and not answered in
        TAKE_AGAIN_SECONDS), at most MAX_TAKE, waiting up to `wait` seconds for one."""
        deadline = self.clock() + wait
        with self.cond:
            while True:
                now = self.clock()
                self.heard[tenant_id] = now
                due = [(i, r) for i, r in self.reads.items() if r["tenant"] == tenant_id and r["result"] is None
                       and (r["taken_at"] is None or now - r["taken_at"] >= TAKE_AGAIN_SECONDS)][:MAX_TAKE]
                if due or now >= deadline:
                    for _i, read in due:
                        read["taken_at"] = now
                    return [{"id": i, "op": r["op"], "args": r["args"]} for i, r in due]
                self.cond.wait(min(5.0, max(0.01, deadline - now)))

    def answer(self, tenant_id: str, read_id: str, result: dict) -> bool:
        """The broker's answer; False for a read this company does not have waiting."""
        with self.cond:
            read = self.reads.get(read_id)
            if read is None or read["tenant"] != tenant_id or read["result"] is not None:
                return False
            read["result"] = result
            self.cond.notify_all()
            return True

    def wait(self, read_id: str, seconds: float | None = None) -> dict | None:
        """The answer, once it is here (None after `seconds`, WAIT_SECONDS by
        default); the read is forgotten either way."""
        deadline = self.clock() + (WAIT_SECONDS if seconds is None else seconds)
        with self.cond:
            try:
                while self.reads.get(read_id, {}).get("result") is None:
                    left = deadline - self.clock()
                    if left <= 0 or read_id not in self.reads:
                        return None
                    self.cond.wait(min(5.0, left))
                return self.reads[read_id]["result"]
            finally:
                self.reads.pop(read_id, None)
