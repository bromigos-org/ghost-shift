"""A scheduled job's own page (docs/pages.md, "A job's own page").

A schedule with `page: true` keeps one page of the company's: its file
`pages/<schedule id>.json` in the control repository says the page's title,
about line and widgets, and the job's run writes the next version of it
after its model has answered (scripts/schedule.py). The widgets come from
that file and nothing else: the model writes only the text of the one note
widget whose id is `note`, from the section of its answer headed
"For the page".

    {"schema": 1, "title": "Overnight", "about": "...", "topics": ["overnight"],
     "pinned": true, "time_zone": "America/Los_Angeles",
     "widgets": [{"id": "needs-you", "kind": "list", "title": "Needs you", "hint": "...",
                  "source": {"name": "store.work", "params": {"days": 1}},
                  "map": {"select": "needs_you", "title": "title", "detail": "plain", "link": "open"}},
                 {"id": "note", "kind": "note", "title": "The night", "hint": "..."}]}

Beside the parts that read the store, a file may hold fixed parts written
in it: a note with its own text (any id but `note`), and a checklist with
its items and no source. They are sent as the file says them, every run, so
a written plan or report is a page of the company's from one file
(docs/pages.md, "Fixed parts"):

    {"id": "how-it-works", "kind": "note", "title": "How it works", "options": {"text": "..."}},
    {"id": "steps", "kind": "checklist", "title": "The steps",
     "options": {"items": [{"text": "Replay suite (the related change)", "done": false, "who": "Todo"}]}}

and a diagram, its source in D2 or Mermaid, which the store draws (docs/pages.md, "Diagrams"):

    {"id": "how-it-works", "kind": "diagram", "title": "How it works",
     "options": {"lang": "d2", "source": "in -> planner -> vector", "caption": "...", "links": {...}, "hints": {...}}}

Closed by design, so nothing can run away: the page's name is the
schedule's id (one job, one page, a new version a run); it is a page for
the company's members (an owners-only job's may be the owners', with the
job's `page_audience: owners`, which the store checks too); its sources are the store's own; and no title, hint
or note carries an id: a widget's title and hint, and a fixed part's words,
that look like one refuse the file, and the model's note has them taken out
before it is sent (`scrub`). The store checks the rest of the declaration
as for any save. Standard library only.
"""
from __future__ import annotations

import json
import os
import re

PAGES_DIR = "pages"
NOTE_ID = "note"
NOTE_HEADING = "For the page"
MAX_WIDGETS = 12
MAX_NOTE = 4000
# A fixed checklist's items, as the store keeps them (sessions/pages.py check_options).
MAX_ITEMS = 30
MAX_ITEM = 200
MAX_WHO = 60
KINDS = ("number", "series", "bars", "table", "list", "checklist", "note", "flow", "heatmap", "timeline", "board", "email", "progress", "diagram")
# What an email card's and a goal's map may name, and which they need, as the store's (sessions/pages.py MAP_FIELDS;
# tests/test_pagefile.py holds them equal).
MAP_FIELDS = {
    "email": ({"select", "id", "name", "status", "subject", "preheader", "body", "sent", "delivered", "converted", "held_out", "lift", "verdict", "clicks",
               "link", "updated"}, {"select"}),
    "progress": ({"select", "value", "previous", "target"}, {"value"}),
}
_PATH = re.compile(r"[A-Za-z0-9_]{1,60}(?:\.[A-Za-z0-9_]{1,60}){0,5}")
# Their options, as the store takes them (sessions/pages.py check_options): an email card's one message, or per message
# its stored picture and a "what we'd change" line; a goal's target, its milestones and its look.
OPTIONS = {
    "email": {"message", "pictures", "changes"},
    "progress": {"target", "target_scale", "target_hint", "agreed", "milestones", "look", "goal", "unit", "format", "currency", "cents", "decimals",
                 "lower_is_better"},
}
FORMATS = ("count", "percent", "money", "duration", "number")
_MESSAGE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
PICTURE_KEY_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}/[0-9]{1,15}-[0-9]{1,3}/[a-z0-9][a-z0-9_-]{0,63}\.(?:png|jpg|webp)")
MAX_EMAIL_CARDS = 30
# Fixed notes whose text code writes on every run, by name (`options.fill`):
# what GitHub cost us, as the shift doctor last counted it (agentlib/ghcost.py).
FILLS = ("github_cost",)
# A fixed diagram's options, as the store takes them (sessions/diagram.py check).
DIAGRAM_KEYS = {"lang", "source", "caption", "links", "hints", "icons", "tones", "numbered"}
MAX_DIAGRAM = 12000
_WIDGET_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_TOPIC = re.compile(r"[a-z0-9][a-z0-9-]{0,29}")
# A widget's source: the store's own (`store.`, `page.`), or one of the business's connections its broker reads for
# pages (`admin.sales_counts`), as sessions/pages.py SOURCE_RE; the store says, when the page is read, whether the
# business's broker lists it for pages (else the widget reads `not_listed` or `not_allowed`).
_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,19}\.[a-z][a-z0-9_]{0,39}")
_TIME_ZONE = re.compile(r"[A-Za-z_]{1,30}(?:/[A-Za-z0-9_+-]{1,30}){0,2}")

