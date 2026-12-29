"""A call's wrap-up (docs/meetings.md, "The wrap-up").

`kind: wrapup` reads one call's record (`meeting-read`, every line numbered)
and the tracker (`tracker-read`). Its model job reads the record part by
part, so a long transcript is never one oversized read, and answers for each
part with one JSON object of items, each quoting the record verbatim and
naming the line it is on. Everything after that is code, here, in the file
job:

- **Verify.** An item's quote must be in the record, at the line it names
  or near it (a line found elsewhere is corrected to where it is). An item
  whose quote is nowhere in the record is never filed and is listed under
  "Unverified".
- **Keep the limits.** A qualifier ("for now", "on all accounts", "while we
  get our first customers") is kept with its item only if those words are in
  the record near it.
- **Merge.** Items of the same type whose quotes are the same, or one inside
  the other, are one item: parts overlap and models repeat.
- **Corrections.** An item that says it corrects an earlier statement (a
  figure revised later in the same call) supersedes the item that quotes
  that statement, and the wrap-up says so.
- **Already ticketed.** A ticket ref the model gives counts only if the
  tracker has it; then the item is not filed again.
- **Already on the tracker by other words.** Before it proposes, each ask
  is matched against the tracker snapshot's items (`repeats`): their titles
  and descriptions, and whether the item came from the same call (its
  `meeting:<date>` label, or its text naming the call's date). A sure match
  becomes a comment on that item ("Also raised in the <date> call: ..."),
  not a new proposal; an uncertain one is proposed, its body saying "may
  repeat <ref>". People file items by hand from the same transcript.
- **Asked for, not captured.** Every action, automation ask and implied
  monitor that is verified and not ticketed opens the digest, and becomes a
  proposal in the tracker (at most the job's `may_file`), labelled
  `meeting:<date>`, keyed by the call and the line it was said on
  (`meeting/<date>/L0123`), so a rerun never files it twice. The lead
  decides each like the rest of the backlog (agentlib/planner.py `groom`):
  one with nobody's name on it may start when it is ready under policy.yml;
  money, secrets, sign-ins, legal terms and anything sent in the company's
  name go to the owner. An action the call gave one founder is filed as
  that founder's own, with a due day; any other outward action is never
  filed.

Standard library only.
"""

from __future__ import annotations

import json
import re
from datetime import date as Date, timedelta

from . import saidday, thread, ticketstyle, trackeritems

__all__ = ["TYPES", "AUTOMATION", "part_note", "parse_answer", "verify", "merge", "corrections", "build", "reconcile", "render", "tracker_entries",
           "LABEL", "call_entry", "calls_line", "parse_calls_line", "identity", "key_line", "from_desk_notes",
           "placement", "named_founder", "founders_of", "OWNER_STATES", "routing", "ROUTES"]

TYPES = ("decision", "action", "automation", "open_question", "manual", "suggested", "highlight")
AUTOMATION = ("scheduled", "event", "monitor", "one-off")
CERTAINTY = ("explicit", "implied", "floated")
LABEL = "meeting:{date}"
MAX_ITEMS_PER_PART = 120
MAX_QUOTE = 400
TEXT_BUDGET = 1250           # under the snapshot's 1,500 characters of an item's text, with room for Linear's escapes
NEAR = 3                     # lines either side of the cited line a quote may be on
QUALIFIER_NEAR = 6
_FENCE = re.compile(r"```(?:json|wrapup[-a-z0-9]*)?\s*\n(\{.*?\})\s*\n```", re.S)
_REF = re.compile(r"[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")
_DAY_RE = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

ITEM_KEYS = ("type", "title", "text", "quote", "line", "speaker", "owner", "due", "qualifiers", "certainty", "automation", "ticket", "corrects",
             "outward", "done_when", "about")
ABOUT = ("system", "product")


def part_note(number: int, total: int, first: int, last: int, name: str) -> str:
    """What the model is asked for one part of the record."""
    return f"""

## This run: part {number} of {total} of the call's record

Read `{name}`: lines L{first:04d} to L{last:04d} of `_meeting.md`. The other parts are read separately; keep to this one, but you may open
`_meeting.md` to check what a line refers to. Find EVERYTHING in your part, overlooking nothing:

- `decision`: what was agreed or decided. Keep any limit said with it ("for now", "on all accounts", "until we have data") in `qualifiers`.
- `action`: something someone is to do, with `owner` as said (a person, "X's agents", "the group") or null when unclear, and `due` as said or null.
- `automation`: every ask for something to happen by itself: a scheduled job, a recurring report, an event-driven automation, a one-off build of one.
  Set `automation` to scheduled, event, monitor or one-off. When a complaint like "nobody caught it", "it never worked and we didn't know" or
  "make sure it isn't hurting our views" only makes sense with a standing check, add a `monitor` item with `certainty` "implied", even though
  nobody asked for the mechanism. "Make sure we are putting it in motion" after the call is a follow-through check: a monitor too.
- `open_question`: asked and not answered, or deferred.
- `manual`: what was said to stay manual, or to need a person's yes before it happens (a gate). Outward actions (messages to customers or
  partners, posts, ad spend) are always the founders': set `outward` true on any item that is one.
- `suggested`: proposed (often by the assistant) and not clearly agreed by a founder.
- `highlight`: a fact or number worth remembering. If a figure is corrected later in the call, the later item has `corrects` with the earlier
  line and quote.

For every item, also say what it is about in `about`: "system" when it is a complaint about, or a fix asked for in, how the agent system itself
behaved (the ghosts, VECTOR and its desk in the call, the wrap-up, the briefs and pages, the schedules, the tickets it files, the trackers it
keeps); "product" for everything else, the company's own product, customers and business included. For a "system" item, write `text` in plain
words about the system's behaviour, naming people outside the company only by their company or role, never by name, and nothing about a customer.

Your final answer for this run is not a digest: it is ONE fenced json block and nothing else, {{"items": [ ... ]}}, each item an object with exactly these keys:
"type", "title" (the outcome, at most 65 characters, starting with a verb for an action or automation, plain words, no code),
"text" (one plain sentence), "quote" (the exact words from the record that show it, copied character for character, at most 300 characters),
"line" (the number of the line the quote is on, as a whole number), "speaker" (as the record names them, or null), "owner", "due",
"qualifiers" (a list of exact phrases from the record, or []), "certainty" (explicit, implied or floated), "automation" (or null),
"ticket" (a tracker ref the record or `_tracker.json` shows already covers it, like ABC-12, or null), "corrects" (null, or
{{"line": <number>, "quote": "<the earlier words>"}}), "outward" (true or false), "done_when" (how anyone could tell it is done, or null), "about" ("system" or "product").
Quote; never paraphrase into the quote. Leave out nothing because it seems small or was said in passing.
"""


def _text(value, limit: int) -> str:
    return " ".join(_CONTROL.sub("", value).split())[:limit] if isinstance(value, str) else ""


def _norm(value: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (value or "").lower()).split())


def parse_answer(answer: str) -> tuple[list, list[str]]:
    """Every part's items from the model job's answer (one fenced json block
    per part), each held to its fields; and notes for what was dropped."""
    items, notes = [], []
    for number, match in enumerate(_FENCE.finditer(answer or ""), 1):
        try:
            data = json.loads(match.group(1))
        except ValueError:
            notes.append(f"part {number}: the answer was not JSON")
            continue
        raw = data.get("items") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            notes.append(f"part {number}: no list of items")
            continue
        for entry in raw[:MAX_ITEMS_PER_PART]:
            made = _item(entry)
            if made is None:
                notes.append(f"part {number}: dropped an item of another shape")
            else:
                items.append(made)
    return items, notes


