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
  tracker has it; then the item is not filed again. Titles are never
  compared.
- **Asked for, not captured.** Every action, automation ask and implied
  monitor that is verified and not ticketed opens the digest, and becomes a
  proposal in the tracker (at most the job's `may_file`), labelled
  `meeting:<date>`, keyed by the call and the line it was said on
  (`meeting/<date>/L0123`), so a rerun never files it twice. The lead
  decides each like the rest of the backlog (agentlib/planner.py `groom`):
  one with nobody's name on it may start when it is ready under policy.yml;
  money, secrets, sign-ins, legal terms and anything sent in the company's
  name go to the owner; an outward action is never filed.

Standard library only.
"""

from __future__ import annotations

import json
import re

from . import thread, ticketstyle, trackeritems

__all__ = ["TYPES", "AUTOMATION", "part_note", "parse_answer", "verify", "merge", "corrections", "build", "reconcile", "render", "tracker_entries",
           "LABEL"]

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
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

ITEM_KEYS = ("type", "title", "text", "quote", "line", "speaker", "owner", "due", "qualifiers", "certainty", "automation", "ticket", "corrects",
             "outward", "done_when")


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

Your final answer for this run is not a digest: it is ONE fenced json block and nothing else, {{"items": [ ... ]}}, each item an object with exactly these keys:
"type", "title" (the outcome, at most 65 characters, starting with a verb for an action or automation, plain words, no code),
"text" (one plain sentence), "quote" (the exact words from the record that show it, copied character for character, at most 300 characters),
"line" (the number of the line the quote is on, as a whole number), "speaker" (as the record names them, or null), "owner", "due",
"qualifiers" (a list of exact phrases from the record, or []), "certainty" (explicit, implied or floated), "automation" (or null),
"ticket" (a tracker ref the record or `_tracker.json` shows already covers it, like ABC-12, or null), "corrects" (null, or
{{"line": <number>, "quote": "<the earlier words>"}}), "outward" (true or false), "done_when" (how anyone could tell it is done, or null).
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
        for key in ("owner", "due", "ticket", "automation", "done_when", "corrects"):
            twin[key] = twin[key] or item[key]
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
        if live["state"] in HANDED_OVER or live["ticket"]:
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


def carry(meeting: dict, built: dict, entries: list) -> list:
    """What the next brief carries forward from this call: every action,
    automation ask and open question still standing, with its identity
    (the call and line), owner, due date, the ticket the tracker already
    had, and whether this run proposed it or left it with the founders."""
    filed = {e["line"] for e in entries}
    out = []
    for item in built["items"]:
        if item["type"] not in CARRY_TYPES or item.get("superseded_by"):
            continue
        out.append({"identity": f"meeting/{meeting['date']}/L{item['line']:04d}", "type": item["type"], "automation": item["automation"],
                    "title": (item["title"] or item["text"])[:65], "owner": item["owner"], "due": item["due"], "ticket": item["ticket"],
                    "proposed": item["line"] in filed or bool(item.get("live_filed")), "outward": item["outward"], "lines": item["lines"][:3],
                    **({"live": item["live"]["ref"] or item["live"]["identity"]} if item.get("live_filed") else {})})
    return out[:MAX_CARRY]


def block(fp: str, date: str, next_date: str | None, carried: list) -> str:
    """The wrap-up's machine block, in the digest's footer (the file job
    writes it; the model's text never can, neutralise defuses comments)."""
    return f"<!-- agent-wrapup record={fp} date={date} next={next_date or 'none'}\n{json.dumps(carried, separators=(',', ':'))}\nagent-wrapup -->"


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
                          "lines": [n for n in entry.get("lines") or [] if isinstance(n, int) and not isinstance(n, bool) and n > 0][:3]})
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
    filed_lines = {e["line"] for e in filed}

    def of(kind):
        return [i for i in live if i["type"] == kind]

    out = [f"Wrap-up of the call of {meeting['date']} ({meeting.get('title') or 'call record'}"
           + (f", {meeting['ref']}" if meeting.get("ref") else "") + (f", {meeting['url']}" if meeting.get("url") else "") + ").", ""]
    out += ["## Asked for in the call, not captured anywhere", ""]
    if uncaptured:
        for item in uncaptured:
            note = "proposed in the tracker" if item["line"] in filed_lines else "not filed this run (over this job's limit or a founder's own action)"
            label = {"monitor": "monitor (implied)" if item["certainty"] == "implied" else "monitor"}.get(item["automation"] or "", item["automation"] or item["type"])
            out.append(_line(item, f"[{label}; {note}]"))
    else:
        out.append("Nothing: every action and automation ask said in the call has a ticket. [src: L0001]")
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
        out += [_line(i, "[proposed]" if i["line"] in filed_lines else "") for i in chosen]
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