# What reads as an id rather than a name: the store's own ids (a session, a
# page, a question, an event), a session's short id, a UUID, a commit or
# other long hexadecimal, and a long run of digits (a run, a comment). A
# ticket's own key (ABC-12, repo#300) is how people name a ticket
# beside its title, and stays.
ID_SHAPED = re.compile(
    r"\b(?:ses|pg|pgg|req|evt|shr|att|run)_[0-9a-z]{8,}\b"
    r"|\bGS-[0-9]{1,6}\b"
    r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
    r"|\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,64}\b"
    r"|\b[0-9]{7,}\b",
    re.IGNORECASE)


class PageFileError(ValueError):
    pass


def id_shaped(text: str) -> list[str]:
    """The id-shaped words in a text, in order."""
    return [m.group(0) for m in ID_SHAPED.finditer(text or "")]


def scrub(text: str) -> str:
    """A text with every id-shaped word taken out, and the brackets and
    spaces it leaves tidied."""
    out = ID_SHAPED.sub("", text or "")
    out = re.sub(r"\(\s*[,;:]?\s*\)|\[\s*[,;:]?\s*\]", "", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" +([,.;:)])", r"\1", out)
    return "\n".join(line.rstrip() for line in out.splitlines()).strip()


def _line(raw, most: int, where: str, needed: bool = True) -> str:
    if raw is None and not needed:
        return ""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > most or "\n" in raw:
        raise PageFileError(f"{where}: one line of 1 to {most} characters")
    found = id_shaped(raw)
    if found:
        raise PageFileError(f"{where}: {found[0]!r} reads as an id; name it instead")
    return raw.strip()


def _words(raw, most: int, where: str) -> str:
    """A fixed note's text: Markdown of 1 to `most` characters, no id in it."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > most:
        raise PageFileError(f"{where}: text of 1 to {most} characters")
    found = id_shaped(raw)
    if found:
        raise PageFileError(f"{where}: {found[0]!r} reads as an id; name it instead")
    return raw.strip()


def _item(raw, where: str) -> dict:
    """A fixed checklist's item: its line, whether it is done, and optionally who has it."""
    if not isinstance(raw, dict) or set(raw) - {"text", "done", "who"} or not isinstance(raw.get("done", False), bool):
        raise PageFileError(f"{where}: text, done (true or false) and who")
    item = {"text": _line(raw.get("text"), MAX_ITEM, f"{where}.text"), "done": raw.get("done", False)}
    if raw.get("who") is not None:
        item["who"] = _line(raw["who"], MAX_WHO, f"{where}.who")
    return item


def _map(widget: dict, where: str) -> dict:
    """An email card's or a goal's map, as the store checks it: the fields it may name, those it needs, each a path."""
    allowed, needed = MAP_FIELDS[widget["kind"]]
    mapping = widget.get("map")
    if not isinstance(mapping, dict) or set(mapping) - allowed or needed - set(mapping):
        raise PageFileError(f"{where}: map names {', '.join(sorted(needed))} and may name {', '.join(sorted(allowed - needed))}")
    for name, path in mapping.items():
        if not isinstance(path, str) or not _PATH.fullmatch(path):
            raise PageFileError(f"{where}.map.{name}: a dotted path of the source's answer (rows.value)")
    return dict(mapping)