def _item(entry) -> dict | None:
    if not isinstance(entry, dict) or entry.get("type") not in TYPES:
        return None
    line = entry.get("line")
    quote = _text(entry.get("quote"), MAX_QUOTE)
    if isinstance(line, bool) or not isinstance(line, int) or line < 1 or not quote:
        return None
    corrects = entry.get("corrects")
    if isinstance(corrects, dict) and isinstance(corrects.get("line"), int) and not isinstance(corrects.get("line"), bool) and _text(corrects.get("quote"), MAX_QUOTE):
        corrects = {"line": corrects["line"], "quote": _text(corrects["quote"], MAX_QUOTE)}
    else:
        corrects = None
    ticket = entry.get("ticket") if isinstance(entry.get("ticket"), str) and _REF.fullmatch(entry["ticket"]) else None
    return {
        "type": entry["type"], "title": _text(entry.get("title"), 65), "text": _text(entry.get("text"), 400) or quote, "quote": quote, "line": line,
        "speaker": _text(entry.get("speaker"), 80) or None, "owner": _text(entry.get("owner"), 80) or None, "due": _text(entry.get("due"), 60) or None,
        "qualifiers": [q for q in (_text(q, 80) for q in entry.get("qualifiers") or [] if isinstance(q, str)) if q][:6],
        "certainty": entry.get("certainty") if entry.get("certainty") in CERTAINTY else "explicit",
        "automation": entry.get("automation") if entry.get("automation") in AUTOMATION else None, "ticket": ticket, "corrects": corrects,
        "outward": entry.get("outward") is True, "done_when": _text(entry.get("done_when"), 300) or None,
        # What the model said it is about (agentlib/systemwork.py sorts it); None when it said neither.
        "about": entry.get("about") if entry.get("about") in ABOUT else None,
        "lines": [line],
    }


def _find(quote: str, lines: list[str], near: int) -> int | None:
    """The line a quote is on: near `near` first, else anywhere; None when
    the record does not have it. Quotes may run across a line break."""
    wanted = _norm(quote)
    if not wanted:
        return None
    normed = [_norm(text) for text in lines]

    order = sorted(range(len(lines)), key=lambda i: (abs(i + 1 - near), i))
    for index in order:
        if wanted in normed[index]:
            return index + 1
    for index in order:
        if index + 1 < len(normed) and wanted in normed[index] + " " + normed[index + 1]:
            return index + 1
    return None


def verify(items: list, lines: list[str]) -> tuple[list, list]:
    """(the items whose quote is in the record, each at its true line and
    with only the qualifiers the record has near it; the ones that are not)."""
    good, bad = [], []
    for item in items:
        found = _find(item["quote"], lines, item["line"])
        if found is None:
            bad.append(item)
            continue
        window = _norm(" ".join(lines[max(0, found - 1 - QUALIFIER_NEAR):found + QUALIFIER_NEAR]))
        kept = [q for q in item["qualifiers"] if _norm(q) and _norm(q) in window]
        corrects = item["corrects"]
        if corrects:
            earlier = _find(corrects["quote"], lines, corrects["line"])
            corrects = {"line": earlier, "quote": corrects["quote"]} if earlier else None
        good.append(dict(item, line=found, lines=[found], qualifiers=kept, corrects=corrects))
    return good, bad


def merge(items: list) -> list:
    """Items of the same type whose quotes are the same, or one inside the
    other, are one item: the longer quote stays, the lines and qualifiers
    are joined, an owner or due date one of them knew is kept."""
    out: list = []
    for item in sorted(items, key=lambda i: (i["line"], -len(i["quote"]))):
        q = _norm(item["quote"])
        twin = next((o for o in out if o["type"] == item["type"] and (q in _norm(o["quote"]) or _norm(o["quote"]) in q)), None)
        if twin is None:
            out.append(dict(item, lines=list(item["lines"]), qualifiers=list(item["qualifiers"])))
            continue
        if len(item["quote"]) > len(twin["quote"]):
            twin.update(quote=item["quote"], text=item["text"], title=item["title"] or twin["title"])
        twin["lines"] = sorted(set(twin["lines"]) | set(item["lines"]))
        twin["qualifiers"] = list(dict.fromkeys(twin["qualifiers"] + item["qualifiers"]))
        for key in ("owner", "due", "ticket", "automation", "done_when", "corrects", "about"):
            twin[key] = twin.get(key) or item.get(key)
        twin["outward"] = twin["outward"] or item["outward"]
        if CERTAINTY.index(item["certainty"]) < CERTAINTY.index(twin["certainty"]):
            twin["certainty"] = item["certainty"]
    return out


def corrections(items: list) -> list:
    """Each item that corrects an earlier statement supersedes the items
    quoting it: they get `superseded_by` (the later line), and the later one
    keeps where it corrected. Later in the call wins."""
    for later in items:
        corrects = later.get("corrects")
        if not corrects:
            continue
        earlier_q = _norm(corrects["quote"])
        for earlier in items:
            if earlier is later or earlier["line"] >= later["line"]:
                continue
            if earlier_q and (earlier_q in _norm(earlier["quote"]) or _norm(earlier["quote"]) in earlier_q):
                earlier["superseded_by"] = later["line"]
    return items


def build(answer: str, record_text: str, refs: set) -> dict:
    """The wrap-up's items from the model's answer and the record: verified,
    merged, corrected, and marked ticketed only where the tracker has the
    ref. {"items", "unverified", "notes", "uncaptured"}."""
    lines = record_text.replace("\r\n", "\n").split("\n")
    raw, notes = parse_answer(answer)
    good, bad = verify(raw, lines)
    items = corrections(merge(good))
    for item in items:
        if item["ticket"] and item["ticket"] not in refs:
            notes.append(f"L{item['line']:04d}: {item['ticket']} is not in the tracker; the item counts as not ticketed")
            item["ticket"] = None
    uncaptured = [i for i in items if i["type"] in ("action", "automation") and not i["ticket"] and not i.get("superseded_by")]
    return {"items": items, "unverified": bad, "notes": notes, "uncaptured": uncaptured}


HANDED_OVER = ("recorded", "started", "proposed", "never")


def reconcile(built: dict, heard: list, record_text: str) -> dict:
    """What VECTOR's desk heard while the call was on (agentlib/desk.py
    `live_items`), checked against the call's record: the wrap-up
    reconciles instead of discovering everything again.

    - Each item's words are looked for in the record (the same check as the
      model's items). Found: it matches the wrap-up's item at that line or
      with those words, which it confirms. When the reading missed it, it
      becomes an item of its own at the record's line, so it is corrected to
      the record. Either way the record's line is its lasting identity
      (`meeting/<date>/L0123`).
    - One handed over during the call (filed, started, waiting for a yes or
      refused by policy) counts as already filed: never filed twice.
    - Not found: listed under "Heard in the call, not in the record" and
      never filed.
    - Taken back in the call: left out.

    Returns `built`, with `uncaptured` worked out again and `heard_unverified`."""
    lines = record_text.replace("\r\n", "\n").split("\n")
    built.setdefault("heard_unverified", [])
    for live in heard:
        if live["state"] == "withdrawn":
            continue
        at = _find(live["quote"], lines, 1)
        if at is None:
            built["heard_unverified"].append(live)
            continue
        q = _norm(live["quote"])
        same = [i for i in built["items"] if not i.get("superseded_by") and (at in i["lines"] or q in _norm(i["quote"]) or _norm(i["quote"]) in q)]
        match = next((i for i in same if i["type"] == live["type"]), same[0] if same else None)
        if match is None:
            made = _item({"type": live["type"], "title": live["title"], "quote": live["quote"], "line": at, "speaker": live["speaker"],
                          "owner": live["owner"], "due": live["due"], "certainty": live["certainty"], "outward": live["outward"]})
            good = verify([made], lines)[0] if made else []
            if not good:
                built["heard_unverified"].append(live)
                continue
            match = good[0]
            built["items"].append(match)
        match["live"] = {"identity": live["identity"], "state": live["state"], "ref": live["ref"]}
        # A ref with no ticket: the desk changed that existing item in the call (callchanges.py), so the ask is on the tracker.
        if live["state"] in HANDED_OVER or live["ticket"] or live.get("ref"):
            match["live_filed"] = True
    built["items"].sort(key=lambda i: i["line"])
    built["uncaptured"] = [i for i in built["items"] if i["type"] in ("action", "automation") and not i["ticket"] and not i.get("superseded_by")
                           and not i.get("live_filed")]
    return built


