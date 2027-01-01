"""Task hand-overs, wired to the work run and the tracker (ticket 4881,
control#5589): the path that records a hand-over, tells the task's existing
tracker item, and gives the notes to the run that takes the task on.

handover.py makes and checks one record; trackers.py `handover_update`
makes the tracker's comment from one. This module joins them:

  1. A run hands its task over by writing `OUT/handover.json` (`FILE`):

         {"to": {"kind": "ghost", "id": "orbit"},
          "done": [...], "learned": [...], "left": [...],
          "work": [{"kind": "pull", "ref": "app#19"}]}

     The finish job (scripts/work.py `record_handover`) reads it with
     `request`, makes the record with `submit` from the task's chain as the
     Reviews ledger holds it (the giver is the run's ghost, never what the
     file says), and appends one line (`comment`). A retry of the same
     hand-over, by the same giver to the same receiver with the same notes
     and work, is the record already there: no second line.
  2. The tick turns each recent record of a task with a tracker item into
     one keyed update (`tracker_updates`): the key is the task and the
     record's number, so the broker writes each hand-over once however
     often it is sent.
  3. The next run of the task reads the chain's newest record and starts
     with its notes and work links (`context`).

The line, in the `Reviews` ledger of the control repository, written by the
finish job as github-actions[bot], beside the handoff notes:

    <!-- agent-handover task=app#7 seq=2 run=123 -->
    {"schema":1,"task":"app#7","seq":2,...}

A line another author wrote, or one that does not read back as a record
(handover.verify, its marker matching it), is not read. Whether a person
edited a line is not asked: an edit check makes its ledger edit-sensitive,
which tests/test_ledger_classes.py must name (a follow-up), and the Reviews
ledger already is. Two lines with the same task and number (two finish jobs at once) are
one: the first written counts, and the later one is named in `problems`.

Standard library only.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from . import handover, prompts, trackers

__all__ = ["FILE", "MAX_FILE_BYTES", "RESEND_HOURS", "task_of", "request", "comment", "entries", "chain_for", "submit", "context",
           "tracker_updates", "PLAYBOOK"]

FILE = "handover.json"
MAX_FILE_BYTES = 16 * 1024
# The tick sends a hand-over's update this long after it was made (as trackeritems.RESEND_HOURS): a tick that died before
# the broker took it is followed by one that sends it again, and the broker answers `present` for one it has.
RESEND_HOURS = 48
MAX_COMMENT_CHARS = 60000
_LINE = re.compile(r"\A<!-- agent-handover task=(\S{1,112}) seq=([1-9][0-9]{0,2}) run=([0-9]{1,15}) -->\n")
REQUEST_KEYS = {"to", "done", "learned", "left", "work"}

PLAYBOOK = """
## Handing the task over