def _number(raw, where: str, low: float = 0, high: float = 1e15) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not low < raw < high:
        raise PageFileError(f"{where}: a number above {low:g}")
    return raw


def _options(kind: str, options: dict, where: str) -> dict:
    """An email card's or a goal's options, as the store checks them."""
    extra = set(options) - OPTIONS[kind]
    if extra:
        raise PageFileError(f"{where}.options: {', '.join(sorted(extra))} not taken here" + (
            "; a run that draws its emails writes their pictures and changes, never a page file" if kind == "email" else ""))
    out = {}
    if kind == "email" and options.get("message") is not None:
        if not isinstance(options["message"], str) or not _MESSAGE_ID.fullmatch(options["message"]):
            raise PageFileError(f"{where}.options.message: one message's id in the business's admin system")
        out["message"] = options["message"]
    for name in ("pictures", "changes") if kind == "email" else ():
        given = options.get(name)
        if given is None:
            continue
        if not isinstance(given, dict) or len(given) > MAX_EMAIL_CARDS or not all(isinstance(k, str) and _MESSAGE_ID.fullmatch(k) for k in given):
            raise PageFileError(f"{where}.options.{name}: message id to " + ("its stored picture" if name == "pictures" else "one line"))
        if name == "pictures":
            if not all(isinstance(v, str) and PICTURE_KEY_RE.fullmatch(v) for v in given.values()):
                raise PageFileError(f"{where}.options.pictures: each a stored file's key (<company>/<run>-<attempt>/<name>.png)")
            out[name] = dict(given)
        else:
            out[name] = {k: _line(v, 240, f"{where}.options.changes.{k}") for k, v in given.items()}
    if kind != "progress":
        return out
    for name in ("target", "target_scale"):
        if options.get(name) is not None:
            out[name] = _number(options[name], f"{where}.options.{name}")
    for name in ("agreed", "cents", "lower_is_better"):
        if options.get(name) is not None:
            if not isinstance(options[name], bool):
                raise PageFileError(f"{where}.options.{name}: true or false")
            out[name] = options[name]
    for name, most in (("target_hint", 200), ("goal", 80), ("unit", 12)):
        if options.get(name) is not None:
            out[name] = _line(options[name], most, f"{where}.options.{name}")
    if options.get("format") is not None:
        if options["format"] not in FORMATS:
            raise PageFileError(f"{where}.options.format: one of {', '.join(FORMATS)}")
        out["format"] = options["format"]
    if options.get("currency") is not None:
        if not isinstance(options["currency"], str) or not re.fullmatch(r"[A-Z]{3}", options["currency"]):
            raise PageFileError(f"{where}.options.currency: three capitals (USD)")
        out["currency"] = options["currency"]
    if options.get("decimals") is not None:
        if isinstance(options["decimals"], bool) or not isinstance(options["decimals"], int) or not 0 <= options["decimals"] <= 4:
            raise PageFileError(f"{where}.options.decimals: 0 to 4")
        out["decimals"] = options["decimals"]
    if options.get("look") is not None:
        if options["look"] not in ("meter", "coins"):
            raise PageFileError(f"{where}.options.look: meter or coins")
        out["look"] = options["look"]
    if options.get("milestones") is not None:
        ms = options["milestones"]
        if not isinstance(ms, list) or not 1 <= len(ms) <= 8:
            raise PageFileError(f"{where}.options.milestones: 1 to 8 numbers, rising")
        values = [_number(m, f"{where}.options.milestones") for m in ms]
        if values != sorted(set(values)):
            raise PageFileError(f"{where}.options.milestones: 1 to 8 numbers, rising")
        out["milestones"] = values
    return out


