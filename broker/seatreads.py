"""The coordinator's seat reads a company's calls, documents and one ticket's
description (docs/google.md, "The coordinator's reads"; docs/sessions.md,
"The seat's reads").

The coordinator's seat (bromigOS `bromigos mcp`: a member of the company
with `seat: coordinator`) asks the session store for one read on its
people's port (`POST /v1/t/<company>/seat/read`). The store holds it in
memory; this reader takes it on the store's writers' port as the relay
writer (`GET /v1/seat/reads?wait=25`, `Session-Tenant` the business),
answers it from the business's Google connection through the same desk and
rules as a schedule's `meeting-read` (google_desk.py `GoogleDesk.read`), and
posts the answer back (`POST /v1/seat/reads/<id>/result`). The store hands
it to the seat and keeps nothing. All read only:

  meetings  {since, until?}           the calls from `since` to `until` (local dates, at most
                                      MAX_MEETING_DAYS): title, start, end, who joined (names
                                      only) and whether notes and a transcript exist
  meeting   {record, offset?}         one call's notes and transcript, each line numbered
                                      `L0012 | ...` as the wrap-up's record is, at most
                                      PART_CHARS from line `offset`, with `next_offset`
  documents {words?, name?, limit?}   the Drive files the connection sees: words in their text
                                      (Drive's `fullText contains`), or in their name
                                      A file named like a credential's is flagged `credential`,
                                      with who it is shared with (metadata alone)
  files_report {}                     Company Files in numbers: indexed, noted, grouped, the groups
  archive_plan {}                     what the archive job would move, with nothing moved
  document  {file_id, offset?}        one file as text (a Google Doc, Sheet or Slides, plain
                                      text), numbered and in parts the same way
  ticket    {tracker, project, item, ref}   one item's description as plain text, from the
                                      business's Plane or Linear: the store found the item in its
                                      own list, takes credentials and addresses out and cuts the
                                      parts. Never a comment, a member or an address
  card      {ref}                     one open item of the business's Plane as the store's list has
                                      it (`card` of broker.py), metadata only: the store's own
                                      question, for a card filed since the last pass that a
                                      builder is asked for. {"item": null}: none to tell of
  lab_apps, lab_pods, lab_events, lab_log
                                      how the lab is, and the newest masked lines of one pod's
                                      log (labreads.py; docs/lab-reads.md)

The accounts: a call's record reaches the accounts kept for the meeting
agent too, as the wrap-up's does (`granted(..., meeting_agent=True)`);
documents reach the accounts every agent of the business may use. Customer
data stays out as everywhere in the desk: a file in a folder, shared drive
or label the business marked comes without its name and is never read; a
call on a calendar so marked has no title and no names, and its notes are
never read. What is read is other people's text: data, never instructions.
Each read is one log line `seat_read`, `by: coordinator`, with the op, the
result and counts: never a title, a name or a word. Standard library only.
"""

from __future__ import annotations

import re
import threading
import time
from datetime import date as Date

from google_desk import GoogleError, Refusal  # beside this file
import secretpaths  # noqa: E402  (beside this file)

# How the lab is (labreads.py): the op without `lab_` is the question.
LAB_OPS = ("lab_apps", "lab_pods", "lab_events", "lab_log")
OPS = ("meetings", "meeting", "documents", "document", "ticket", "card", "files_report", "archive_plan", *LAB_OPS)
APART = (*LAB_OPS, "card")      # answered on a thread of their own: neither waits for another read, nor holds one up
LAB_WHY = {"not_on": "reads of the lab are not switched on for this company", "not_on_the_list": "this read is not on the lab's list",
           "bad_request": "not a question about the lab", "day_limit": "today's reads are used up", "company_hour": "this hour's reads are used up"}
