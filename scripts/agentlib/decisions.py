"""Decision records (docs/decisions/README.md): one decision per file, its
title the decision, a timestamp id, a status that says who decided and
when, never rewritten (a new record supersedes an old one).

The verify job of a work run hands the gate reviewer two sources as data
(`sources_block`): the company's own records, in the control repository's
`docs/decisions/` (for every repository's review; they never leave the
private side), and the records of the repository under review, from the
folder its projects.yml entry names (`decisions:`), else `docs/decisions/`,
else `.agents/decisions/` (`FOLDERS`), for a repository whose `docs/` is
published. Both are read from a default branch only, never from the change.
The reviewer may answer that the change contradicts one (agentlib/verdict.py
`contradicts`), which goes to a person instead of a fix round
(scripts/work.py, `finish`). `tests/test_decisions.py` holds this
repository's own records to the shape.

Each record's clauses have stable ids (control#1298, GS-473, ticket 967;
`clauses`): the record's id, a dot and the clause's number in its body,
`20261202-210000.3`. A record is never rewritten, so a clause's number never
moves. The blocks the runs read show each clause's number as `[c3]`; the
gate marks a clause that settled or misled a point with `[<clause id>
helped]` or `[<clause id> misled]` in a reason, and `tally` counts the marks
in the Reviews ledger. The corrections job is given the counts and proposes a
change to one clause, which `delta` turns into the superseding record (never
a rewrite of the whole file); `render_html` is the page with each clause's
id and its counters (scripts/decisions_page.py).

Standard library only.
"""

from __future__ import annotations

import os
import re

__all__ = ["FOLDER", "FALLBACK_FOLDER", "FOLDERS", "ID_RE", "FILE_RE", "parse", "in_force", "read_files", "read_folder", "prompt_block", "sources_block",
           "MAX_BLOCK_CHARS", "WRITER_BLOCK_CHARS", "applies", "route", "lint", "index_text", "stale",
           "clauses", "CLAUSE_ID_RE", "MARK_RE", "marks", "tally", "render_html", "delta"]

# Where a repository keeps its records: the folder its projects.yml entry
# names, else the first of these that holds a record. `.agents/decisions`
# is for a repository whose `docs/` is published (a documentation site):
# internal records must not be published with it.
FOLDER = "docs/decisions"
FALLBACK_FOLDER = ".agents/decisions"
FOLDERS = (FOLDER, FALLBACK_FOLDER)
ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}$")
FILE_RE = re.compile(r"^([0-9]{8}-[0-9]{6})-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
_HEADING = re.compile(r"^# ([0-9]{8}-[0-9]{6}) — (\S.{0,199})$")
_STATUS = re.compile(r"^Status: (accepted|superseded by ([0-9]{8}-[0-9]{6})) \(([^()\n]{1,80}), ([0-9]{4}-[0-9]{2}-[0-9]{2})\)$")
_SUPERSEDES = re.compile(r"^Supersedes:? ([0-9]{8}-[0-9]{6})\b", re.M)
# What a record applies to and what it builds on (docs/decisions/README.md "Routing"), each an optional
# line of its own after the status: `Applies to: repos agents, brodec; paths scripts/agentlib/**; kinds fix, docs`
# and `Depends on: 20261202-100535, 20261202-180000`. A record with no `Applies to:` applies to every run.
_APPLIES = re.compile(r"^Applies to: (.{1,500})$")
_DEPENDS = re.compile(r"^Depends on: ([0-9]{8}-[0-9]{6}(?:, [0-9]{8}-[0-9]{6}){0,9})$")
_FACET = re.compile(r"^(repos|paths|kinds) (\S.{0,300})$")
# The code a record is about, on a line of its own after the
# status: `Cites: scripts/agentlib/ladder.py:40-80, docs/lead.md`, each a path
# from the repository's root with an optional line or range, at most ten. The
# linter checks each is there; the shift doctor flags a record whose cited
# code changed after it was written.
_CITES = re.compile(r"^Cites: (.{1,800})$")
_CITE = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9._/-]{0,199})(?::([1-9][0-9]{0,5})(?:-([1-9][0-9]{0,5}))?)?$")
MAX_CITES = 10
MAX_ROUTED_RECORD_CHARS = 4000
MAX_RECORD_BYTES = 8 * 1024
MAX_RECORDS = 300
MAX_BLOCK_CHARS = 48 * 1024
# The writer's block: the records that apply, whole, in this much;
# and the index of every other record in force, one line each, in this much.
WRITER_BLOCK_CHARS = 16 * 1024
MAX_INDEX_CHARS = 8 * 1024