def check(data, schedule_id: str) -> dict:
    """A page file's content, checked: raises PageFileError naming what is
    wrong. Returns the page's fields and widgets as the file says them."""
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise PageFileError("a page file is a JSON object with \"schema\": 1")
    extra = set(data) - {"schema", "title", "about", "topics", "pinned", "time_zone", "layout", "widgets"}
    if extra:
        raise PageFileError(f"unknown key(s): {', '.join(sorted(extra))}")
    out = {"title": _line(data.get("title"), 120, "title"), "about": _line(data.get("about"), 200, "about", needed=False)}
    topics = data.get("topics", [])
    if not isinstance(topics, list) or len(topics) > 8 or not all(isinstance(t, str) and _TOPIC.fullmatch(t) for t in topics):
        raise PageFileError("topics: at most 8 words of a-z, 0-9 and -")
    out["topics"] = list(topics)
    if not isinstance(data.get("pinned", False), bool):
        raise PageFileError("pinned: true or false")
    out["pinned"] = data.get("pinned", False)
    if data.get("time_zone") is not None and not (isinstance(data["time_zone"], str) and _TIME_ZONE.fullmatch(data["time_zone"])):
        raise PageFileError("time_zone: an IANA name (America/Los_Angeles)")
    if data.get("time_zone"):
        out["time_zone"] = data["time_zone"]
    if data.get("layout") is not None:
        if data["layout"] not in ("grid", "column", "document", "deck"):
            raise PageFileError("layout: grid, column, document or deck")
        out["layout"] = data["layout"]
    widgets = data.get("widgets")
    if not isinstance(widgets, list) or not 1 <= len(widgets) <= MAX_WIDGETS:
        raise PageFileError(f"widgets: a list of 1 to {MAX_WIDGETS}")
    seen, notes, checked = set(), 0, []
    for index, widget in enumerate(widgets):
        where = f"widgets[{index}]"
        if not isinstance(widget, dict) or set(widget) - {"id", "kind", "title", "hint", "size", "source", "map", "options", "every"}:
            raise PageFileError(f"{where}: id, kind, title, hint, size, source, map, options, every")
        wid = widget.get("id")
        if not isinstance(wid, str) or not _WIDGET_ID.fullmatch(wid) or wid in seen:
            raise PageFileError(f"{where}: a unique id of a-z, 0-9, _ and -")
        seen.add(wid)
        if widget.get("kind") not in KINDS:
            raise PageFileError(f"{where}: kind is one of {', '.join(KINDS)}")
        if "map" in widget and widget["map"] is None:
            raise PageFileError(f"{where}.map: an object")
        mapping = widget.get("map")
        if isinstance(mapping, dict) and "select" in mapping:
            select = mapping["select"]
            if not isinstance(select, str) or not _PATH.fullmatch(select):
                raise PageFileError(f"{where}.map.select: a dotted path of the source's answer (rows.value)")
        entry = dict(widget, title=_line(widget.get("title"), 80, f"{where}.title"))
        if widget.get("hint") is not None:
            entry["hint"] = _line(widget["hint"], 200, f"{where}.hint")
        options = widget.get("options")
        if options is not None and not isinstance(options, dict):
            raise PageFileError(f"{where}: options is an object")
        options = options or {}
        if widget["kind"] == "note" and wid == NOTE_ID:
            if widget.get("source") is not None or options.get("text") is not None:
                raise PageFileError(f"{where}: the one note is `{NOTE_ID}`, with no source and no text: the run writes it")
            notes += 1
        elif widget["kind"] == "note" and "fill" in options:
            # A note code fills on every run (FILLS), never the model.
            if widget.get("source") is not None or set(options) != {"fill"} or options["fill"] not in FILLS:
                raise PageFileError(f"{where}: a filled note has options.fill, one of {', '.join(FILLS)}, and nothing else")
            entry["options"] = {"fill": options["fill"]}
        elif widget["kind"] == "note":
            # A fixed note: the file's own words, sent as they are every run.
            if widget.get("source") is not None or set(options) != {"text"}:
                raise PageFileError(f"{where}: a fixed note has its text (options.text) and nothing else; the run's note is `{NOTE_ID}`")
            entry["options"] = {"text": _words(options["text"], MAX_NOTE, f"{where}.options.text")}
        elif widget["kind"] == "diagram":
            # A fixed diagram: its source written in the file; the store checks the rest and draws it.
            if widget.get("source") is not None or widget.get("map") is not None or set(options) - DIAGRAM_KEYS \
                    or options.get("lang") not in ("d2", "mermaid"):
                raise PageFileError(f"{where}: a diagram has options.lang (d2 or mermaid) and options.source, and no source or map")
            entry["options"] = dict(options, source=_words(options.get("source"), MAX_DIAGRAM, f"{where}.options.source"))
            if options.get("caption") is not None:
                entry["options"]["caption"] = _line(options["caption"], 200, f"{where}.options.caption")
            for name in ("hints",):
                for node, said in (options.get(name) or {}).items():
                    _line(said, 160, f"{where}.options.{name}.{node}")
        elif widget["kind"] == "checklist" and widget.get("source") is None:
            # A fixed checklist: its items written in the file.
            items = options.get("items")
            if set(options) != {"items"} or widget.get("map") is not None or not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
                raise PageFileError(f"{where}: a checklist with no source has options.items, 1 to {MAX_ITEMS}, and nothing else")
            entry["options"] = {"items": [_item(item, f"{where}.options.items[{n}]") for n, item in enumerate(items)]}
        else:
            source = widget.get("source")
            if not isinstance(source, dict) or not isinstance(source.get("name"), str) or not _SOURCE.fullmatch(source["name"]):
                raise PageFileError(f"{where}: its source is the store's own (store.work, store.stats, ...) or one the business's broker "
                                    "reads for pages (admin.sales_counts)")
            if widget["kind"] in MAP_FIELDS:
                entry["map"], entry["options"] = _map(widget, where), _options(widget["kind"], options, where)
        checked.append(entry)
    if notes != 1:
        raise PageFileError(f"exactly one note widget, `{NOTE_ID}`, which the run writes")
    out["widgets"] = checked
    return out