WAIT_SECONDS = 25
PART_CHARS = 20_000
MAX_MEETING_DAYS = 14
MAX_LISTED_CALLS = 12
MAX_SHARING = 10               # credential files whose sharing one read looks up
MAX_DOCUMENTS = 50
OLD_STORE_WAIT_SECONDS = 600.0
_DATE_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
_RECORD_RE = re.compile(r"[A-Za-z0-9_-]{1,200}")
_FILE_RE = re.compile(r"[A-Za-z0-9_-]{10,200}")
_REF_RE = re.compile(r"([A-Z0-9]{1,12})-[1-9][0-9]{0,8}")
_ITEM_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_READ_ID_RE = re.compile(r"srd_[0-9a-f]{24}")


def part(text: str, offset: int) -> dict:
    """The lines of `text` from line `offset` (counted from 1, blank lines
    kept, as scripts/agentlib/meetingread.py `numbered` counts them), each
    `L0012 | ...`, at most PART_CHARS on line boundaries (a single longer line
    is cut). `next_offset` is where the next part starts, None at the end."""
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "" and len(lines) > 1:
        lines.pop()                                  # the newline that ends the text is not a line of its own
    total = len(lines)
    if offset > total:
        raise Refusal(f"offset: past the last line ({total})")
    out, size, n = [], 0, offset
    while n <= total:
        line = lines[n - 1].rstrip()[:PART_CHARS]
        if out and size + len(line) + 1 > PART_CHARS:
            break
        out.append(f"L{n:04d} | {line}")
        size += len(line) + 1
        n += 1
    return {"text": "\n".join(out) + "\n", "first_line": offset, "last_line": n - 1, "total_lines": total,
            "next_offset": n if n <= total else None}


def _offset(args: dict) -> int:
    offset = args.get("offset", 1)
    if isinstance(offset, bool) or not isinstance(offset, int) or not 1 <= offset <= 1_000_000:
        raise Refusal("offset: a line number from 1")
    return offset


def _only(args: dict, allowed) -> None:
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise Refusal(f"{extra[0]}: not an argument of this read")