def parse(name: str, text: str) -> dict | None:
    """One record, or None if it is not one: {id, title, status
    (`accepted` or `superseded`), superseded_by, who, date, body}. `name`
    is the file's name in the folder."""
    found = FILE_RE.match(name or "")
    if not found or not isinstance(text, str) or len(text.encode("utf-8", "replace")) > MAX_RECORD_BYTES:
        return None
    lines = text.replace("\r\n", "\n").split("\n")
    heading = _HEADING.match(lines[0]) if lines else None
    if not heading or heading.group(1) != found.group(1):
        return None
    status = next((_STATUS.match(line) for line in lines[1:6] if line.startswith("Status:")), None)
    if not status:
        return None
    head = lines[1:8]
    applies, depends = {}, []
    found_applies = next((_APPLIES.match(line) for line in head if line.startswith("Applies to:")), None)
    if found_applies:
        for part in found_applies.group(1).split(";"):
            facet = _FACET.match(part.strip())
            if not facet:
                return None                     # a routing line of another shape is no record: the linter says so
            applies[facet.group(1)] = sorted({v.strip() for v in facet.group(2).split(",") if v.strip()})
    cites = []
    found_cites = next((_CITES.match(line) for line in head if line.startswith("Cites:")), None)
    if any(line.startswith("Cites:") for line in head) and not found_cites:
        return None
    if found_cites:
        for part in found_cites.group(1).split(",")[:MAX_CITES + 1]:
            cite = _CITE.match(part.strip())
            if not cite or ".." in cite.group(1).split("/") or len(cites) >= MAX_CITES:
                return None                     # a citation of another shape is no record: the linter says so
            start = int(cite.group(2)) if cite.group(2) else 0
            end = int(cite.group(3)) if cite.group(3) else start
            if end < start:
                return None
            cites.append({"path": cite.group(1), "start": start, "end": end})
    found_depends = next((_DEPENDS.match(line) for line in head if line.startswith("Depends on:")), None)
    if any(line.startswith("Depends on:") for line in head) and not found_depends:
        return None
    if found_depends:
        depends = [d.strip() for d in found_depends.group(1).split(",")]
    body = "\n".join(line for line in lines[1:] if not line.startswith(("Status:", "Applies to:", "Depends on:", "Cites:"))).strip()
    return {"id": heading.group(1), "title": heading.group(2).strip(), "status": "accepted" if status.group(1) == "accepted" else "superseded",
            "superseded_by": status.group(2) or "", "who": status.group(3), "date": status.group(4), "body": body,
            "applies": applies, "depends_on": depends, "cites": cites}


def in_force(records: list[dict]) -> list[dict]:
    """The records nothing supersedes, newest first. A record counts as
    superseded when its own status says so, or when a newer record says
    `Supersedes: <its id>` on a line of its own."""
    named = {old for r in records for old in _SUPERSEDES.findall(r["body"]) if old < r["id"]}
    return sorted((r for r in records if r["status"] == "accepted" and r["id"] not in named), key=lambda r: r["id"], reverse=True)


def _glob(pattern: str, path: str) -> bool:
    """`**` any depth, `*` within one folder, else the exact path (the paths a record names)."""
    regex = re.escape(pattern).replace(r"\*\*", "\0").replace(r"\*", "[^/]*").replace("\0", ".*")
    return re.fullmatch(regex, path) is not None


def _overlaps(pattern: str, scope: str) -> bool:
    """Can a path matching the glob `scope` (a lead's scope) match
    `pattern`? By the two literal stems before their first `*`: one is a
    start of the other. Errs on loading a record, never on leaving one out."""
    stem, scope_stem = pattern.split("*", 1)[0], scope.split("*", 1)[0]
    return stem.startswith(scope_stem) or scope_stem.startswith(stem)


def applies(record: dict, repo: str, paths, kind: str) -> bool:
    """Does a record apply to a run in `repo` changing `paths`, of ticket
    `kind`? Each facet it names must match (a repository by name, a path by
    one of its patterns, a kind); a facet it does not name matches all, and
    an unknown kind or no paths match every record that names them."""
    rules = record.get("applies") or {}
    if rules.get("repos") and repo.lower() not in {r.lower() for r in rules["repos"]}:
        return False
    if rules.get("kinds") and kind and kind not in rules["kinds"]:
        return False
    if rules.get("paths") and paths and not any(_glob(p, path) or ("*" in path and _overlaps(p, path)) for p in rules["paths"] for path in paths):
        return False
    return True


