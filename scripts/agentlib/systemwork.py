"""What a call says about the agent system itself (docs/meetings.md,
"Complaints about the system").

A company's call is about its own product, and now and then about the agent
system that serves it: "the brief missed our numbers again", "VECTOR filed
that twice". The first is the company's work, for its own tracker. The
second is ours: the system's own work, which only someone reading the notes
by hand picked up until now.

- **Sorted.** The wrap-up's model says what each item is about (`about`:
  "system" or "product", wrapup.part_note). An item it says nothing about is
  the system's when its words name the system (`WORDS`, plus business.yml
  `system_work.words`). A product item never leaves the company's tracker.
- **In our own words.** A system item is written from the model's plain
  sentence, never the quote and never who said it. Addresses, phone numbers,
  links, handles and the names of the people in the call are taken out;
  anyone is "someone at <company>". The one link kept is the call record's
  own (the source link), so whoever fixes it can read the call where they
  may.
- **Home.** The business whose tracker holds the system's work
  (`system_work.home`, its Plane project) files a system item of its own
  calls there like any wrap-up proposal, labelled `for:lead` (the lead
  reads it and says whether a ghost fixes it) and `from:<company>`, after the same match against the
  tracker's items (a sure match is a comment, wrapup.repeats).
- **Elsewhere.** Any other business's wrap-up puts its system items in its
  digest as a report block; its tick sends the whole list of the last
  REPORT_DAYS to its broker (`POST /v1/system/reports`), which serves it to
  the peer brokers (the holds port, read only), and the home's broker hands
  its peers' reports to the home's tick (`GET /v1/system/pending`). The
  home's tick matches each against the project's open items: a sure match is
  a comment on that item, anything else a new item keyed by the company,
  the call and the line (`system/<company>/<date>/L0123`), so it is filed
  once whatever tick sees it.

Standard library only.
"""

from __future__ import annotations

import json
import re

from . import nottickets, whole, wrapup

__all__ = ["WORDS", "LANE", "is_system", "sort", "names_in", "scrub", "slug", "report_block", "reports", "checked_report", "home_key",
           "comment_key", "match", "home_text"]

LANE = "for:lead"
REPORT_DAYS = 7
MAX_REPORTS = 40                 # reports of a block, and of a call to the broker: as many of each as they need
MAX_BLOCK_CHARS = 50_000         # of a block's list, which _BLOCK reads up to 60,000
MAX_CALL_BYTES = 120 * 1024      # of a call; the broker takes 128 KiB
MAX_REPORT_TITLE = 200
MAX_REPORT_TEXT = 1250           # wrapup.TEXT_BUDGET: what the snapshot keeps of an item
# Items of these kinds can be a complaint about the system. A decision or a
# suggestion is not one; an outward action is the founders'.
TYPES = ("action", "automation", "open_question", "highlight", "manual")
# Words that name the system itself, when the model said nothing.
WORDS = re.compile(r"\b(?:ghosts?|vector|wrap-?ups?|founders'? brief|call (?:prep|agenda)|ghost shift|brodec|the tick|digests?|"
                   r"the (?:agent|ghost) system|(?:our|the) agents?|the desk)\b", re.I)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\w])\+?[0-9][0-9 ().-]{7,}[0-9](?![\w])")
