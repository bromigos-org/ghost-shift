"""A scheduled job's own page (docs/pages.md, "A job's own page").

A schedule with `page: true` keeps one page of the company's: its file
`pages/<schedule id>.json` in the control repository says the page's title,
about line and widgets, and the job's run writes the next version of it
after its model has answered (scripts/schedule.py). The widgets come from
that file and nothing else: by default the model writes only the text of
the note widget whose id is `note`, from the section of its answer headed
"For the page".

    {"schema": 1, "title": "Overnight", "about": "...", "topics": ["overnight"],
     "pinned": true, "time_zone": "America/Los_Angeles",
     "widgets": [{"id": "needs-you", "kind": "list", "title": "Needs you", "hint": "...",
                  "source": {"name": "store.work", "params": {"days": 1}},
                  "map": {"select": "needs_you", "title": "title", "detail": "plain", "link": "open"}},
                 {"id": "note", "kind": "note", "title": "The night", "hint": "..."}]}

Beside the parts that read the store, a file may hold fixed parts written
in it: a note with its own text (any id but `note`), and a checklist with
its items and no source, and a table with its columns and rows and no source. They are sent as the file says them, every run, so
a written plan or report is a page of the company's from one file
(docs/pages.md, "Fixed parts"):

    {"id": "how-it-works", "kind": "note", "title": "How it works", "options": {"text": "..."}},
    {"id": "steps", "kind": "checklist", "title": "The steps",
     "options": {"items": [{"text": "Replay suite", "done": false, "who": "Todo"}]}}

and a diagram, its source in D2 or Mermaid, which the store draws (docs/pages.md, "Diagrams"):

    {"id": "how-it-works", "kind": "diagram", "title": "How it works",
     "options": {"lang": "d2", "source": "in -> planner -> vector", "caption": "...", "links": {...}, "hints": {...}}}

A note or a checklist may instead be filled by code on every run
(`"options": {"fill": "<name>"}`, nothing else; FILLS): what GitHub cost us,
or the owner's requests (agentlib/asks.py), never the model.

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
OVERNIGHT_MAX_WIDGETS = 14
MAX_NOTE = 4000
# A fixed checklist's items, as the store keeps them (sessions/pages.py check_options).
MAX_ITEMS = 30
MAX_ITEM = 200
MAX_WHO = 60
# A fixed (written) table, as the store keeps it (sessions/pages.py check_options).
MAX_COLUMNS = 8
MAX_COLUMN = 40
MAX_ROWS = 200
MAX_CELL = 300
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
                 "lower_is_better", "bands"},
}
# A goal's looks, and a gauge's bands, as the store takes them (sessions/pages.py PROGRESS_LOOKS, MAX_GAUGE_BANDS): a gauge
# (docs/pages.md, "Gauges, sparklines and renders") has 1 to 3 rising fractions of the target where its dial changes colour.
PROGRESS_LOOKS = ("meter", "coins", "gauge")
MAX_GAUGE_BANDS = 3
FORMATS = ("count", "percent", "money", "duration", "number")
_MESSAGE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
PICTURE_KEY_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}/[0-9]{1,15}-[0-9]{1,3}/[a-z0-9][a-z0-9_-]{0,63}\.(?:png|jpg|webp)")
MAX_EMAIL_CARDS = 30
# Parts code writes on every run, by name (`options.fill`), and the kind each
# fills: what GitHub cost us, as the shift doctor last counted it
# (agentlib/ghcost.py), and the owner's requests from the tracker and GitHub
# (agentlib/asks.py `BUILDERS`, a `tracker_asks` job). Never the model.
FILLS = {"github_cost": "note", "owner_asks.counts": "note", "owner_asks.stuck": "checklist", "owner_asks.requests": "checklist",
         # What shipped since the founders' last call (agentlib/sincecall.py, a `call-demo` job; docs/meetings.md, "Before the call").
         "since_call.merged": "timeline", "since_call.features": "note", "since_call.previews": "timeline",
         # The scheduled jobs' model comparison (agentlib/comparison.py; docs/schedules.md, "The model comparison"):
         # the table per job, the blinded answers, and where each job stands.
         "model_comparison.table": "note", "model_comparison.briefs": "note", "model_comparison.jobs": "checklist",
         # The standards we build on (agentlib/standards.py `fills`, the `standards-watch` job): each item's version against ours, what is
         # coming with its deadline, and the chain from its findings to work.
         "standards.daily": "note", "standards.weekly": "note", "standards.upcoming": "note", "standards.work": "note"}
# A filled timeline's moments, as the store keeps a written one (sessions/pages.py, "A timeline": MAX_MOMENTS,
# MAX_MOMENT_TITLE, MAX_MOMENT_DETAIL; tests/test_call_prep.py holds them equal). The store screens names out after
# the cut and clips what its markers lengthen, so a title cut here is never refused for its length.
MAX_MOMENTS = 100
MAX_MOMENT_TITLE = 120
MAX_MOMENT_DETAIL = 300
_MOMENT_AT = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)?")
_MOMENT_LINK = re.compile(r"https://[!-~]{1,490}")
UNFILLED = "Nothing to show this run."
# A fixed diagram's options, as the store takes them (sessions/diagram.py check).
DIAGRAM_KEYS = {"lang", "source", "caption", "links", "hints", "icons", "tones", "numbered"}
MAX_DIAGRAM = 12000
_WIDGET_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}")
# A live number in a note's words (docs/pages.md, "A written document"): `{{id}}`, the id of a number widget on the
# same page, as the store reads it (sessions/pages.py INLINE_RE); a name that is no number there refuses the save.
INLINE_RE = re.compile(r"\{\{([a-z][a-z0-9_-]{0,31})\}\}")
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


def _table(options, where: str) -> dict:
    """A fixed table's options: 1 to 8 column names and at most 200 rows, each as many cells (a line, a number, or empty)."""
    columns, rows = options.get("columns"), options.get("rows")
    if set(options) != {"columns", "rows"} or not isinstance(columns, list) or not 1 <= len(columns) <= MAX_COLUMNS \
            or not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise PageFileError(f"{where}: a table with no source has options.columns (1 to {MAX_COLUMNS}) and options.rows (at most {MAX_ROWS}), and nothing else")
    out = []
    for n, row in enumerate(rows):
        if not isinstance(row, list) or len(row) != len(columns):
            raise PageFileError(f"{where}.options.rows[{n}]: a list of {len(columns)} cells")
        out.append([cell if cell is None or (isinstance(cell, (int, float)) and not isinstance(cell, bool))
                    else _line(cell, MAX_CELL, f"{where}.options.rows[{n}]") for cell in row])
    return {"columns": [_line(c, MAX_COLUMN, f"{where}.options.columns") for c in columns], "rows": out}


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
    if options.get("bands") is not None:
        if options.get("look") != "gauge":
            raise PageFileError(f"{where}.options.bands: only on a gauge (look gauge)")
        bands = options["bands"]
        if (not isinstance(bands, list) or not 1 <= len(bands) <= MAX_GAUGE_BANDS
                or not all(not isinstance(b, bool) and isinstance(b, (int, float)) and 0 < b <= 1 for b in bands) or bands != sorted(set(bands))):
            raise PageFileError(f"{where}.options.bands: 1 to {MAX_GAUGE_BANDS} rising fractions of the target, above 0 and at most 1")
        out["bands"] = list(bands)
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
        if options["look"] not in PROGRESS_LOOKS:
            raise PageFileError(f"{where}.options.look: meter or coins, or gauge (a dial with its bands)")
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
    extra = set(data) - {"schema", "title", "about", "topics", "pinned", "order", "time_zone", "layout", "widgets", "generated_note"}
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
    order = data.get("order")
    if order is not None and (not out["pinned"] or isinstance(order, bool) or not isinstance(order, int) or not 1 <= order <= 99):
        raise PageFileError("order: 1 to 99, where a pinned page sits on the shelf (1 first)")
    if order is not None:
        out["order"] = order
    if data.get("time_zone") is not None and not (isinstance(data["time_zone"], str) and _TIME_ZONE.fullmatch(data["time_zone"])):
        raise PageFileError("time_zone: an IANA name (America/Los_Angeles)")
    if data.get("time_zone"):
        out["time_zone"] = data["time_zone"]
    if data.get("layout") is not None:
        if data["layout"] not in ("grid", "column", "document", "deck"):
            raise PageFileError("layout: grid, column, document or deck")
        out["layout"] = data["layout"]
    generated_note = data.get("generated_note", True)
    if not isinstance(generated_note, bool):
        raise PageFileError("generated_note: true or false")
    widgets = data.get("widgets")
    max_widgets = OVERNIGHT_MAX_WIDGETS if schedule_id == "overnight" else MAX_WIDGETS
    if not isinstance(widgets, list) or not 1 <= len(widgets) <= max_widgets:
        raise PageFileError(f"widgets: a list of 1 to {max_widgets}")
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
            notes += 1
            if generated_note:
                if widget.get("source") is not None or options.get("text") is not None:
                    raise PageFileError(f"{where}: the one note is `{NOTE_ID}`, with no source and no text: the run writes it")
            else:
                if widget.get("source") is not None or mapping is not None or set(options) != {"text"}:
                    raise PageFileError(f"{where}: with generated_note false, `{NOTE_ID}` needs fixed options.text")
                entry["options"] = {"text": _words(options["text"], MAX_NOTE, f"{where}.options.text")}
        elif "fill" in options:
            # A part code fills on every run (FILLS), never the model: a note or a checklist of the fill's kind.
            if (widget.get("source") is not None or widget.get("map") is not None or set(options) != {"fill"}
                    or FILLS.get(options["fill"] if isinstance(options["fill"], str) else "") != widget["kind"]):
                raise PageFileError(f"{where}: a filled part has options.fill and nothing else, one of "
                                    f"{', '.join(f'{name} ({kind})' for name, kind in FILLS.items())}, on a widget of that kind")
            entry["options"] = {"fill": options["fill"]}
        elif widget["kind"] == "note":
            # A fixed note: the file's own words, sent as they are every run.
            if widget.get("source") is not None or set(options) != {"text"}:
                raise PageFileError(f"{where}: a fixed note has its text (options.text) and nothing else; the run's note is `{NOTE_ID}`")
            entry["options"] = {"text": _words(options["text"], MAX_NOTE, f"{where}.options.text")}
        elif widget["kind"] == "diagram" and widget.get("source") is not None:
            source = widget["source"]
            if (not isinstance(source, dict) or source.get("name") != "store.flow" or set(source) - {"name", "params"}
                    or mapping is not None or set(options) - {"caption"}):
                raise PageFileError(f"{where}: a live diagram reads store.flow and takes only an optional caption")
            params = source.get("params", {})
            if (not isinstance(params, dict) or set(params) - {"days"} or not isinstance(params.get("days", 7), int)
                    or params.get("days", 7) not in (7, 14, 28)):
                raise PageFileError(f"{where}: store.flow takes 7, 14 or 28 days")
            if options.get("caption") is not None:
                entry["options"] = {"caption": _line(options["caption"], 200, f"{where}.options.caption")}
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
        elif widget["kind"] == "table" and widget.get("source") is None:
            # A fixed table: its columns and rows written in the file.
            if widget.get("map") is not None:
                raise PageFileError(f"{where}: a table with no source has no map")
            entry["options"] = _table(options, where)
        else:
            source = widget.get("source")
            if not isinstance(source, dict) or not isinstance(source.get("name"), str) or not _SOURCE.fullmatch(source["name"]):
                raise PageFileError(f"{where}: its source is the store's own (store.work, store.stats, ...) or one the business's broker "
                                    "reads for pages (admin.sales_counts)")
            if widget["kind"] in MAP_FIELDS:
                entry["map"], entry["options"] = _map(widget, where), _options(widget["kind"], options, where)
        checked.append(entry)
    if notes != 1:
        raise PageFileError(f"exactly one note widget with id `{NOTE_ID}`")
    numbers = {w["id"] for w in checked if w["kind"] == "number"}
    for index, entry in enumerate(checked):
        text = (entry.get("options") or {}).get("text") if entry["kind"] == "note" else None
        for name in INLINE_RE.findall(text or ""):
            if name not in numbers:
                # The store refuses the save for it (widget_<id>_inline_<name>_is_no_number_on_the_page): refused here first.
                raise PageFileError(f"widgets[{index}].options.text: {{{{{name}}}}} is a live number, so it names a number widget in this file")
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
    """The names of the parts code fills on this page (FILLS)."""
    return sorted({(w.get("options") or {}).get("fill") for w in page["widgets"] if (w.get("options") or {}).get("fill") in FILLS})