def route(records: list[dict], repo: str, paths, kind: str = "") -> list[dict]:
    """The records in force a run loads: those that apply to it,
    and the records they depend on, one level (a routing index, then the
    records: never a deeper tree), newest first."""
    live = in_force(records)
    by_id = {r["id"]: r for r in live}
    chosen = {r["id"] for r in live if applies(r, repo, list(paths or ()), kind)}
    chosen |= {dep for rid in list(chosen) for dep in by_id[rid].get("depends_on") or [] if dep in by_id}
    return [r for r in live if r["id"] in chosen]


def _files_under(root: str) -> list[str]:
    """Every file path in a checkout, from its root (no `.git`), for the
    orphan check."""
    out = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__")]
        out += [os.path.relpath(os.path.join(folder, n), root).replace(os.sep, "/") for n in names]
    return out


def lint(records: list[dict], files: dict | None = None, root: str = "", repo: str = "") -> list[str]:
    """What is wrong with a set of records, in plain words (the linter CI
    runs): a file that is no record, an id twice, a dependency or a
    supersession on an id that is not there, a dependency cycle, a record
    over MAX_ROUTED_RECORD_CHARS. `files`: {name: text}, to name the files
    that did not parse. With `root` (the checkout of `repo`, the repository
    the records live in): a cited file that is not there or a cited line past
    its end, and an orphan: a record in force for this repository alone (no
    `repos`, or only `repo`) whose `paths` match no file here."""
    problems = []
    if root:
        present = _files_under(root)
        for record in in_force(records):
            for cite in record.get("cites") or []:
                path = os.path.join(root, cite["path"])
                if not os.path.isfile(path):
                    problems.append(f"{record['id']}: cites {cite['path']}, which is not in the repository")
                    continue
                if cite["end"]:
                    try:
                        with open(path, encoding="utf-8", errors="replace") as handle:
                            count = sum(1 for _line in handle)
                    except OSError:
                        count = 0
                    if cite["end"] > count:
                        problems.append(f"{record['id']}: cites {cite['path']} line {cite['end']}, past its end (line {count})")
            rules = record.get("applies") or {}
            ours = not rules.get("repos") or (repo and {r.lower() for r in rules["repos"]} == {repo.lower()})
            if ours and rules.get("paths") and not any(_glob(p, f) for p in rules["paths"] for f in present):
                problems.append(f"{record['id']}: applies to paths that match no file here ({', '.join(rules['paths'])}), so no run loads it")
    for name, text in sorted((files or {}).items()):
        if name != "README.md" and parse(name, text) is None:
            problems.append(f"{name}: not a record of the shape docs/decisions/README.md gives")
    ids = [r["id"] for r in records]
    problems += [f"{rid}: the id is used twice" for rid in sorted({i for i in ids if ids.count(i) > 1})]
    known = set(ids)
    for record in records:
        problems += [f"{record['id']}: depends on {dep}, which is not a record" for dep in record.get("depends_on") or [] if dep not in known]
        if record.get("superseded_by") and record["superseded_by"] not in known:
            problems.append(f"{record['id']}: superseded by {record['superseded_by']}, which is not a record")
        if len(record["body"]) > MAX_ROUTED_RECORD_CHARS:
            problems.append(f"{record['id']}: {len(record['body'])} characters, over the {MAX_ROUTED_RECORD_CHARS} a record may take")
    graph = {r["id"]: [d for d in r.get("depends_on") or [] if d in known] for r in records}

    def cycle(start: str) -> bool:
        seen, stack = set(), list(graph.get(start, []))
        while stack:
            node = stack.pop()
            if node == start:
                return True
            if node not in seen:
                seen.add(node)
                stack += graph.get(node, [])
        return False

    problems += [f"{rid}: its dependencies come back to it (a cycle)" for rid in sorted(graph) if cycle(rid)]
    return list(dict.fromkeys(problems))