MARKER_RE = re.compile(r"<!-- agent-wrapup record=([0-9a-f]{16}) ")
_BLOCK_RE = re.compile(r"<!-- agent-wrapup record=([0-9a-f]{16}) date=(20[0-9]{2}-[0-9]{2}-[0-9]{2}) next=(20[0-9]{2}-[0-9]{2}-[0-9]{2}|none)\n"
                       r"(\[.*?\])\nagent-wrapup -->", re.S)
_NEXT_CALL = re.compile(r"^[ \t]*next call:[ \t]*(20[0-9]{2}-[0-9]{2}-[0-9]{2})[ \t]*$", re.I | re.M)
CARRY_TYPES = ("action", "automation", "open_question")
MAX_CARRY = 80
CARRY_QUOTE = 300            # the store's most (sessions/calls.py MAX_QUOTE)


def fingerprint(record: dict) -> str:
    """A record's fingerprint: its date and text. An edited record is a new
    one, wrapped up again (the keys keep its items from being filed twice)."""
    import hashlib
    return hashlib.sha256(f"{record['date']}\n{record['text']}".encode("utf-8")).hexdigest()[:16]


def next_call(text: str) -> tuple:
    """(the next call's date, its line) when the record has a line `Next
    call: YYYY-MM-DD` (docs/meetings.md), the last such line winning;
    (None, None) without one."""
    found = list(_NEXT_CALL.finditer(text or ""))
    if not found:
        return None, None
    return found[-1].group(1), text[:found[-1].start()].count("\n") + 1


def was_proposed(item: dict, entries: list) -> bool:
    """Whether this run proposed this very ask: the key `tracker_entries`
    set on it is one of `entries`. Never by line: two asks said on one line
    share it, and only the one proposed carries the key."""
    return item.get(PROPOSED_AS) in {e["identity"] for e in entries}


def carry(meeting: dict, built: dict, entries: list) -> list:
    """What the next brief carries forward from this call: every action,
    automation ask and open question still standing, with its identity
    (the call and line), owner, due date, the ticket the tracker already
    had, and whether this run proposed it or left it with the founders."""
    out = []
    for item in built["items"]:
        if item["type"] not in CARRY_TYPES or item.get("superseded_by") or identity(meeting, item["line"]) is None:
            continue
        out.append({"identity": identity(meeting, item["line"]), "type": item["type"], "automation": item["automation"],
                    "title": (item["title"] or item["text"])[:65], "owner": item["owner"], "due": item["due"], "ticket": item["ticket"],
                    "proposed": was_proposed(item, entries) or bool(item.get("live_filed")), "outward": item["outward"], "lines": item["lines"][:3],
                    # A founder's own item, filed for them this run (`tracker_entries`): who, and its day.
                    **({"founder": item[OWN]["called"], "day": item[OWN]["day"]} if item.get(OWN) and was_proposed(item, entries) else {}),
                    # The exact words and who said them, for the company's memory of calls (the store keeps them
                    # 90 days, class sensitive: agentlib/callevents.py `quote_events`).
                    "quote": item["quote"][:CARRY_QUOTE], "speaker": item["speaker"],
                    **({"live": item["live"]["ref"] or item["live"]["identity"]} if item.get("live_filed") else {})})
    return out[:MAX_CARRY]


CARRY_BUDGET = 36000         # characters of the block: with the digest's other marks, well under what GitHub takes (agentlib/ghbody.py)
CARRY_QUOTES = (CARRY_QUOTE, 160, 80, 0)


def block(fp: str, date: str, next_date: str | None, carried: list) -> str:
    """The wrap-up's machine block, in the digest's footer (the file job
    writes it; the model's text never can, neutralise defuses comments).
    Every item, always: a call too long for CARRY_BUDGET keeps each item's
    quote shorter (CARRY_QUOTES), then its text unescaped, never fewer items
    (2026-12-11: a 35-minute call's block and requests passed what GitHub
    takes in an issue, and nothing was filed)."""
    for most, ascii_only in [(most, True) for most in CARRY_QUOTES] + [(0, False)]:
        shown = [dict(item, quote=str(item.get("quote") or "")[:most] or None) if isinstance(item, dict) else item for item in carried]
        # A quote or a title that says `-->` would end the comment early: in JSON it is the same string as `--\u003e`.
        data = json.dumps(shown, separators=(',', ':'), ensure_ascii=ascii_only).replace("-->", "--\\u003e")
        if len(data.encode("utf-8")) <= CARRY_BUDGET:
            break
    return f"<!-- agent-wrapup record={fp} date={date} next={next_date or 'none'}\n{data}\nagent-wrapup -->"


# The wrap-up's ledger of calls (docs/meetings.md, "Every call, once"): one
# line in a digest's footer naming each Meet call it wrapped up, by its
# conference record and the parts Meet had written (n notes, t transcript),
# where a backfill started and how many dates still wait. The file job writes
# it; a model's text never can (neutralise defuses comments).
CALLS_RE = re.compile(r"<!-- agent-wrapup-calls since=(20[0-9]{2}-[0-9]{2}-[0-9]{2}|none) waiting=([0-9]{1,3}) calls=([A-Za-z0-9_+,-]{0,4000}) -->")
CALL_ENTRY_RE = re.compile(r"([A-Za-z0-9_-]{1,200})\+(n?t?)")
MAX_LEDGER_CALLS = 20


def call_entry(call: dict) -> str:
    """One call's ledger entry: `<record>+<parts>` (`rec-29+nt`)."""
    parts = "".join(letter for part, letter in (("notes", "n"), ("transcript", "t")) if part in (call.get("parts") or ()))
    return f"{call['record']}+{parts}"