def filled_options(kind: str, value) -> dict:
    """A filled part's options from what code gave it: a note's text (a
    string, or {"text": ...}), a checklist's items ({"items": [...]}), ids
    taken out and cut to the store's limits; nothing given says so. A
    timeline's moments ({"moments": [{at, title, detail?, link?}], "today"}):
    each title and detail with ids taken out, a link kept only when https."""
    if kind == "timeline":
        moments = value.get("moments") if isinstance(value, dict) else None
        out = []
        for moment in (moments if isinstance(moments, list) else [])[:MAX_MOMENTS]:
            if not isinstance(moment, dict) or not _MOMENT_AT.fullmatch(str(moment.get("at") or "")):
                continue
            title = _cut(scrub(str(moment.get("title") or "")), MAX_MOMENT_TITLE)
            if not title:
                continue
            made = {"at": moment["at"], "title": title}
            detail = _cut(scrub(str(moment.get("detail") or "")), MAX_MOMENT_DETAIL)
            if detail:
                made["detail"] = detail
            if isinstance(moment.get("link"), str) and _MOMENT_LINK.fullmatch(moment["link"]):
                made["link"] = moment["link"]
            out.append(made)
        today = value.get("today") if isinstance(value, dict) else None
        return {"moments": out or [{"at": today if isinstance(today, str) and _MOMENT_AT.fullmatch(today) else "2026-01-01", "title": UNFILLED}]}
    if kind == "checklist":
        items = value.get("items") if isinstance(value, dict) else None
        if not isinstance(items, list) or not items:
            return {"items": [{"text": UNFILLED, "done": False}]}
        out = []
        for item in items[:MAX_ITEMS]:
            if not isinstance(item, dict):
                continue
            line = {"text": _cut(scrub(str(item.get("text") or "")), MAX_ITEM) or UNFILLED, "done": item.get("done") is True}
            if item.get("who"):
                line["who"] = _cut(scrub(str(item["who"])), MAX_WHO)
            out.append(line)
        return {"items": out or [{"text": UNFILLED, "done": False}]}
    text = value.get("text") if isinstance(value, dict) else value
    return {"text": _cut(scrub(str(text or "")), MAX_NOTE) or UNFILLED}


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most - 1].rsplit(" ", 1)[0] + "…"