def stale(records: list[dict], changed_on) -> list[dict]:
    """The records in force whose cited code changed after the record was
    written: `changed_on(path)` is the day (YYYY-MM-DD) the path
    last changed, or None when not known. [{id, path, record, changed}],
    each record and path once. A record about code that moved on may no
    longer hold: the shift doctor asks for it to be checked."""
    out, seen = [], set()
    for record in in_force(records):
        for cite in record.get("cites") or []:
            if (record["id"], cite["path"]) in seen:
                continue
            seen.add((record["id"], cite["path"]))
            day = changed_on(cite["path"])
            if isinstance(day, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day) and day > record["date"]:
                out.append({"id": record["id"], "path": cite["path"], "record": record["date"], "changed": day})
    return out


def read_files(files: dict[str, str]) -> list[dict]:
    """The records among {file name: text} (names inside the folder),
    each id once (the first in name order), at most MAX_RECORDS."""
    out, seen = [], set()
    for name in sorted(files)[:MAX_RECORDS]:
        record = parse(name, files[name])
        if record and record["id"] not in seen:
            seen.add(record["id"])
            out.append(record)
    return out


def read_folder(path: str) -> list[dict]:
    """The records in a folder on disk (the control repository's checkout):
    regular files only (never a link), named like a record, each at most
    MAX_RECORD_BYTES, at most MAX_RECORDS; [] when the folder is not there."""
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return []
    files = {}
    for name in names:
        full = os.path.join(path, name)
        if len(files) >= MAX_RECORDS or not FILE_RE.match(name) or os.path.islink(full) or not os.path.isfile(full):
            continue
        try:
            if os.path.getsize(full) > MAX_RECORD_BYTES:
                continue
            with open(full, encoding="utf-8") as handle:
                files[name] = handle.read()
        except (OSError, UnicodeDecodeError):
            continue
    return read_files(files)


# A clause (control#1298): a numbered or bulleted item of a record's body with
# the lines that continue it, or a paragraph; a heading or a blank line ends
# one, and a `Supersedes:` line is the record's, never a clause. Its id: the
# record's id, a dot, its number counting from 1.
_ITEM = re.compile(r"^(?:[0-9]{1,3}[.)]|[-*+])[ \t]+\S")
_FENCE = re.compile(r"^[ \t]*(?:```|~~~)")
CLAUSE_ID_RE = re.compile(r"\b([0-9]{8}-[0-9]{6})\.([1-9][0-9]{0,2})\b")
# The gate's mark on a clause, inside one of its reasons (prompts/review-decisions.md).
MARK_RE = re.compile(r"\[([0-9]{8}-[0-9]{6}\.[1-9][0-9]{0,2})[ \t]+(helped|misled)\]", re.I)
EFFECTS = ("helped", "misled")
MAX_CLAUSES = 120


def _spans(body: str) -> list[tuple[int, int]]:
    """Where each clause of a body is: [(first line, last line + 1)] over
    `body.split("\n")`. A fenced block stays inside the clause it is in."""
    lines = (body or "").split("\n")
    spans, start, fenced = [], None, False
    for number, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            if start is None:
                start = number
            continue
        if fenced:
            continue
        if not line.strip() or line.startswith("#") or _SUPERSEDES.match(line):
            if start is not None:
                spans.append((start, number))
                start = None
            continue
        if _ITEM.match(line) and start is not None:
            spans.append((start, number))
            start = None
        if start is None:
            start = number
    if start is not None:
        spans.append((start, len(lines)))
    return spans[:MAX_CLAUSES]


def clauses(record: dict) -> list[dict]:
    """A record's clauses, in order: [{id, n, text}]. The id is stable: a
    record is never rewritten (a new one supersedes it)."""
    lines = (record.get("body") or "").split("\n")
    return [{"id": f"{record['id']}.{n}", "n": n, "text": "\n".join(lines[a:b]).strip()} for n, (a, b) in enumerate(_spans(record.get("body") or ""), 1)]


def _marked_body(record: dict) -> str:
    """The body as the runs read it: each clause's first line starts with its
    number, `[c3]`, so the gate can name the clause (`<record id>.3`)."""
    lines = (record.get("body") or "").split("\n")
    for n, (a, _b) in enumerate(_spans(record.get("body") or ""), 1):
        lines[a] = f"[c{n}] {lines[a]}"
    return "\n".join(lines)


def _entry(record: dict) -> str:
    return f"## {record['id']} — {record['title']}\nStatus: accepted ({record['who']}, {record['date']})\n{_marked_body(record)}\n"