def calls_line(calls: list, since: str = "", waiting: int = 0) -> str:
    entries = [call_entry(c) for c in calls if isinstance(c, dict) and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", str(c.get("record") or ""))]
    return f"<!-- agent-wrapup-calls since={since or 'none'} waiting={max(0, min(int(waiting), 999))} calls={','.join(entries[:MAX_LEDGER_CALLS])} -->"


# Who of the founders the call's event invited was not in it (docs/meetings.md,
# "A recap for a founder who missed the call"), by Meet's own list of who
# joined: the file job writes it, a model's text never can, and the tick
# turns it into one `call.missed` for the store, which tells each of them once.
MISSED_RE = re.compile(r"<!-- agent-wrapup-missed date=(20[0-9]{2}-[0-9]{2}-[0-9]{2}) record=([A-Za-z0-9_-]{1,200}) "
                       r"whom=([A-Za-z0-9][A-Za-z0-9_.-]{0,63}(?:,[A-Za-z0-9][A-Za-z0-9_.-]{0,63}){0,11}) -->")


def missed_line(date: str, record: str, whom: list) -> str:
    """The missed line, or '' when nobody missed it (or the call has no Meet record)."""
    names = sorted({n for n in whom if isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", n)})[:12]
    if not names or not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", str(date or "")) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", str(record or "")):
        return ""
    return f"<!-- agent-wrapup-missed date={date} record={record} whom={','.join(names)} -->"


def parse_missed_line(body: str) -> dict | None:
    """The last missed line in a digest: {date, record, whom}; None without one."""
    found = None
    for match in MISSED_RE.finditer(body or ""):
        found = {"date": match.group(1), "record": match.group(2), "whom": sorted(set(match.group(3).split(",")))}
    return found


def parse_calls_line(body: str) -> dict | None:
    """The last calls line of a digest: {since, waiting, calls: {record:
    parts}}, or None without one."""
    found = list(CALLS_RE.finditer(body or ""))
    if not found:
        return None
    last = found[-1]
    calls = {}
    for entry in filter(None, last.group(3).split(",")):
        match = CALL_ENTRY_RE.fullmatch(entry)
        if match:
            calls[match.group(1)] = "".join(sorted(set(calls.get(match.group(1), "") + match.group(2)), key="nt".index))
    return {"since": None if last.group(1) == "none" else last.group(1), "waiting": int(last.group(2)), "calls": calls}


def from_desk_notes(body: str) -> bool:
    """Whether a digest wrapped up VECTOR's desk's notes (its first line
    names them, `render` from `meetingread.from_desk`'s title): one call the
    desk was in, never its date's other calls."""
    first = (body or "").lstrip().split("\n", 1)[0]
    return re.match(r"Wrap-up of the call of 20[0-9]{2}-[0-9]{2}-[0-9]{2} \(VECTOR(?:'|&#39;|\\')s notes of the call of ", first) is not None


def key_line(meeting: dict, line: int) -> int | None:
    """The line number in an item's key (`meeting/<date>/L<n>`): the record's
    line, or, for one Meet call's own record, its slot (agentlib/
    meetingread.py `slot_of`) then the line in four digits (`L870012`), so
    two calls of one date never share a key. None for a line past 9999 of a
    slotted record (it cannot be keyed; it stays in the wrap-up)."""
    slot = meeting.get("slot")
    if not isinstance(slot, int) or isinstance(slot, bool):
        return line
    return slot * 10000 + line if 1 <= line <= 9999 else None


def identity(meeting: dict, line: int) -> str | None:
    """An item's lasting identity: the call and the line it was said on."""
    at = key_line(meeting, line)
    return f"meeting/{meeting['date']}/L{at:04d}" if at is not None else None


def marker(record: dict) -> str:
    return block(fingerprint(record), record["date"], None, [])


def parse_block(body: str) -> dict | None:
    """The last wrap-up block in a digest: {record, date, next, items}, each
    item held to its fields; None without one."""
    found = None
    for match in _BLOCK_RE.finditer(body or ""):
        try:
            data = json.loads(match.group(4))
        except ValueError:
            continue
        if not isinstance(data, list):
            continue
        items = []
        for entry in data[:MAX_CARRY]:
            if not (isinstance(entry, dict) and isinstance(entry.get("identity"), str) and re.fullmatch(r"meeting/20[0-9]{2}-[0-9]{2}-[0-9]{2}/L[0-9]{4,6}", entry["identity"])
                    and entry.get("type") in CARRY_TYPES):
                continue
            items.append({"identity": entry["identity"], "type": entry["type"], "automation": entry.get("automation") if entry.get("automation") in AUTOMATION else None,
                          "title": _text(entry.get("title"), 65) or entry["identity"], "owner": _text(entry.get("owner"), 80) or None,
                          "due": _text(entry.get("due"), 60) or None, "ticket": entry["ticket"] if isinstance(entry.get("ticket"), str) and _REF.fullmatch(entry["ticket"]) else None,
                          "proposed": entry.get("proposed") is True, "outward": entry.get("outward") is True,
                          "lines": [n for n in entry.get("lines") or [] if isinstance(n, int) and not isinstance(n, bool) and n > 0][:3],
                          "quote": _text(entry.get("quote"), CARRY_QUOTE) or None, "speaker": _text(entry.get("speaker"), 80) or None,
                          "founder": _text(entry.get("founder"), 80) or None,
                          "day": entry["day"] if isinstance(entry.get("day"), str) and _DAY_RE.fullmatch(entry["day"]) else None})
        found = {"record": match.group(1), "date": match.group(2), "next": None if match.group(3) == "none" else match.group(3), "items": items}
    return found


def _src(item: dict) -> str:
    return " ".join(f"[src: L{n:04d}]" for n in item["lines"][:3])


def _line(item: dict, extra: str = "") -> str:
    parts = [item["title"] or item["text"]]
    if item["qualifiers"]:
        parts.append("(" + "; ".join(f'"{q}"' for q in item["qualifiers"]) + ")")
    if extra:
        parts.append(extra)
    if item["ticket"]:
        parts.append(f"(ticket {item['ticket']})")
    if item.get("live"):
        parts.append("(heard live in the call" + ((f"; handed over then: {item['live']['ref']}" if item["live"]["ref"] else "; handed over then")
                                                  if item.get("live_filed") else "") + ")")
    return f"- {' '.join(parts)}: \"{item['quote'][:200]}\" {_src(item)}"


def render(meeting: dict, built: dict, filed: list) -> str:
    """The wrap-up digest. Every line names the record's lines it comes
    from; nothing in it is the model's own claim without a quote."""
    items, uncaptured = built["items"], built["uncaptured"]
    live = [i for i in items if not i.get("superseded_by")]

    def of(kind):
        return [i for i in live if i["type"] == kind]

    out = [f"Wrap-up of the call of {meeting['date']} ({meeting.get('title') or 'call record'}"
           + (f", {meeting['ref']}" if meeting.get("ref") else "") + (f", {meeting['url']}" if meeting.get("url") else "") + ").", ""]
    out += ["## Asked for in the call, not captured anywhere", ""]
    if uncaptured:
        for item in uncaptured:
            note = (f"filed for {item[OWN]['called']}, due {item[OWN]['day']}" if item.get(OWN) and was_proposed(item, filed) else
                    "proposed in the tracker") if was_proposed(item, filed) else "not filed this run (over this job's limit or a founder's own action)"
            if item.get("may_repeat"):
                note += f"; may repeat {item['may_repeat']}"
            label = {"monitor": "monitor (implied)" if item["certainty"] == "implied" else "monitor"}.get(item["automation"] or "", item["automation"] or item["type"])
            out.append(_line(item, f"[{label}; {note}]"))
    else:
        out.append("Nothing: every action and automation ask said in the call has a ticket. [src: L0001]")
    system = built.get("system") or []
    if system:
        out += ["", "## About the agent system", "",
                "Said about how the agent system behaved, not about the company's product: reported to the system's home for its builder lane, "
                "in its own words and naming nobody; nothing of it is filed in this tracker."]
        out += [_line(i, "[reported]" if i.get("reported") else "[not reported: it does not meet the ticket style]") for i in system]
    repeated = [i for i in items if i.get("repeats")]
    if repeated:
        out += ["", "## Already on the tracker", "",
                "Asked for in the call and already filed by other words: a comment on that item says it was raised here too; nothing new is proposed."]
        out += [_line(i) for i in repeated]
    sections = (
        ("Decisions", of("decision"), lambda i: ""),
        ("Action items", of("action"), lambda i: f"[owner: {i['owner'] or 'owner unclear'}" + (f"; due {i['due']}" if i["due"] else "") + "]"),
        ("Automation asks", of("automation"), lambda i: f"[{i['automation'] or 'automation'}, {i['certainty']}]"),
        ("Open questions", of("open_question"), lambda i: ""),
        ("Stays manual, or needs a person's yes", of("manual") + [i for i in live if i["outward"] and i["type"] != "manual"],
         lambda i: "[founders only: an outward action]" if i["outward"] else ""),
        ("Suggested, not agreed", of("suggested"), lambda i: ""),
        ("Highlights", of("highlight"), lambda i: ""),
    )
    for heading, chosen, extra in sections:
        out += ["", f"## {heading}", ""]
        out += [_line(i, extra(i)) for i in chosen] or ["None in the record. [src: L0001]"]
    superseded = [i for i in items if i.get("superseded_by")]
    if superseded:
        out += ["", "## Corrected later in the call", ""]
        for item in superseded:
            out.append(f"- Earlier: \"{item['quote'][:200]}\" {_src(item)}; corrected at L{item['superseded_by']:04d}: the later statement stands. "
                       f"[src: L{item['superseded_by']:04d}]")
    out += ["", "## Handoff brief", ""]
    owners: dict = {}
    for item in [i for i in live if i["type"] in ("action", "automation")]:
        owners.setdefault(item["owner"] or "owner unclear", []).append(item)
    for owner, chosen in sorted(owners.items(), key=lambda kv: (kv[0] == "owner unclear", kv[0])):
        out.append(f"**{owner}**")
        out += [_line(i, "[proposed]" if was_proposed(i, filed) else "") for i in chosen]
    out += ["", "## Where each ask went", "",
            "Every action item and automation ask: a ticket the tracker has, the one founder the call named, or unplaced (nobody has it yet; "
            "a proposal stays unplaced until the tracker makes it a ticket)."]
    placed = placement(meeting, built, filed)
    for item, row in zip([i for i in live if i["type"] in PLACED_TYPES], placed):
        mark = {"ticket": lambda r: f"[ticket: {r['ticket']}]", "founder": lambda r: f"[founder: {r['founder']}]",
                "unplaced": lambda r: f"[unplaced: {r['reason']}" + (f"; {r['proposed']}" if r.get("proposed") else "") + "]"}[row["state"]](row)
        out.append(_line(item, mark))
    if not placed:
        out.append("None in the record. [src: L0001]")
    out += ["", "## Who does each action", "",
            "Every action item and automation ask: work a ghost can do, a founder the call named, or unresolved, with one question "
            "for the founders to answer yes or no."]
    routed = routing(meeting, built)
    for item, row in zip([i for i in live if i["type"] in PLACED_TYPES], routed):
        # Its own marks: "[founder: <name>]" is the owner state above, which a
        # ticketed ask never shows (tests/test_wrapup_placement.py).
        mark = {"ghost": lambda r: f"[goes to a ghost: {r['why']}]", "founder": lambda r: f"[goes to founder {r['founder']}]",
                "unresolved": lambda r: f"[unresolved: {r['why']}; asks: {r['question']}]"}[row["route"]](row)
        out.append(_line(item, mark))
    if not routed:
        out.append("None in the record. [src: L0001]")
    if built.get("heard_unverified"):
        out += ["", "## Heard in the call, not in the record", "",
                "What VECTOR's desk heard while the call was on, whose words the record does not have: never filed."]
        for heard in built["heard_unverified"][:30]:
            handed = (f" It was handed over during the call ({heard['ref'] or 'written down'}): stop it from its card if it was misheard."
                      if heard["state"] in HANDED_OVER or heard["ticket"] else "")
            out.append(f"- Unverified: {heard['title']} (heard live as {heard['identity']}; no such words in the record).{handed}")
    if built["unverified"]:
        out += ["", "## Unverified", "", "What the reading found but could not show in the record: never filed."]
        out += [f"- Unverified: {i['title'] or i['text']} (no such words in the record)" for i in built["unverified"][:30]]
    return "\n".join(out).rstrip() + "\n"


# Where each ask went: every action item and automation ask still
# standing gets exactly one owner state. A founder the call names, alone and
# in the order it was routed: a ticket that exists carries it (one the tracker
# has, or one handed over in the call with its ref); else this run's proposal
# leaves it unplaced, with the proposal's key, until the tracker has it (a
# founder's included: the proposal says no ghost starts it); else the one
# founder the call named owns it (only a founder the record says it had,
# never a speaker taken for one); else it is unplaced, with why.
OWNER_STATES = ("ticket", "founder", "unplaced")
# The key `tracker_entries` set on the very ask it proposed (`placement`).
PROPOSED_AS = "proposed_as"
PLACED_TYPES = ("action", "automation")
_AGENTS = re.compile(r"(?:^|\b)(?:agents?|ghosts?|vector|the system|the assistant)$", re.I)


def _name(value) -> str:
    return " ".join(str(value or "").split())


def founders_of(meeting: dict) -> set:
    """The call's founders, as names, only from the record's own evidence:
    its `founders` list when it has one, else the broker's attendance
    (`present` and `absent`, each a founder's name: meetingread.attendance_of).
    Those proven to be in it (`called`) count too when the attendance is
    unsure. Without any of these, nobody: someone who spoke in the call, or was given an
    ask in it, may be a guest, so a speaker is never taken for a founder.
    Never the agents."""
    names = meeting.get("founders")
    if not isinstance(names, (list, tuple)):
        attendance = meeting.get("attendance")
        names = ([*attendance["present"], *attendance["absent"]]
                 if isinstance(attendance, dict) and isinstance(attendance.get("present"), list) and isinstance(attendance.get("absent"), list)
                 else [])
        names = [*names, *(meeting["called"] if isinstance(meeting.get("called"), dict) else ())]
    return {_name(n) for n in names if isinstance(n, str) and _name(n) and not _AGENTS.search(_name(n))}


def spoken_names(meeting: dict) -> dict:
    """What the call may call each founder, in lower case: {name: the
    founder}. Their own name, and what Meet shows for the account proven to
    be theirs (the broker's `called`: meetingread.called_of). A name two of
    them share is nobody's."""
    out: dict = {}
    called = meeting.get("called") if isinstance(meeting.get("called"), dict) else {}
    for founder in sorted(founders_of(meeting)):
        for name in {founder.lower(), *(_name(n).lower() for n in called.get(founder) or [])}:
            out[name] = None if name in out else founder
    return {name: founder for name, founder in out.items() if name and founder}


def called_as(meeting: dict, founder: str) -> str:
    """The founder's name as people read it: what Meet shows, else the record's own."""
    called = meeting.get("called") if isinstance(meeting.get("called"), dict) else {}
    return _name(next(iter(called.get(founder) or [founder]), founder)) or founder


def named_founder(owner: str | None, founders) -> str | None:
    """The one founder an item's owner names, exactly (case aside), or None:
    a team ("Marketing"), two people ("Founder A and Founder B"), the agents
    ("Founder B's agents") or nobody name no single founder. `founders`:
    their names, or `spoken_names`."""
    owner = _name(owner).lower()
    if isinstance(founders, dict):
        return founders.get(owner)
    found = [f for f in founders if f.lower() == owner]
    return found[0] if owner and len(found) == 1 else None


def founder_for(item: dict, founders) -> tuple:
    """(the one founder the call gave this item to or None, the founders who
    declined it): by the owner as said, or an assignment in the cited words
    ("Casey will take this"), never against a cited refusal."""
    owner = item["owner"]
    quote = _name(item["quote"]).replace("\u2019", "'")
    founder = named_founder(owner, founders)
    declined = _declining_founders(quote, founders)
    assignment = _ASSIGNMENT.fullmatch(quote)
    owner_statement = _name(owner).replace("\u2019", "'").rstrip(".!").casefold()
    if assignment and (not owner or owner_statement == quote.rstrip(".!").casefold()):
        founder = named_founder(assignment["name"], founders)
    return (None if founder in declined else founder), declined


_ASSIGNMENT = re.compile(r"(?P<name>.+?)(?: will|'ll) (?:take|handle|own) [^?!.]+[.!]?", re.I)
_REFUSAL = re.compile(r"(?P<name>.+?) (?:will not|won't|cannot|can't|declines to|refuses to) (?:take|handle|own)\b", re.I)


def _declining_founders(quote: str, founders) -> set:
    declined = set()
    # The cited excerpt can include context before the refusal.
    for start in re.finditer(r"^|(?<=[.!?]) ", quote):
        refusal = _REFUSAL.match(quote, start.end())
        if refusal and (founder := named_founder(refusal["name"], founders)):
            declined.add(founder)
    return declined


def placement(meeting: dict, built: dict, filed: list) -> list:
    """Every live action item and automation ask with its owner state, in
    the order said: {"line", "title", "type", "state", and "ticket" (a ref
    the tracker has, or one handed over in the call), "founder" (the name)
    or "reason" (why it is unplaced)}. `filed` is what `tracker_entries`
    proposed this run: such an ask is unplaced, its row naming the
    proposal's key under "proposed", until the tracker has it."""
    # Matched ask by ask, never by line: two asks said on one line share a
    # key, and only the one `tracker_entries` proposed carries it.
    filed_keys = {e["identity"] for e in filed}
    founders = spoken_names(meeting)
    out = []
    for item in built["items"]:
        if item["type"] not in PLACED_TYPES or item.get("superseded_by"):
            continue
        row = {"line": item["line"], "title": item["title"] or item["text"][:65], "type": item["type"]}
        owner = item["owner"]
        founder, declined = founder_for(item, founders)
        founder, declined = founder and called_as(meeting, founder), {called_as(meeting, name) for name in declined}
        live = item.get("live") or {}
        # As it was routed: a ticket that exists first, then what this run
        # proposed (unplaced until the tracker has it, even for a founder),
        # and only then the founder the call named.
        if item["ticket"]:
            row.update(state="ticket", ticket=item["ticket"])
        elif item.get("live_filed") and live.get("ref"):
            row.update(state="ticket", ticket=live["ref"])
        elif item.get("live_filed"):
            row.update(state="unplaced", reason=f"handed over in the call ({live.get('identity')}), with no ticket ref yet")
        elif item.get(PROPOSED_AS) in filed_keys:
            row.update(state="unplaced", reason="proposed in the tracker this run, not yet a ticket"
                       + (f"; for {founder} once it is" if founder else ""), proposed=item[PROPOSED_AS])
        elif founder:
            row.update(state="founder", founder=founder)
        elif declined:
            row.update(state="unplaced", reason=f"{', '.join(sorted(declined))} declined the assignment")
        elif item["outward"]:
            row.update(state="unplaced", reason="an outward action: the founders' own, and the call named none of them")
        elif identity(meeting, item["line"]) is None:
            row.update(state="unplaced", reason="past line 9999 of the record, it has no key to file under")
        else:
            row.update(state="unplaced", reason="not filed this run (over this job's limit, or no title that meets the ticket style)")
        if owner and not founder and not declined and row["state"] == "unplaced":
            row["reason"] += (f"; owner said as \"{_name(item['owner'])[:80]}\", which names no single founder" if founders else
                              f"; owner said as \"{_name(item['owner'])[:80]}\", but the record names no founders to check it against")
        out.append(row)
    return out


# Who does each action: every action item and automation ask
# still standing goes to exactly one of three groups, whatever became of its
# ticket. "ghost": work the agents can do (an automation ask or a fix to the
# agent system, whoever asked for it; an action nobody was named for; one
# given to the agents). "founder": an action the call gave one founder the
# record lists, by the owner as said or "<name> will take this", and not
# declined. "unresolved": anything else (an outward action nobody was named
# for, an owner that names no single founder, a declined assignment), with
# one yes-or-no question for the founders to settle it.
ROUTES = ("ghost", "founder", "unresolved")
QUESTION_TITLE = 120


def _quoted(title: str) -> str:
    return '"' + _name(title).replace('"', "'").rstrip(" .?!")[:QUESTION_TITLE] + '"'


def _mentioned(owner: str, founders: dict) -> list:
    """The founders an owner as said mentions by name, in the order said
    ("Founder A and Founder B" -> both): `founders` is `spoken_names`."""
    owner = _name(owner).lower()
    found = []
    for name, founder in founders.items():
        hit = re.search(r"(?<![\w'])" + re.escape(name) + r"(?![\w'])", owner)
        if hit:
            found.append((hit.start(), founder))
    out = []
    for _at, founder in sorted(found):
        if founder not in out:
            out.append(founder)
    return out


def question(meeting: dict, item: dict, founders: dict, declined: set, said: str = "") -> str:
    """One question the founders answer yes or no to settle an unresolved
    action: whether the founder most likely to have it takes it (one the
    owner as said mentions, else the founder who said it, else the call's
    only other founder); when the record names no founders, whether the
    person the call named (`said`) takes it; else whether a ghost may take it, and for an
    outward action nobody can be asked about, whether it goes ahead."""
    title = _quoted(item["title"] or item["text"][:65])
    candidates = [f for f in _mentioned(item["owner"] or "", founders) if f not in declined]
    speaker = named_founder(item.get("speaker"), founders)
    if not candidates and speaker and speaker not in declined:
        candidates = [speaker]
    if not candidates:
        others = sorted({f for f in founders.values() if f not in declined})
        candidates = others if len(others) == 1 else []
    if candidates:
        return f"Should {called_as(meeting, candidates[0])} take {title}?"
    if said and not founders:
        # The record names no founders to check the name against: ask about the person the call named.
        return f"Should {_name(said)[:80]} take {title}?"
    if not item["outward"]:
        return f"Should a ghost take {title}?"
    return f"Should {title} go ahead, with a founder named to send it?"


def routing(meeting: dict, built: dict) -> list:
    """Every live action item and automation ask, in the order said, in
    exactly one group of `ROUTES`: {"line", "title", "type", "route", "why",
    and "founder" (the name as people read it) for a founder's, "question"
    (yes or no) for an unresolved one}."""
    founders = spoken_names(meeting)
    out = []
    for item in built["items"]:
        if item["type"] not in PLACED_TYPES or item.get("superseded_by"):
            continue
        row = {"line": item["line"], "title": item["title"] or item["text"][:65], "type": item["type"]}
        founder, declined = founder_for(item, founders)
        owner = _name(item["owner"])
        if not owner:
            # A blank owner with "<name> will take this" in the cited words: the
            # call still named someone, even one the record cannot show is a founder.
            assignment = _ASSIGNMENT.fullmatch(_name(item["quote"]).replace("\u2019", "'"))
            owner = _name(assignment["name"]) if assignment else ""
        systems = item["type"] == "automation" or bool(item.get("system"))
        if founder and (item["outward"] or not systems):
            row.update(route="founder", founder=called_as(meeting, founder), why="the call gave it to this founder")
        elif item["outward"]:
            row.update(route="unresolved", why="an outward action: a founder's own, and the call named none of them")
        elif systems:
            row.update(route="ghost", why=("an automation ask" if item["type"] == "automation" else "about the agent system")
                       + ": the agents' work, whoever asked for it")
        elif declined:
            row.update(route="unresolved", why=f"{', '.join(sorted(called_as(meeting, d) for d in declined))} declined it")
        elif not owner:
            row.update(route="ghost", why="nobody was named for it")
        elif _AGENTS.search(owner):
            row.update(route="ghost", why=f'given to "{owner[:80]}"')
        else:
            how = "owner said as" if item["owner"] else "given in the cited words to"
            row.update(route="unresolved", why=(f'{how} "{owner[:80]}", which names no single founder' if founders else
                                                f'{how} "{owner[:80]}", but the record names no founders to check it against'))
        if row["route"] == "unresolved":
            row["question"] = question(meeting, item, founders, declined, owner)
        out.append(row)
    return out


def _title(item: dict) -> str | None:
    """A title that passes the ticket style (agentlib/ticketstyle.py): the
    model's, else the item's first words; None when neither does."""
    for candidate in (item["title"], " ".join(item["text"].split()[:12])):
        candidate = " ".join((candidate or "").split()).rstrip(" .")[:ticketstyle.MAX_TITLE]
        if candidate and not ticketstyle.title_problems(candidate):
            return candidate
    return None


# A founder's own item (docs/meetings.md, "The founders' own items"), set on it by
# `tracker_entries`: {"founder", "called", "day", "why"}.
OWN = "founders_own"
NO_DAY_DAYS = 7                 # no day said and no next call known: a week after the call


def due_day(said: str | None, called: str, next_date: str | None = None) -> tuple:
    """(the day a founder's item is due, why that day): the day as said, else
    the next call's, else a week after the call."""
    when = Date.fromisoformat(called)
    try:
        following = Date.fromisoformat(next_date) if next_date else None
    except ValueError:
        following = None
    following = following if following is not None and following > when else None
    day = saidday.day_of(said, when, following)
    if day is not None:
        return day.isoformat(), f'"{said}", as said in the call'
    unread = f'"{said}" is not a day the system could read' if said else "no day was said"
    if following is not None:
        return following.isoformat(), f"the day of the next call: {unread}"
    return (when + timedelta(days=NO_DAY_DAYS)).isoformat(), f"a week after the call: {unread}"


def theirs(meeting: dict, item: dict, founders: dict, person, next_date: str | None) -> dict | None:
    """An action item that is one founder's own: {"founder", "called",
    "day", "why"}, or None. Only a founder the tracker has a person for
    (`person(name)`): filed for nobody, it would be anyone's. An ask for an
    automation, or about the agent system, is the system's work whoever
    asked for it."""
    if person is None or item["type"] != "action" or item.get("system"):
        return None
    founder, _declined = founder_for(item, founders)
    if not founder or not person(founder):
        return None
    day, why = due_day(item["due"], meeting["date"], next_date)
    return {"founder": founder, "called": called_as(meeting, founder), "day": day, "why": why}


def _ticket(meeting: dict, item: dict, schedule_name: str, quote_chars: int, what_chars: int, company: str = "") -> dict:
    """The proposal's fields, person first (docs/ticket-style.md). Who said
    it and their exact words are in "Where this came from", which code
    writes (agentlib/thread.py `where_from`)."""
    date, own = meeting["date"], item.get(OWN)
    limits = f" It was said with these limits: {'; '.join(item['qualifiers'])}." if item["qualifiers"] else ""
    implied = (" Nobody asked for the mechanism in so many words, but the complaint only makes sense with a standing check."
               if item["certainty"] == "implied" else "")
    kind = ({"monitor": "monitor", None: "task"}.get(item["automation"], "automation") if item["type"] == "automation" else "task")
    record = meeting.get("url") or meeting.get("ref") or "the call's record"
    return {
        "title": None, "kind": kind,
        "what": item["text"][:what_chars],
        "why": f"It was asked for in the founders' call of {date}, and nothing in the tracker covers it yet.{limits}{implied}"
               + (f" It may repeat {item['may_repeat']}, which reads alike: check that item before accepting this one." if item.get("may_repeat") else ""),
        "if_accepted": (f"It is {own['called']}'s own, due {own['day']} ({own['why']}). No ghost starts it." if own else
                        f"It goes into the backlog for {item['owner']}. It is theirs: no ghost starts it." if item["owner"] else
                        "The lead starts a ghost on it once it is ready (which repository, and when it is done), and says so here. "
                        "You can stop it from its card."),
        "if_declined": "It stays a line in the call's wrap-up, and the next founders brief keeps listing it as said with no ticket.",
        "risk": "Not sized yet. Anything that reaches customers, partners or ad spend stays with the founders.",
        "evidence": [f"{record}, line" + ("s " if len(item["lines"]) > 1 else " ") + ", ".join(f"L{n:04d}" for n in item["lines"][:5])],
        "acceptance": item["done_when"] or "the founders confirm it in the next call",
        "who": f"The scheduled job \"{schedule_name}\", from line {item['line']} of the record of the founders' call of {date}.",
        "origin_text": thread.where_from(company, date, item["line"], item["speaker"], item["quote"], meeting.get("url"), quote_chars,
                                         notes=meeting.get("kind") == "desk"),
    }


def _document(ticket: dict, labels: list, due: str | None, identity: str, own: dict | None = None) -> dict:
    """The shared renderer's document (agentlib/ticketstyle.py `document`),
    its facts in words: a call's ask has no size in changed lines."""
    doc = ticketstyle.document(ticket, ticket["who"], identity)
    facts = "; ".join([ticket["kind"], "not sized yet", *([f"due {own['day']}, {own['why']}"] if own else [f"due {due} (as said)"] if due else []), "labels " + ", ".join(labels)])
    doc["details"] = [dict(d, text=facts) if d["label"] == "Kind" else d for d in doc["details"]]
    return doc


def tracker_entries(meeting: dict, built: dict, cap: int, schedule_name: str = "Call wrap-up", notes: list | None = None, company: str = "",
                    person=None, next_date: str | None = None) -> list:
    """The proposals for the tracker: each uncaptured action or automation
    ask (implied monitors included), in the order said, at most `cap`. An
    action the call gave one founder is that founder's own (`theirs`): it is
    assigned to them with a due day, and goes before the rest so the cap
    never leaves it out. Any other outward action never goes (it stays with
    the founders). `person`: a founder's name -> whether the tracker has
    them; without it nothing is anyone's own. Each is a ticket
    like every other (docs/ticket-style.md): person-facing fields, laid out
    by the shared renderer (agentlib/ticketstyle.py), checked by its
    deterministic checks before it is asked for; one that fails is not
    filed and `notes` says why (it stays in the wrap-up). Its key is the
    call and its line, and the whole rendered text, key line included, stays
    under TEXT_BUDGET so the tracker snapshot keeps it."""
    date = meeting["date"]
    notes = notes if notes is not None else []
    entries = []
    founders = spoken_names(meeting)
    for item in built["uncaptured"]:
        own = theirs(meeting, item, founders, person, next_date)
        if own is not None:
            item[OWN] = own
    for item in sorted(built["uncaptured"], key=lambda i: not i.get(OWN)):
        if len(entries) >= cap or (item["outward"] and not item.get(OWN)):
            item.pop(OWN, None)
            continue
        key = identity(meeting, item["line"])
        if key is None:
            notes.append(f"L{item['line']:04d}: not proposed: past line 9999 of the call's record, it has no key; it stays in the wrap-up")
            continue
        if item.get("system"):
            # About the agent system itself (agentlib/systemwork.py): in our
            # own words, for the builder lane.
            from . import systemwork
            made_system = systemwork.entry(meeting, item, company or "the company", built.get("names") or (), key)
            if made_system is None:
                notes.append(f"L{item['line']:04d}: not proposed: the system's item does not meet the ticket style; it stays in the wrap-up")
            else:
                item[PROPOSED_AS] = key
                entries.append(made_system)
            continue
        title = _title(item)
        if title is None:
            notes.append(f"L{item['line']:04d}: not proposed: no title that meets the ticket style; it stays in the wrap-up")
            continue
        labels = [LABEL.format(date=date)]
        made = None
        for quote_chars, what_chars in ((240, 400), (120, 240), (0, 160)):
            ticket = dict(_ticket(meeting, item, schedule_name, quote_chars, what_chars, company), title=title)
            doc = _document(ticket, labels, item["due"], key, item.get(OWN))
            if ticketstyle.check(ticket) or len(ticketstyle.plain(doc)) > TEXT_BUDGET:
                continue
            made = (ticket, doc)
            break
        if made is None:
            ticket = dict(_ticket(meeting, item, schedule_name, 0, 160, company), title=title)
            notes.append(f"L{item['line']:04d}: not proposed: " + ("; ".join(ticketstyle.check(ticket)) or "too long for the tracker snapshot")
                         + "; it stays in the wrap-up")
            continue
        ticket, doc = made
        # Plain text (the key line last) for any broker; the document, without
        # its footer (the broker writes the key), for one that renders it.
        text = ticketstyle.plain(doc)
        doc.pop("footer")
        own = item.get(OWN)
        entry = {"title": title, "text": text, "labels": labels, "assignee": own["founder"] if own else "", "identity": key, "line": item["line"],
                 **({"fields": {"due": own["day"]}} if own else {})}
        shaped = trackeritems.doc_of(doc)
        if shaped:
            entry["doc"] = shaped
        item[PROPOSED_AS] = key
        entries.append(entry)
    return entries


# ------------------------------------------------- already on the tracker

# People file items by hand from the same transcript (2026-12-07: large
# uploads, brand-bible onboarding and the agent pipeline were proposed again
# beside the items filed from that call). Matched by words, never by a model:
# a sure match is a comment on the item, an uncertain one a proposal that says
# so. Thresholds on the share of words two texts have in common: the titles'
# Dice coefficient, and how much of the ask's words (title, sentence, quote)
# the item's title and description have. The same call (its label, or its
# text naming the call) makes a lower bar sure; without it, only a near-same
# title with the words to match is.
SURE_SAME_CALL = (0.5, 0.6)    # (title, cover): either, from the same call
SURE_ANY = (0.8, 0.5)          # both, from anywhere
MAYBE_SAME_CALL = (0.3, 0.4)   # either
MAYBE_ANY = (0.4, 0.5)         # either
MAX_COMMENT = 600
_STOP = frozenset("""
a about above after again all also am an and any are as at be been before being below between both but by can could did do does doing
done down during each few for from further get gets got had has have having he her here hers him his how i if in into is it its itself just
let lets like make makes making me more most my need needs no nor not now of off on once only or other our ours out over own please same
she should so some such than that the their them then there these they this those through to too under until up us very via want wants was
we were what when where which while who whom why will with would you your yours yes okay ok yeah gonna wanna thing things something maybe
really actually think know going go see look one two way get set new use using used able sure call calls ticket tickets item items
""".split())
_STEMS = ("ings", "ing", "ies", "ied", "es", "ed", "s")
_KEY_IN_TEXT = re.compile(r"meeting(?:\\)?/(20[0-9]{2}(?:\\)?-[0-9]{2}(?:\\)?-[0-9]{2})/L[0-9]{4,6}")


def _stem(word: str) -> str:
    for ending in _STEMS:
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)] + ("y" if ending in ("ies", "ied") else "")
    return word