def save_body(page: dict, schedule_id: str, note: str, key: str, why: str, filled: dict | None = None, audience: str = "members") -> dict:
    """The body of the broker's page route (POST /v1/session/page) for this
    run's version: the file's widgets, fixed parts as the file says them, the
    run's note written in when `note` has no fixed text, and each filled part from
    `filled` ({fill: a note's text, or the part's built options}), ids taken
    out; a part with nothing filled says so. `audience`: the job's
    `page_audience` (owners only for an owners-only job; the store checks it)."""
    widgets = []
    for widget in page["widgets"]:
        if widget["id"] == NOTE_ID and (widget.get("options") or {}).get("text") is None:
            widget = dict(widget, options={"text": note})
        elif (widget.get("options") or {}).get("fill") in FILLS:
            widget = dict(widget, options=filled_options(widget["kind"], (filled or {}).get(widget["options"]["fill"])))
        widgets.append(widget)
    body = {"schema": 1, "key": key, "name": schedule_id, "title": page["title"], "audience": audience if audience in ("members", "owners") else "members", "pinned": page["pinned"],
            "why": why, "state": "final", "widgets": widgets, "topics": page["topics"],
            # The job's own page: made the first time even beside a page like it (docs/pages.md, "Close pages").
            "because": "this job's own page, kept by its runs"}
    for field in ("about", "time_zone", "layout", "order"):
        if page.get(field):
            body[field] = page[field]
    return body