def load(root: str, schedule_id: str) -> dict:
    """The schedule's page file, checked."""
    path = os.path.join(root, PAGES_DIR, f"{schedule_id}.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError as error:
        raise PageFileError(f"{PAGES_DIR}/{schedule_id}.json is missing") from error
    except (OSError, ValueError) as error:
        raise PageFileError(f"{PAGES_DIR}/{schedule_id}.json does not read: {type(error).__name__}") from error
    return check(data, schedule_id)


def note_of(answer: str, section) -> str:
    """The note's text: the answer's "For the page" section without its
    heading, ids taken out, cut to fit. `section` is schedules.markdown_section."""
    found = section(answer or "", NOTE_HEADING) or ""
    body = "\n".join(found.splitlines()[1:]) if found else ""
    text = scrub(body)
    if not text:
        return "This run wrote nothing for the page."
    return text if len(text) <= MAX_NOTE else text[:MAX_NOTE - 1].rsplit(" ", 1)[0] + "…"


def fills(page: dict) -> list:
    """The names of the notes code fills on this page (FILLS)."""
    return sorted({(w.get("options") or {}).get("fill") for w in page["widgets"] if (w.get("options") or {}).get("fill") in FILLS})


def save_body(page: dict, schedule_id: str, note: str, key: str, why: str, filled: dict | None = None, audience: str = "members") -> dict:
    """The body of the broker's page route (POST /v1/session/page) for this
    run's version: the file's widgets, fixed parts as the file says them, the
    run's note (the widget `note`) written in, and each filled note's text
    from `filled` ({fill: text}), ids taken out. `audience`: the job's
    `page_audience` (owners only for an owners-only job; the store checks it)."""
    widgets = []
    for widget in page["widgets"]:
        if widget["id"] == NOTE_ID:
            widget = dict(widget, options={"text": note})
        elif (widget.get("options") or {}).get("fill") in FILLS:
            text = scrub(str((filled or {}).get(widget["options"]["fill"]) or "")) or "Nothing to show this run."
            widget = dict(widget, options={"text": text if len(text) <= MAX_NOTE else text[:MAX_NOTE - 1].rsplit(" ", 1)[0] + "…"})
        widgets.append(widget)
    body = {"schema": 1, "key": key, "name": schedule_id, "title": page["title"], "audience": audience if audience in ("members", "owners") else "members", "pinned": page["pinned"],
            "why": why, "state": "final", "widgets": widgets, "topics": page["topics"],
            # The job's own page: made the first time even beside a page like it (docs/pages.md, "Close pages").
            "because": "this job's own page, kept by its runs"}
    for field in ("about", "time_zone", "layout"):
        if page.get(field):
            body[field] = page[field]
    return body