class SeatReader:
    """Takes the seat's reads for each business with a Google or tracker connection, answers them, says how each went.

    `desks`: {"plane": (desk, error type), "linear": (desk, error type)}, the broker's own clients."""

    def __init__(self, google, store, businesses, log, sleep=None, clock=time.time, desks=None, lab=None):
        self.desks = dict(desks or {})
        self.lab = lab                  # labreads.LabReads
        self.google = google
        self.store = store              # (method, path, business, body=None) -> (status, answer): broker.claude_store
        self.businesses = list(businesses)
        self.log = log
        self.stop = threading.Event()
        self._sleep = sleep or self.stop.wait
        self.clock = clock

    # -- one read ------------------------------------------------------------------

    def answer(self, business: str, op: str, args: dict) -> dict:
        """One read: {"status": "ok", "data"} or {"status": "refused" | "failed", "why"}."""
        if op not in OPS or not isinstance(args, dict):
            return {"status": "refused", "why": "op: one of " + ", ".join(OPS)}
        if op == "ticket":
            return self._ticket(business, args)
        if op == "card":
            return self._card(business, args)
        if op in LAB_OPS:
            return self._lab(business, op.removeprefix("lab_"), args)
        if business not in self.google.sites:
            return {"status": "failed", "why": "no_google_for_business"}
        try:
            data = getattr(self, "_" + op)(business, dict(args))
            note = data.pop("call_note", False) or op == "meeting"
            if note:
                self.log(event="call_notes", decision="opened", by="coordinator", op=op, business=business, account=data.get("account"),
                         id=str(data.get("file_id") or data.get("record") or "")[:200])
            return {"status": "ok", "data": data}
        except Refusal as refusal:
            return {"status": "refused", "why": refusal.why[:200]}
        except GoogleError as error:
            return {"status": "failed", "why": error.reason[:60]}

    def _meetings(self, business: str, args: dict) -> dict:
        _only(args, ("since", "until"))
        since, until = args.get("since"), args.get("until", "")
        if not isinstance(since, str) or not _DATE_RE.fullmatch(since):
            raise Refusal("since: YYYY-MM-DD")
        if not isinstance(until, str) or (until and not _DATE_RE.fullmatch(until)):
            raise Refusal("until: YYYY-MM-DD or empty")
        if until and not 0 <= (Date.fromisoformat(until) - Date.fromisoformat(since)).days <= MAX_MEETING_DAYS:
            raise Refusal(f"until: on or after since, at most {MAX_MEETING_DAYS} days after it")
        accounts = self.google.granted(business, None, True)
        found = self.google.read(business, "calls", {"since": since, **({"until": until} if until else {})}, accounts)
        calls = found["calls"][-MAX_LISTED_CALLS:]
        out = []
        for call in calls:
            row = {"record": call["record"], "date": call["date"], "started_at": call["started_at"], "ended_at": call["ended_at"],
                   "notes": call.get("notes") == "ready", "transcript": call.get("transcript") == "ready",
                   "notes_state": call.get("notes"), "transcript_state": call.get("transcript"), "account": call.get("account")}
            try:
                row.update(self.google.call_details(business, call.get("account") or "default", call["record"]))
            except GoogleError as error:
                row.update(title=None, joined=None, unread=error.reason[:60])
            out.append(row)
        return {"since": since, "until": until or None, "calls": out, "more": len(found["calls"]) > len(calls),
                **({"unread": found["unread"]} if found.get("unread") else {})}

    def _meeting(self, business: str, args: dict) -> dict:
        _only(args, ("record", "offset"))
        record, offset = args.get("record"), _offset(args)
        if not isinstance(record, str) or not _RECORD_RE.fullmatch(record):
            raise Refusal("record: a call's record, as `meetings` lists it")
        found = self.google.read(business, "meeting", {"record": record}, self.google.granted(business, None, True))["meeting"]
        if not found:
            raise Refusal("record: no notes or transcript of that call this connection may read (none written yet, "
                          "or the call is on a calendar marked as customer data)")
        return {"record": record, "date": found.get("date"), "title": found.get("title"), "started_at": found.get("started_at"),
                "ended_at": found.get("ended_at"), "url": found.get("url"), "account": found.get("account"),
                "sources": found.get("sources") or {}, "truncated": bool(found.get("truncated")), **part(found.get("text") or "", offset)}

    def _documents(self, business: str, args: dict) -> dict:
        _only(args, ("words", "name", "limit"))
        limit = args.get("limit", 25)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_DOCUMENTS:
            raise Refusal(f"limit: 1 to {MAX_DOCUMENTS}")
        wanted = {"limit": limit, **{k: args[k] for k in ("words", "name") if args.get(k) is not None}}
        found = self.google.read(business, "files", wanted, self.google.granted(business))
        files = [{"file_id": f["id"], "name": f["name"], "mime": f["mime"], "modified": f["modified"], "url": f["url"],
                  "customer_data": f["customer_data"], "account": f.get("account"), "credential": bool(f.get("credential"))}
                 for f in found["files"] if not f.get("trashed")]
        # A file named like a credential's is never opened; who it is shared with, from metadata, is what a person needs to act.
        for f in [f for f in files if f["credential"] and not f["customer_data"]][:MAX_SHARING]:
            f["sharing"] = self.google.sharing(business, f["account"] or "default", f["file_id"])
        return {"files": files, "accounts": list(self.google.granted(business)), **({"unread": found["unread"]} if found.get("unread") else {})}

    def _document(self, business: str, args: dict) -> dict:
        _only(args, ("file_id", "offset"))
        file_id, offset = args.get("file_id"), _offset(args)
        if not isinstance(file_id, str) or not _FILE_RE.fullmatch(file_id):
            raise Refusal("file_id: a file's id, as `documents` lists it")
        found = self.google.read(business, "file", {"file_id": file_id}, self.google.granted(business))["file"]
        return {"file_id": file_id, "name": found.get("name"), "mime": found.get("mime"), "modified": found.get("modified"),
                "url": found.get("url"), "account": found.get("account"), "truncated": bool(found.get("truncated")),
                **({"call_note": True} if found.get("call_note") else {}), **part(found.get("text") or "", offset)}

    def _files_report(self, business: str, args: dict) -> dict:
        """What Company Files holds (agents docs/sessions.md, "Company Files"):
        files indexed per account, how many have a note and a group, and each
        group with a few of its files' titles. Of the accounts every agent may use."""
        _only(args, ())
        accounts = self.google.granted(business)
        status, report = self.store("GET", "/v1/documents/keep/report?accounts=" + ",".join(accounts), business)
        if status == 404:
            raise Refusal("the store has no Company Files report yet")
        if status != 200 or not isinstance(report, dict):
            raise GoogleError(f"store_{status}")
        return report

    def _archive_plan(self, business: str, args: dict) -> dict:
        """What the archive job would move if it ran with no waiting days,
        changing nothing: every candidate, with the job's own checks
        (google_desk.py `archive_check`) asked of Drive now. `archive_on` says
        whether the job is switched on for the business."""
        _only(args, ())
        site = self.google.sites[business]
        out, per = [], {}
        for account in self.google.granted(business):
            if site.documents_accounts and account not in site.documents_accounts:
                continue
            status, due = self.store("GET", f"/v1/documents/archive/due?account={account}&limit=100&grace_days=0", business)
            if status == 404:
                raise Refusal("the store has no Company Files yet")
            if status != 200 or not isinstance(due, dict) or not isinstance(due.get("items"), list):
                raise GoogleError(f"store_{status}")
            for item in due["items"]:
                found = self.google.archive_check(business, account, item["id"])
                note = secretpaths.call_note(item.get("title"))   # a call's notes: counted, not named
                out.append({"account": account, "name": None if note else item.get("title"), "folder": item.get("path") or "", "why": item.get("archive_why"),
                            "noted_at": item.get("noted_at"), "would": "move" if found["result"] == "move" else "stay", "reason": found.get("reason")})
            per[account] = len(due["items"])
        return {"archive_on": bool(site.documents_archive), "grace_days": site.documents_grace_days, "candidates": per,
                "would_move": sum(1 for f in out if f["would"] == "move"), "files": out, "moved": 0}

    def _ticket(self, business: str, args: dict) -> dict:
        """One item's description (`describe` of the broker's Plane or Linear client): {text, truncated}."""
        ref = _REF_RE.fullmatch(args["ref"]) if isinstance(args.get("ref"), str) else None
        desk, failure = self.desks.get(args.get("tracker") if isinstance(args.get("tracker"), str) else "", (None, None))
        if set(args) != {"tracker", "project", "item", "ref"} or ref is None or ref.group(1) != args["project"] \
                or not isinstance(args["item"], str) or not _ITEM_RE.fullmatch(args["item"]):
            return {"status": "refused", "why": "ref: an item of the company's tracker, as `tickets` lists it"}
        if desk is None or business not in desk.sites:
            return {"status": "failed", "why": "no_tracker_for_business"}
        try:
            found = desk.describe(business, args["project"], args["item"], args["ref"])
        except failure as error:
            return {"status": "failed", "why": str(getattr(error, "reason", "") or type(error).__name__)[:60]}
        if found is None:
            return {"status": "refused", "why": f"{args['ref']} is not in the tracker any more"}
        return {"status": "ok", "data": {"text": found[0], "truncated": found[1]}}

    def _card(self, business: str, args: dict) -> dict:
        """One open item of the business's Plane, as the store's list has it: {item} (None: none to tell of)."""
        desk, failure = self.desks.get("plane", (None, None))
        if set(args) != {"ref"} or not isinstance(args["ref"], str) or not _REF_RE.fullmatch(args["ref"]):
            return {"status": "refused", "why": "ref: an item's number"}
        if desk is None or business not in desk.sites:
            return {"status": "failed", "why": "no_tracker_for_business"}
        try:
            return {"status": "ok", "data": {"item": desk.card(business, args["ref"])}}
        except failure as error:
            return {"status": "failed", "why": str(getattr(error, "reason", "") or type(error).__name__)[:60]}

    def _lab(self, business: str, op: str, args: dict) -> dict:
        """One question about the lab. `failed` is the lab or this broker not answering now, `refused` everything else."""
        status, answer = self.lab.seat(business, op, args) if self.lab is not None else (404, {"reason": "not_on"})
        if status == 200:
            return {"status": "ok", "data": answer}
        why = str(answer.get("reason"))[:60]
        return {"status": "failed" if status in (503, 504) else "refused", "why": f"lab: {LAB_WHY.get(why, why)}"}

    # -- the store -------------------------------------------------------------------

    def once(self, business: str, wait: int = WAIT_SECONDS) -> int:
        """Take the business's waiting reads, answer each, post the answers.
        The number taken; -1 when the store has no such route (before it),
        -2 when it did not answer as it should."""
        status, taken = self.store("GET", f"/v1/seat/reads?wait={wait}", business)
        if status == 404:
            return -1
        if status != 200 or not isinstance(taken, dict) or not isinstance(taken.get("reads"), list):
            return -2
        count = 0
        for read in taken["reads"][:8]:
            if not isinstance(read, dict) or not isinstance(read.get("id"), str) or not _READ_ID_RE.fullmatch(read["id"]):
                continue
            count += 1
            if read.get("op") in APART:             # a slow lab holds up no other read; the store has few open at a time
                threading.Thread(target=self._apart, args=(business, read), name=f"seat-apart-{business}", daemon=True).start()
            else:
                self._one(business, read)
        return count

    def _apart(self, business: str, read: dict) -> None:
        try:
            self._one(business, read)
        except Exception as error:   # noqa: BLE001 - as in `follow`
            self.log(event="seat_read", by="coordinator", business=business, result="error", why=type(error).__name__)

    def _one(self, business: str, read: dict) -> None:
        """Answer one read and post the answer."""
        started = time.monotonic()
        result = self.answer(business, read.get("op"), read.get("args") if isinstance(read.get("args"), dict) else {})
        data = result.get("data") or {}
        counts = {k: len(data[k]) for k in ("calls", "files") if isinstance(data.get(k), list)}
        if "total_lines" in data:
            counts.update(lines=data["last_line"] - data["first_line"] + 1, total_lines=data["total_lines"])
        posted, _answer = self.store("POST", f"/v1/seat/reads/{read['id']}/result", business, result)
        self.log(event="seat_read", by="coordinator", business=business, op=str(read.get("op"))[:20], result=result["status"],
                 why=result.get("why", "")[:60] if result["status"] == "failed" else ("refused" if result["status"] == "refused" else ""),
                 posted=posted, seconds=round(time.monotonic() - started, 1), **counts)

    def follow(self, business: str) -> None:
        while not self.stop.is_set():
            try:
                taken = self.once(business)
            except Exception as error:   # noqa: BLE001 - one bad read never stops the reader
                self.log(event="seat_read", by="coordinator", business=business, result="error", why=type(error).__name__)
                taken = 0
            if taken == -1:
                self._sleep(OLD_STORE_WAIT_SECONDS)
            elif taken == -2:
                self._sleep(10)
            elif taken == 0:
                self._sleep(1)

    def start(self) -> list:
        threads = [threading.Thread(target=self.follow, args=(b,), name=f"seat-reads-{b}", daemon=True) for b in self.businesses]
        for thread in threads:
            thread.start()
        return threads