# The page guide (prompts/page-guide.md): what each widget is for, and the
# four rules a ghost's page is held to before `page_make` or `page_edit` sends
# it (scripts/ghosts_mcp.py; docs/pages.md, "Ghosts and pages"). `lint` names
# every rule a page breaks; the store's own check still decides the rest.
PAGE_GUIDE = "prompts/page-guide.md"
RULES = ("one-screen", "numbers-as-widgets", "empty-state", "names-not-ids")
# The desktop's grid (deskview/static/pages.css `.grid`, `.w.<size>`): 12
# columns; each size class's area in cells (columns times rows it spans).
GRID_COLUMNS = 12
SCREEN_ROWS = 6
SIZE_AREA = {"compact": 3, "standard": 4, "wide": 8, "tall": 8, "large": 16}
# A widget that reads a source says, in its hint, when it shows nothing, and why: a sentence starting
# "Empty when" and going on with at least one word ("Empty when." alone says nothing).
EMPTY_WHEN = re.compile(r"(?:^|[.!?]\s+)Empty when\s+[^\W_]")
# A note is "mostly figures" with at least this many label-and-number lines,
# and more of them than of every other line.
MIN_FIGURE_LINES = 3
# "Merged: 12", "- **Pass rate** - 87%", "Cost = $1,204.50", "Open: 4 pull requests (2 stuck)":
# a label, then a number (with a percent, a currency or a unit of up to three words) and nothing more said.
_FIGURE = re.compile(
    r"[A-Za-z][\w '’&()/,.#+-]{0,79}?\s*(?::|=|—|–|\s-\s)\s*[~≈]?[$€£]?[-+]?[0-9][0-9,]*(?:\.[0-9]+)?"
    r"\s*(?:%|[A-Za-z]{1,12}(?:/[A-Za-z]{1,6})?(?:\s[A-Za-z]{1,12}){0,2})?(?:\s*\([^)]{0,80}\))?\.?")