def _words(*texts) -> set:
    return {_stem(w) for w in re.findall(r"[a-z0-9]+", " ".join(t or "" for t in texts).lower()) if len(w) >= 3 and w not in _STOP}


def _dice(a: set, b: set) -> float:
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0.0


def _same_call(existing: dict, meeting: dict) -> bool:
    """Whether a tracker item came from this call: its `meeting:<date>`
    label, or its text naming the call's date or record."""
    date = meeting["date"]
    if LABEL.format(date=date).casefold() in {str(label).casefold() for label in existing.get("labels") or []}:
        return True
    text = (existing.get("text") or "").replace("\\", "")
    return date in text or bool(meeting.get("url") and meeting["url"] in text)


def repeat_score(item: dict, existing: dict, meeting: dict) -> tuple[str, float]:
    """How sure it is that the tracker item `existing` is the ask `item`:
    ('sure' | 'maybe' | '', the score). The titles' words, and the share of
    the ask's words (title, sentence, quote) the item's title and
    description have; the same call makes both count for more."""
    mine_title, theirs_title = _words(item.get("title")), _words(existing.get("title"))
    mine = _words(item.get("title"), item.get("text"), item.get("quote"))
    theirs = _words(existing.get("title"), existing.get("text"))
    title = _dice(mine_title, theirs_title)
    cover = len(mine & theirs) / len(mine) if len(mine) >= 4 else 0.0
    same = _same_call(existing, meeting)
    score = max(title, cover)
    if (same and (title >= SURE_SAME_CALL[0] or cover >= SURE_SAME_CALL[1])) or (title >= SURE_ANY[0] and cover >= SURE_ANY[1]):
        return "sure", score
    bar = MAYBE_SAME_CALL if same else MAYBE_ANY
    if title >= bar[0] or cover >= bar[1]:
        return "maybe", score
    return "", score