def marks(reasons) -> dict[str, set]:
    """The clauses one verdict marked: {clause id: {"helped", "misled"}}."""
    out: dict[str, set] = {}
    for reason in reasons or []:
        for clause, effect in MARK_RE.findall(str(reason)):
            out.setdefault(clause, set()).add(effect.lower())
    return out


def tally(entries, records=None) -> dict[str, dict]:
    """How often the gate marked each clause, over Reviews-ledger entries
    (each with `reasons`): {clause id: {"helped": n, "misled": n}}, one count
    a verdict and effect. With `records`, only clauses that are there."""
    known = {c["id"] for r in records for c in clauses(r)} if records is not None else None
    out: dict[str, dict] = {}
    for entry in entries or []:
        for clause, effects in marks(getattr(entry, "reasons", None) if not isinstance(entry, dict) else entry.get("reasons")).items():
            if known is not None and clause not in known:
                continue
            row = out.setdefault(clause, {"helped": 0, "misled": 0})
            for effect in effects:
                row[effect] += 1
    return out


def _escape(text) -> str:
    """HTML-escape text and attribute values (the lead's image carries this
    file with no module beyond os and re: lead/tests/test_answering.py)."""
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#x27;"))


def render_html(records: list[dict], counts: dict | None = None, title: str = "Decision records", window: str = "") -> str:
    """The records in force as a page: each clause an element whose `id` is
    the clause's id, with its `helped` and `misled` counters shown beside it
    (from `tally`). Text is escaped; nothing is fetched."""
    counts = counts or {}
    esc = _escape
    parts = ["<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">', f"<title>{esc(title)}</title>",
             "<style>body{font:15px/1.5 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
             "li.clause{margin:.5rem 0;white-space:pre-wrap}.counts{font-size:12px;margin-left:.5rem;color:#555}"
             ".helped{color:#1a7f37}.misled{color:#b42318}</style></head><body>", f"<h1>{esc(title)}</h1>"]
    if window:
        parts.append(f'<p class="window">Counted by the gate {esc(window)}.</p>')
    for record in in_force(records):
        parts.append(f'<article id="{esc(record["id"])}"><h2>{esc(record["title"])}</h2>'
                     f'<p class="status">Decided by {esc(record["who"])}, {esc(record["date"])}</p><ol class="clauses">')
        for clause in clauses(record):
            row = counts.get(clause["id"]) or {}
            helped, misled = int(row.get("helped") or 0), int(row.get("misled") or 0)
            parts.append(f'<li class="clause" id="{esc(clause["id"])}" data-helped="{helped}" data-misled="{misled}">{esc(clause["text"])}'
                         f'<span class="counts"><span class="helped" title="Times the gate said this clause helped">helped {helped}</span> · '
                         f'<span class="misled" title="Times the gate said this clause misled a change">misled {misled}</span></span></li>')
        parts.append("</ol></article>")
    parts.append("</body></html>")
    return "\n".join(parts) + "\n"


def delta(record: dict, clause_id: str, text: str, new_id: str, who: str, date: str, title: str = "") -> str:
    """The text of the record that supersedes `record` with one clause
    changed (the corrections job's smallest edit, merged by code rather than
    a rewrite of the file): every other line as it was, the routing lines
    kept, `Supersedes: <old id>` and the changed clause named. Raises
    ValueError for a clause that is not the record's, an empty change or a
    bad id or date."""
    found = CLAUSE_ID_RE.fullmatch(clause_id or "")
    if not found or found.group(1) != record["id"]:
        raise ValueError(f"{clause_id!r} is not a clause of {record['id']}")
    if not ID_RE.match(new_id or "") or new_id <= record["id"]:
        raise ValueError("the new record needs a timestamp id after the old one's")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date or "") or not (who or "").strip() or "(" in who or ")" in who:
        raise ValueError("the new record needs who decided it and the day")
    text = (text or "").strip()
    if not text:
        raise ValueError("an empty clause; to drop a clause, say so in its place")
    spans = _spans(record.get("body") or "")
    n = int(found.group(2))
    if n > len(spans):
        raise ValueError(f"{record['id']} has {len(spans)} clauses")
    lines = (record.get("body") or "").split("\n")
    a, b = spans[n - 1]
    body = "\n".join(lines[:a] + text.split("\n") + lines[b:]).strip()
    head = [f"# {new_id} — {(title or record['title']).strip()}", "", f"Status: accepted ({who.strip()}, {date})"]
    rules = record.get("applies") or {}
    if rules:
        head.append("Applies to: " + "; ".join(f"{facet} {', '.join(rules[facet])}" for facet in ("repos", "paths", "kinds") if rules.get(facet)))
    if record.get("depends_on"):
        head.append("Depends on: " + ", ".join(record["depends_on"]))
    if record.get("cites"):
        head.append("Cites: " + ", ".join(c["path"] + (f":{c['start']}" + (f"-{c['end']}" if c["end"] != c["start"] else "") if c["start"] else "") for c in record["cites"]))
    return "\n".join(head + ["", f"Supersedes: {record['id']} (changes its clause {clause_id} only; the rest as it was)", "", body]) + "\n"