_NUMBER_CELL = re.compile(r"[~≈]?[$€£]?[-+]?[0-9][0-9,]*(?:\.[0-9]+)?\s*(?:%|[A-Za-z]{1,12})?")
_LIST_MARK = re.compile(r"^(?:[-*+]|[0-9]{1,3}[.)])\s+")
_TABLE_RULE = re.compile(r"^\|?[\s:|-]+\|?$")
# The words of a widget's options a person reads, by option name (sessions/pages.py check_options): a
# string, a list of strings or of rows, or an object of name to words. Never a source's path, a stored
# file's key, a link, an embedded page's id or a diagram's source.
_READ_OPTIONS = ("text", "caption", "target_hint", "goal", "unit", "columns", "rows", "hints", "changes")
_READ_ITEM_FIELDS = ("text", "who", "caption", "detail", "title", "name", "what", "why")


def _figure_line(line: str) -> bool:
    """A note's line that is a label and a number and nothing else (a list item or a two-or-more cell table row too)."""
    text = _LIST_MARK.sub("", line.strip())
    text = text.replace("**", "").replace("__", "").replace("`", "").strip()
    if text.startswith("|"):
        cells = [cell.strip() for cell in text.strip("|").split("|")]
        return len(cells) >= 2 and bool(re.match(r"[A-Za-z]", cells[0])) and all(_NUMBER_CELL.fullmatch(c) for c in cells[1:] if c) \
            and any(cells[1:])
    return bool(_FIGURE.fullmatch(text))


def figure_lines(text: str) -> tuple[int, int]:
    """(label-and-number lines, lines counted) of a note's Markdown: blank lines, headings, fences and a
    table's rule line are not counted."""
    figures = counted = 0
    for line in (text or "").splitlines():
        bare = line.strip()
        if not bare or bare.startswith("#") or bare.startswith("```") or (bare.startswith("|") and _TABLE_RULE.fullmatch(bare)):
            continue
        counted += 1
        figures += _figure_line(bare)
    return figures, counted