def _snapshot_items(snapshot: dict | None) -> list:
    return [i for tracker in (snapshot or {}).get("trackers") or [] for project in tracker.get("projects") or []
            for i in project.get("items") or [] if isinstance(i, dict) and _REF.fullmatch(str(i.get("ref") or ""))]


def repeats(meeting: dict, built: dict, snapshot: dict | None, notes: list | None = None, company: str = "") -> list:
    """Each uncaptured ask matched against the tracker snapshot's items
    (open and recently changed, as the observe job read them): a sure match
    is taken out of what is proposed (`repeats` set to the item's ref) and
    becomes a comment on that item; an uncertain one stays a proposal with
    `may_repeat` set. An item this call's own wrap-up filed (its key names
    this call's date) is the same ask already proposed: no comment, no
    proposal. Returns the comments: [{ref, text, identity, line}]."""
    notes = notes if notes is not None else []
    found = _snapshot_items(snapshot)
    comments, kept = [], []
    taken: set = set()
    for item in built["uncaptured"]:
        best = None
        for existing in found:
            kind, score = repeat_score(item, existing, meeting)
            if kind and (best is None or (kind == "sure", score) > (best[0] == "sure", best[1])):
                best = (kind, score, existing)
        if best is None:
            kept.append(item)
            continue
        kind, _score, existing = best
        ref = existing["ref"]
        if kind == "maybe":
            kept.append(item)
            item["may_repeat"] = ref
            continue
        item["repeats"] = item["ticket"] = ref
        own = [m.group(1).replace("\\", "") for m in _KEY_IN_TEXT.finditer(existing.get("text") or "")]
        if meeting["date"] in own:
            notes.append(f"L{item['line']:04d}: already proposed from this call as {ref}; not proposed again")
            continue
        if (ref, item["line"]) in taken:
            continue
        taken.add((ref, item["line"]))
        where = f" (line {item['line']} of its record" + (f", {meeting['url']}" if meeting.get("url") else "") + ")"
        said = f"{item['speaker']}: " if item.get("speaker") else ""
        text = f"Also raised in the {meeting['date']} call: {said}\"{item['quote'][:MAX_COMMENT]}\"{where}. Written by the call's wrap-up, not filed again."
        if item.get("system"):
            # The system's own work: our words, nobody by name (agentlib/systemwork.py).
            from . import systemwork
            text = systemwork.comment_text(meeting, item, company or "the company", built.get("names") or ())
        comments.append({"ref": ref, "text": text, "identity": f"meeting/{meeting['date']}/L{item['line']:04d}", "line": item["line"]})
    built["uncaptured"] = kept
    return comments