def sources_block(company: list[dict], repository: list[dict], folder: str = FOLDER, most: int = MAX_BLOCK_CHARS) -> tuple[str, list[str]]:
    """The DECISION RECORDS block from both sources, and the ids it shows in
    full. What is kept when they do not all fit in `most` characters: the
    company's records in force first, newest first, then the repository's,
    newest first; each record whole or not at all, the ones left out listed
    by id and title (the reviewer cannot find a contradiction of a record it
    was not shown in full, so those ids are not returned). A repository
    record with the id of a company record is left out (the company's
    holds). `folder` is where the repository's records were read, for the
    heading."""
    sections = [("Company-wide (the control repository's docs/decisions/, for every repository)", in_force(company)),
                (f"This repository's own ({folder}/)", in_force(repository))]
    shown, parts, rest, used, seen = [], [], [], 0, set()
    for heading, found in sections:
        texts = []
        for record in found:
            if record["id"] in seen:
                rest.append(f"- {record['id']} — {record['title']} (the same id as a company-wide record, which holds)")
                continue
            seen.add(record["id"])
            text = _entry(record)
            # What adding it costs, exactly: the text, the newline that joins
            # it, and the section's heading line with the first of its records.
            cost = len(text) + 1 + (0 if texts else len(heading) + 7)
            if used + cost <= most:
                texts.append(text)
                shown.append(record["id"])
                used += cost
            else:
                rest.append(f"- {record['id']} — {record['title']}")
        if texts:
            parts.append(f"### {heading}\n\n" + "\n".join(texts))
    if rest:
        parts.append("Not shown in full (no room):\n" + "\n".join(rest[:200]) + "\n")
    return "\n".join(parts), shown


def index_text(company: list[dict], repository: list[dict], shown, folder: str = FOLDER, most: int = MAX_INDEX_CHARS) -> str:
    """Every record in force not shown in full, one line each (id, title and
    what it applies to), company-wide first: the small index a run always
    has, so a record the routing left out is still known by name and can be
    read when it turns out to apply (ticket 716; an index always loaded beats
    bodies fetched on demand). '' when nothing is left out."""
    shown, lines, used = set(shown or ()), [], 0
    for where, found in (("company-wide", in_force(company)), (f"{folder}/", in_force(repository))):
        for record in found:
            if record["id"] in shown:
                continue
            rules = record.get("applies") or {}
            scope = "; ".join(f"{facet} {', '.join(rules[facet])}" for facet in ("repos", "paths", "kinds") if rules.get(facet))
            line = f"- {record['id']} — {record['title']} ({where}{'; ' + scope if scope else ''})"
            if used + len(line) + 1 > most:
                lines.append("- ... and more, not listed (no room)")
                return "Every other record in force, by id and title:\n" + "\n".join(lines) + "\n"
            lines.append(line)
            used += len(line) + 1
    return "Every other record in force, by id and title:\n" + "\n".join(lines) + "\n" if lines else ""


def prompt_block(records: list[dict], most: int = MAX_BLOCK_CHARS) -> tuple[str, list[str]]:
    """The text of the DECISION RECORDS block and the ids it shows in full:
    the records in force, newest first, whole while they fit in `most`
    characters; past that, only their ids and titles (the reviewer cannot
    find a contradiction of a record it was not shown in full, so those
    ids are not returned)."""
    shown, parts, used = [], [], 0
    rest = []
    for record in in_force(records):
        text = _entry(record)
        if used + len(text) <= most:
            parts.append(text)
            shown.append(record["id"])
            used += len(text)
        else:
            rest.append(f"- {record['id']} — {record['title']}")
    if rest:
        parts.append("Not shown in full (no room):\n" + "\n".join(rest[:200]) + "\n")
    return "\n".join(parts), shown