_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.I)
_HANDLE = re.compile(r"(?<![\w])@[A-Za-z0-9_.-]{2,}")
_SPEAKER = re.compile(r"^\s*(?:L[0-9]{4,6}\s*\|\s*)?(?:\*\*)?([A-Z][\w'.-]{1,30}(?: [A-Z][\w'.-]{1,30}){0,3})(?:\*\*)?\s*(?:\([^)]{0,40}\))?\s*:\s", re.M)
_LINK = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[A-Za-z0-9._~/%#?=&+-]{0,400}")
_IDENTITY = re.compile(r"meeting/(20[0-9]{2}-[0-9]{2}-[0-9]{2})/(L[0-9]{4,6})")
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_BLOCK = re.compile(r"<!-- agent-system-report schedule=([a-z0-9][a-z0-9-]{0,48}) run=([0-9]{1,15})\n(\[[^\n]{0,60000}\])\nagent-system-report -->")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Not names: the words a record's line may start with before a colon.
_NOT_NAMES = frozenset({"Note", "Notes", "Next call", "Action", "Actions", "Decision", "Decisions", "Summary", "Transcript", "Agenda", "Attendees",
                        "Topic", "Topics", "Details", "Owner", "Due", "Status", "Question", "Answer", "Q", "A", "Vector", "VECTOR"})


def slug(business: str) -> str:
    """A business's name as a label and key part (`from:acme`)."""
    made = re.sub(r"[^a-z0-9]+", "-", (business or "").lower()).strip("-")[:40]
    return made if _SLUG.fullmatch(made or "") else "company"


def is_system(item: dict, words=()) -> bool:
    """Whether a call's item is about the agent system: the model's word
    when it gave one, else whether its words name the system."""
    if item.get("about") in wrapup.ABOUT:
        return item["about"] == "system"
    text = " ".join(str(item.get(k) or "") for k in ("title", "text", "quote"))
    if WORDS.search(text):
        return True
    lowered = text.casefold()
    return any(re.search(r"\b" + re.escape(w.casefold()) + r"\b", lowered) for w in words)


def sort(built: dict, home: bool, words=(), record_text: str = "", keep_notes: bool = False) -> list:
    """Mark the system's items of a built wrap-up (`system` true) and route
    them. Home: each one not yet ticketed is a proposal like any ask (in
    `uncaptured`, added there when it is a complaint and not an ask).
    Elsewhere: none stays in `uncaptured`; they are `built["system"]`, for the
    report. `keep_notes` (business.yml `filing.notes: keep`): a line of the
    notes that asks for nothing and that nobody said is no item of the
    system's; it stays in the wrap-up, under its own heading
    (agentlib/nottickets.py). Returns the system's items, in the order said."""
    chosen = []
    for item in built["items"]:
        if (item["type"] in TYPES and not item.get("superseded_by") and not item["outward"] and not item["ticket"]
                and is_system(item, words) and not (keep_notes and nottickets.call_line(item))):
            item["system"] = True
            chosen.append(item)
    ids = {id(i) for i in chosen}
    # Who was in the call, so that no system item names them (`scrub`).
    built["names"] = sorted(names_in(record_text, built["items"]))
    if home:
        built["uncaptured"] = built["uncaptured"] + [i for i in chosen if all(i is not u for u in built["uncaptured"])]
        built["uncaptured"].sort(key=lambda i: i["line"])
        built["system"] = []
    else:
        built["uncaptured"] = [i for i in built["uncaptured"] if id(i) not in ids]
        built["system"] = chosen
    return chosen


def names_in(record_text: str, items=()) -> set:
    """The names of the people in the call: who the record says is speaking
    at the start of a line, and the speakers and owners the items name."""
    found = {m.group(1) for m in _SPEAKER.finditer(record_text or "") if m.group(1) not in _NOT_NAMES}
    for item in items:
        for key in ("speaker", "owner"):
            value = item.get(key)
            if isinstance(value, str) and value.strip() and value.strip() not in _NOT_NAMES:
                found.add(value.strip())
    out = set()
    for name in found:
        out.add(name)
        # A first name alone names the same person.
        first = name.split()[0]
        if len(first) >= 3 and first not in _NOT_NAMES:
            out.add(first)
    return out


def scrub(text: str, names, company: str) -> str:
    """The text without anything that says who: addresses, phone numbers,
    links, handles and the names of the people in the call (each becomes
    "someone at <company>")."""
    out = _CONTROL.sub("", text or "")
    out = _EMAIL.sub("[address]", out)
    out = _URL.sub("[link]", out)
    out = _HANDLE.sub("someone", out)
    out = _PHONE.sub("[number]", out)
    for name in sorted(names, key=len, reverse=True):
        out = re.sub(r"(?<![\w])" + re.escape(name) + r"(?:'s)?(?![\w])", f"someone at {company}", out)
    return " ".join(out.split())


def link_of(meeting: dict) -> str | None:
    url = meeting.get("url")
    return url if isinstance(url, str) and _LINK.fullmatch(url) else None


def ticket(meeting: dict, item: dict, company: str, names) -> dict:
    """The fields of a system item's ticket (wrapup._ticket's shape), in our
    own words: no quote, no speaker, nobody by name."""
    date, line = meeting["date"], item["line"]
    what = scrub(item["text"], names, company)[:400] or "A complaint about how the agent system behaved."
    done = scrub(item["done_when"], names, company) if item.get("done_when") else ""
    link = link_of(meeting)
    where = f"{company}'s call of {date}, line L{line:04d}" + (f": {link}" if link else " (its record is the company's own)")
    return {
        "title": None, "kind": "task",
        "what": what,
        "why": (f"It was said in {company}'s call of {date} about how our agent system behaved: it is the system's work, not {company}'s product."
                + (f" It may repeat {item['may_repeat']}, which reads alike: check that item first." if item.get("may_repeat") else "")),
        "if_accepted": "A ghost fixes it in the system, under the same checks as any ticket.",
        "if_declined": f"It stays a line in {company}'s call wrap-up, and the next call may raise it again.",
        "risk": "Not sized yet. Nothing about a customer is in it.",
        "evidence": [where],
        "acceptance": done or f"{company}'s next call does not raise it again",
        "who": f"The call wrap-up of {company}, from line {line} of the call of {date}.",
        "origin_text": f"Said in {company}'s call of {date}, line L{line:04d}." + (f" The record: {link}" if link else ""),
    }


def title_of(item: dict, names, company: str) -> str | None:
    return wrapup._title(dict(item, title=scrub(item["title"], names, company), text=scrub(item["text"], names, company)))


def entry(meeting: dict, item: dict, company: str, names, key: str) -> dict | None:
    """The proposal for the tracker ({title, text, labels, assignee,
    identity, line, doc}) or None when it cannot meet the ticket style."""
    from . import ticketstyle, trackeritems
    title = title_of(item, names, company)
    if title is None:
        return None
    labels = [wrapup.LABEL.format(date=meeting["date"]), LANE, f"from:{slug(company)}"]
    for what_chars in (400, 240, 160):
        made = dict(ticket(meeting, item, company, names), title=title)
        made["what"] = made["what"][:what_chars]
        doc = wrapup._document(made, labels, None, key)
        if ticketstyle.check(made) or len(ticketstyle.plain(doc)) > wrapup.TEXT_BUDGET:
            continue
        text = ticketstyle.plain(doc)
        doc.pop("footer")
        out = {"title": title, "text": text, "labels": labels, "assignee": "", "identity": key, "line": item["line"]}
        shaped = trackeritems.doc_of(doc)
        if shaped:
            out["doc"] = shaped
        return out
    return None


def comment_text(meeting: dict, item: dict, company: str, names) -> str:
    """A system item's comment on the open item it repeats: our words, the
    call and its line, the source link."""
    link = link_of(meeting)
    said = scrub(item["text"], names, company)[:500]
    return (f"Also raised in {company}'s call of {meeting['date']} (line {item['line']}" + (f", {link}" if link else "") + f"): {said} "
            "Written by the call's wrap-up, not filed again.")


# ---------------------------------------------------- the report, elsewhere

def report_of(meeting: dict, item: dict, company: str, names) -> dict | None:
    """A system item as the report the home files ({identity, title, text,
    link}), or None."""
    key = wrapup.identity(meeting, item["line"])
    if key is None:
        return None
    made = entry(meeting, item, company, names, key)
    if made is None:
        return None
    return {"identity": key, "title": made["title"], "text": made["text"], "link": link_of(meeting)}


def checked_report(entry_) -> dict | None:
    """A report of the shape the tick and the broker take, or None."""
    if not (isinstance(entry_, dict) and set(entry_) == {"identity", "title", "text", "link"}):
        return None
    identity, title, text, link = entry_["identity"], entry_["title"], entry_["text"], entry_["link"]
    if not (isinstance(identity, str) and _IDENTITY.fullmatch(identity)):
        return None
    if not (isinstance(title, str) and 1 <= len(title) <= MAX_REPORT_TITLE and "\n" not in title and not _CONTROL.search(title)):
        return None
    if not (isinstance(text, str) and 1 <= len(text) <= MAX_REPORT_TEXT * 2 and not _CONTROL.search(text)):
        return None
    if link is not None and not (isinstance(link, str) and _LINK.fullmatch(link)):
        return None
    return {"identity": identity, "title": title, "text": text, "link": link}


def report_block(schedule_id: str, run: int, items: list) -> str:
    """The digest's reports, in as many blocks as they need (one block of the first 40 until 2026-12-24)."""
    out = []
    for part in whole.batches([r for r in (checked_report(i) for i in items) if r], MAX_REPORTS, MAX_BLOCK_CHARS) or [[]]:
        payload = json.dumps(part, separators=(",", ":"), ensure_ascii=True).replace("--", "-\\u002d")
        out.append(f"<!-- agent-system-report schedule={schedule_id} run={int(run)}\n{payload}\nagent-system-report -->")
    return "\n".join(out)


def reports(body: str) -> list:
    """Every report block in a digest's body: [(schedule id, run, reports)]."""
    out = []
    for found in _BLOCK.finditer((body or "").replace("\r\n", "\n")):
        try:
            data = json.loads(found.group(3))
        except ValueError:
            continue
        if isinstance(data, list):
            out.append((found.group(1), int(found.group(2)), [r for r in (checked_report(e) for e in data[:MAX_REPORTS]) if r]))
    return out


# ------------------------------------------------------------- at the home

def home_key(business: str, identity: str) -> str | None:
    """The home's key for a report: the company, the call and the line."""
    found = _IDENTITY.fullmatch(identity or "")
    company = slug(business)
    return f"system/{company}/{found.group(1)}/{found.group(2)}" if found else None


def comment_key(business: str, identity: str, ref: str) -> str | None:
    found = _IDENTITY.fullmatch(identity or "")
    return f"sysrepeat/{slug(business)}.{found.group(1)}/{found.group(2)}/{ref}" if found else None


def match(report: dict, rows: list) -> tuple:
    """The open item a report repeats: ('sure' | 'maybe' | '', its ref),
    by the wrap-up's own word match (wrapup.repeat_score)."""
    date = _IDENTITY.fullmatch(report["identity"]).group(1)
    item = {"title": report["title"], "text": report["text"][:600], "quote": ""}
    best = ("", "", -1.0)
    for row in rows:
        kind, score = wrapup.repeat_score(item, {"title": row.get("title"), "text": row.get("text"), "labels": row.get("labels") or []}, {"date": date})
        if kind and ((kind == "sure"), score) > ((best[0] == "sure"), best[2]):
            best = (kind, row["ref"], score)
    return best[0], best[1]


def home_text(business: str, report: dict, may_repeat: str = "") -> str:
    """The text the home files for a report: the report's own, which the
    company's wrap-up wrote in our words, and what it may repeat."""
    note = f"It may repeat {may_repeat}, which reads alike: check that item first.\n\n" if may_repeat else ""
    return (note + report["text"])[: wrapup.TEXT_BUDGET * 2]