Finish the task yourself whenever you can. `OUT/handover.json` does not end it for you and does not choose who goes on: the system
picks the next run, and its `to` is your advice to it. Write it only when you stop anyway with work left (no time left, or a part only
another role can do), beside your handoff note and what you committed: {"to": {"kind": "ghost" or "line", "id": "<roster id or line
name>"}, "done": [...], "learned": [...], "left": [...], "work": [{"kind": "pull" | "commit" | "issue" | "item" | "run", "ref": "<app#19,
a sha, ABC-12>"}]}. Short lines, at least one note. The system records it on the task and gives it to the next run. Never a credential.
"""


def task_of(repo: str, issue: int, subject: str = "") -> str:
    """The task's identity for life: `repo#n` (the name in lower case, as
    handover.TASK_RE takes it), or the tracker key of work with no issue
    (`plane:ABC-12` gives `ABC-12`)."""
    if not int(issue or 0) and subject:
        return subject.partition(":")[2]
    return f"{str(repo).lower()}#{int(issue)}"


def request(raw: str) -> tuple[dict | None, str]:
    """`OUT/handover.json` as the run wrote it: ({to, notes, work}, '') or
    (None, why it is refused). (None, '') when there is no file."""
    if raw is None or raw == "":
        return None, ""
    if len(raw.encode("utf-8", "surrogatepass")) > MAX_FILE_BYTES:
        return None, f"larger than {MAX_FILE_BYTES} bytes"
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None, "not JSON"
    if not isinstance(data, dict) or not set(data) <= REQUEST_KEYS or "to" not in data:
        return None, f"an object with `to` and only {', '.join(sorted(REQUEST_KEYS))}"
    to = data["to"]
    try:
        if not isinstance(to, dict) or set(to) != {"kind", "id"}:
            raise handover.Invalid("to: an object with kind and id")
        return {"to": handover.party(to["kind"], to["id"]),
                "notes": handover.notes(data.get("done", []), data.get("learned", []), data.get("left", [])),
                "work": handover.links(data.get("work", []))}, ""
    except handover.Invalid as error:
        return None, str(error)


def comment(record: dict, run: int) -> str:
    """The ledger line for one record, its JSON on one line with every
    character that could close the comment or make markup escaped."""
    record = handover.verify(record)
    data = json.dumps(record, ensure_ascii=True, separators=(",", ":"))
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040")
    text = f"<!-- agent-handover task={record['task']} seq={record['seq']} run={int(run)} -->\n{data}"
    if len(text) > MAX_COMMENT_CHARS:
        raise handover.Invalid("hand-over: too long for one ledger line")
    return text


def entries(comments: list[dict], author: str) -> list[dict]:
    """Every hand-over line `author` wrote, oldest first: [{task, seq, run,
    created_at, record}]. A line whose record does not check out, or does
    not match its marker, is not read."""
    out = []
    for item in comments:
        if (item.get("user") or {}).get("login") != author:
            continue
        body = str(item.get("body") or "").replace("\r\n", "\n")
        match = _LINE.match(body)
        if not match:
            continue
        try:
            record = handover.verify(json.loads(body[match.end():].split("\n", 1)[0]))
        except (ValueError, RecursionError):      # handover.Invalid is a ValueError
            continue
        if record["task"] != match.group(1) or record["seq"] != int(match.group(2)):
            continue
        out.append({"task": record["task"], "seq": record["seq"], "run": int(match.group(3)), "created_at": item.get("created_at") or "",
                    "record": record})
    out.sort(key=lambda e: e["created_at"])
    return out


def chain_for(found: list[dict], task: str) -> tuple[list[dict], list[str]]:
    """(the task's chain, oldest first, problems). Of two lines with the same
    number the first written counts; the later is named in problems.
    handover.Invalid when what is left is not one chain."""
    kept: dict[int, dict] = {}
    problems = []
    for entry in found:
        if entry["task"] != task:
            continue
        if entry["seq"] in kept:
            if entry["record"] != kept[entry["seq"]]:
                problems.append(f"hand-over {task}/{entry['seq']} of run {entry['run']} came after another with that number; not read")
            continue
        kept[entry["seq"]] = entry["record"]
    return handover.chain([kept[seq] for seq in sorted(kept)]), problems


def _own_work(record: dict) -> list[dict]:
    return [link for link in record["links"] if link["kind"] != "handover"]


def submit(found: list[dict], task: str, by: dict, to: dict, notes: dict, work: list, at: datetime) -> tuple[dict, bool]:
    """(the record of `by` handing `task` to `to`, whether it is new). Made
    after the chain's newest record, which `by` must hold. When the newest
    is this very hand-over (a retry), it is returned, not new.
    handover.Invalid when it may not be made."""
    records, _problems = chain_for(found, task)
    by, to = handover.party(by["kind"], by["id"]), handover.party(to["kind"], to["id"])
    notes, work = handover.notes(notes["done"], notes["learned"], notes["left"]), handover.links(work)
    if records:
        last = records[-1]
        if last["from"] == by and last["to"] == to and last["notes"] == notes and _own_work(last) == work:
            return last, False
    previous = records[-1] if records else None
    return handover.create(task, by, to, *(notes[key] for key in handover.NOTE_KEYS), work=work, previous=previous, at=at), True


CONTEXT_WORDS = ("\nThis task was handed over: {by} gave it to {to} ({at}). The hand-over below is what they did, learned and left, and the work "
                 "it links. Read it before you change anything; it is their account, so check each part against the code before you build on it.\n")


def context(record: dict | None, tag: str) -> str:
    """The receiving run's block: the newest hand-over, as tagged data."""
    if not record:
        return ""
    record = handover.verify(record)
    who = lambda p: f"{p['kind']} {p['id']}"  # noqa: E731
    return (CONTEXT_WORDS.replace("{by}", who(record["from"])).replace("{to}", who(record["to"])).replace("{at}", record["at"])
            + prompts.block("HAND-OVER OF THIS TASK", handover.render(record), tag))


def tracker_updates(kind: str, found: list[dict], lines: list[dict], now: datetime, hours: int = RESEND_HOURS) -> tuple[list[dict], list[str]]:
    """(the tracker updates, notes) for the hand-overs of the last `hours` of
    every task with an item: `lines` are the source's ledger lines
    (trackers.Source.lines: repo, issue, item, project), the newest per
    issue counting. One update per record, keyed by task and number
    (trackers.handover_update), the assignment left as it is."""
    items: dict[str, dict] = {}
    for line in lines:
        # Work with no issue is its tracker key (`task_of`); an item with an issue is both.
        items[task_of(line["repo"], line["issue"]) if int(line["issue"]) else line["ref"]] = line
        if int(line["issue"]) and line.get("ref"):
            items[line["ref"]] = line
    updates, notes = [], []
    for task in sorted({entry["task"] for entry in found} & set(items)):
        line = items[task]
        try:
            records, problems = chain_for(found, task)
            notes += problems
            for record in records:
                when = datetime.strptime(record["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=now.tzinfo)
                if now - when <= timedelta(hours=hours):
                    updates.append(trackers.handover_update(kind, line["item"], line["project"], record))
        except handover.Invalid as error:
            notes.append(f"the hand-overs of {task} were not sent to its {kind} item: {error}")
    return updates, notes
