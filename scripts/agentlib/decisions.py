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

Standard library only.
"""

from __future__ import annotations

import os
import re

__all__ = ["FOLDER", "FALLBACK_FOLDER", "FOLDERS", "ID_RE", "FILE_RE", "parse", "in_force", "read_files", "read_folder", "prompt_block", "sources_block",
           "MAX_BLOCK_CHARS", "WRITER_BLOCK_CHARS", "applies", "route", "lint", "index_text", "stale"]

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
# The code a record is about (the related change), on a line of its own after the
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
# The writer's block (the related change): the records that apply, whole, in this much;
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
    """Can a path matching the glob `scope` (a lead's scope, the related change) match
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
    written (the related change): `changed_on(path)` is the day (YYYY-MM-DD) the path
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


def _entry(record: dict) -> str:
    return f"## {record['id']} — {record['title']}\nStatus: accepted ({record['who']}, {record['date']})\n{record['body']}\n"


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
    read when it turns out to apply (the related change; an index always loaded beats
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
        text = f"## {record['id']} — {record['title']}\nStatus: accepted ({record['who']}, {record['date']})\n{record['body']}\n"
        if used + len(text) <= most:
            parts.append(text)
            shown.append(record["id"])
            used += len(text)
        else:
            rest.append(f"- {record['id']} — {record['title']}")
    if rest:
        parts.append("Not shown in full (no room):\n" + "\n".join(rest[:200]) + "\n")
    return "\n".join(parts), shown