def _title(item: dict) -> str | None:
    """A title that passes the ticket style (agentlib/ticketstyle.py): the
    model's, else the item's first words; None when neither does."""
    for candidate in (item["title"], " ".join(item["text"].split()[:12])):
        candidate = " ".join((candidate or "").split()).rstrip(" .")[:ticketstyle.MAX_TITLE]
        if candidate and not ticketstyle.title_problems(candidate):
            return candidate
    return None


def _ticket(meeting: dict, item: dict, schedule_name: str, quote_chars: int, what_chars: int, company: str = "") -> dict:
    """The proposal's fields, person first (docs/ticket-style.md). Who said
    it and their exact words are in "Where this came from", which code
    writes (agentlib/thread.py `where_from`)."""
    date = meeting["date"]
    limits = f" It was said with these limits: {'; '.join(item['qualifiers'])}." if item["qualifiers"] else ""
    implied = (" Nobody asked for the mechanism in so many words, but the complaint only makes sense with a standing check."
               if item["certainty"] == "implied" else "")
    kind = ({"monitor": "monitor", None: "task"}.get(item["automation"], "automation") if item["type"] == "automation" else "task")
    record = meeting.get("url") or meeting.get("ref") or "the call's record"
    return {
        "title": None, "kind": kind,
        "what": item["text"][:what_chars],
        "why": f"It was asked for in the founders' call of {date}, and nothing in the tracker covers it yet.{limits}{implied}",
        "if_accepted": (f"It goes into the backlog for {item['owner']}. It is theirs: no ghost starts it." if item["owner"] else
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


def _document(ticket: dict, labels: list, due: str | None, identity: str) -> dict:
    """The shared renderer's document (agentlib/ticketstyle.py `document`),
    its facts in words: a call's ask has no size in changed lines."""
    doc = ticketstyle.document(ticket, ticket["who"], identity)
    facts = "; ".join([ticket["kind"], "not sized yet", *([f"due {due} (as said)"] if due else []), "labels " + ", ".join(labels)])
    doc["details"] = [dict(d, text=facts) if d["label"] == "Kind" else d for d in doc["details"]]
    return doc


def tracker_entries(meeting: dict, built: dict, cap: int, schedule_name: str = "Call wrap-up", notes: list | None = None, company: str = "") -> list:
    """The proposals for the tracker: each uncaptured action or automation
    ask (implied monitors included), in the order said, at most `cap`;
    outward actions never (they stay with the founders). Each is a ticket
    like every other (docs/ticket-style.md): person-facing fields, laid out
    by the shared renderer (agentlib/ticketstyle.py), checked by its
    deterministic checks before it is asked for; one that fails is not
    filed and `notes` says why (it stays in the wrap-up). Its key is the
    call and its line, and the whole rendered text, key line included, stays
    under TEXT_BUDGET so the tracker snapshot keeps it."""
    date = meeting["date"]
    notes = notes if notes is not None else []
    entries = []
    for item in built["uncaptured"]:
        if len(entries) >= cap or item["outward"]:
            continue
        title = _title(item)
        if title is None:
            notes.append(f"L{item['line']:04d}: not proposed: no title that meets the ticket style; it stays in the wrap-up")
            continue
        identity = f"meeting/{date}/L{item['line']:04d}"
        labels = [LABEL.format(date=date)]
        made = None
        for quote_chars, what_chars in ((240, 400), (120, 240), (0, 160)):
            ticket = dict(_ticket(meeting, item, schedule_name, quote_chars, what_chars, company), title=title)
            doc = _document(ticket, labels, item["due"], identity)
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
        entry = {"title": title, "text": text, "labels": labels, "assignee": "", "identity": identity, "line": item["line"]}
        shaped = trackeritems.doc_of(doc)
        if shaped:
            entry["doc"] = shaped
        entries.append(entry)
    return entries