def _read_words(widget: dict) -> list[tuple[str, str]]:
    """(where, words) for every text of a widget a person reads: its title, hint and the words in its options."""
    wid = widget.get("id") if isinstance(widget.get("id"), str) else "?"
    out = [(f"widget {wid} {name}", widget[name]) for name in ("title", "hint") if isinstance(widget.get(name), str)]
    options = widget.get("options") if isinstance(widget.get("options"), dict) else {}

    def walk(where: str, value):
        if isinstance(value, str):
            out.append((where, value))
        elif isinstance(value, list):
            for entry in value:
                walk(where, entry)
        elif isinstance(value, dict):
            for name, entry in value.items():
                walk(f"{where}.{name}", entry)

    for name in _READ_OPTIONS:
        if name in options:
            walk(f"widget {wid} {name}", options[name])
    for name in ("items", "moments", "lanes"):
        for entry in options.get(name) or [] if isinstance(options.get(name), list) else []:
            if not isinstance(entry, dict):
                continue
            for field in _READ_ITEM_FIELDS:
                if isinstance(entry.get(field), str):
                    out.append((f"widget {wid} {name}.{field}", entry[field]))
            for card in entry.get("cards") or [] if isinstance(entry.get("cards"), list) else []:
                for field in _READ_ITEM_FIELDS:
                    if isinstance(card, dict) and isinstance(card.get(field), str):
                        out.append((f"widget {wid} lanes.cards.{field}", card[field]))
    return out


def lint(page) -> list[dict]:
    """The page guide's rules a page breaks, in RULES order: each {"rule", "why", "where": [...]}.
    An empty list is a page that keeps them all. `page` is a save or a declaration (title, about,
    layout, widgets); what is not shaped as one is left to the store's check."""
    if not isinstance(page, dict):
        return []
    widgets = [w for w in page.get("widgets") or [] if isinstance(w, dict)] if isinstance(page.get("widgets"), list) else []
    found = []
    if (page.get("layout") or "grid") == "grid":
        # A size that is not one of the names (a list, an object) counts as the default; the store refuses it.
        area = sum(SIZE_AREA.get(w["size"] if isinstance(w.get("size"), str) else "standard", SIZE_AREA["standard"]) for w in widgets)
        if area > GRID_COLUMNS * SCREEN_ROWS:
            found.append({"rule": "one-screen", "why": f"its widgets fill {area} grid cells, more than one screen ({SCREEN_ROWS} rows of "
                                                       f"{GRID_COLUMNS}, {GRID_COLUMNS * SCREEN_ROWS}): lead with what changed, make the rest "
                                                       "smaller, or move the detail to another page",
                          "where": [f"area {area}"]})
    prose = []
    for w in widgets:
        text = (w.get("options") or {}).get("text") if w.get("kind") == "note" and isinstance(w.get("options"), dict) else None
        if isinstance(text, str):
            figures, counted = figure_lines(text)
            if figures >= MIN_FIGURE_LINES and figures * 2 > counted:
                prose.append(f"widget {w.get('id')}: {figures} of {counted} lines are a label and a number")
    if prose:
        found.append({"rule": "numbers-as-widgets", "why": "a note that is mostly label-and-number lines: show each figure as a number, "
                                                           "series or bars widget that reads its source, and keep the note for what they mean",
                      "where": prose})
    silent = [f"widget {w.get('id')}" for w in widgets if w.get("source") is not None
              and not EMPTY_WHEN.search(w.get("hint") if isinstance(w.get("hint"), str) else "")]
    if silent:
        found.append({"rule": "empty-state", "why": "a widget that reads a source says in its hint, as a sentence starting 'Empty when', "
                                                    "why it may show nothing", "where": silent})
    words = [("page title", page.get("title")), ("page about", page.get("about"))]
    for w in widgets:
        words += _read_words(w)
    ids = [f"{where}: {shaped[0]!r}" for where, text in words if isinstance(text, str) for shaped in [id_shaped(text)] if shaped]
    if ids:
        found.append({"rule": "names-not-ids", "why": "a word a person reads is an id: name the thing (a ghost by its callsign, work by "
                                                      "its title, a page by its title); a ticket's own key beside its title stays",
                      "where": ids})
    return found
