"""The design judge over a table of screens (docs/schedules.md, "The design
judge's table").

A schedule with `judge: repo:path#Heading` names a Markdown table of screens
(one row per screen, with a `Screen`, a `Verdict (audit)` and a `Pictures`
column), and `renders` the media assets those pictures are. Its model job
asks the engine's design judge (agentlib/visionjudge.py, the same rubric and
the same code-decided verdict as a review) once per row, with that row's
pictures as the "after" and the statements in the job's `## Acceptance`
section, and records the judge's verdict beside the audit's.

Whether the two agree is decided here, by code, never by a model: an audit
verdict of exactly "Keep" (the screen stays as it is) agrees with the
judge's pass; any other ("Keep, rework ...", merge, move, remove, hide,
rename: a change of some kind) agrees with its fail. A verdict the judge
could not give agrees with nothing. Standard library only.
"""
from __future__ import annotations

import re

SCREEN, AUDIT, PICTURES = "screen", "verdict (audit)", "pictures"
MAX_ROWS = 40
MAX_PICTURES = 6
MAX_CELL = 400
_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")


class TableError(ValueError):
    pass


def _cells(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [cell.strip() for cell in body.split("|")]


def rows(text: str) -> list[dict]:
    """The table's rows as {screen, audit, pictures}: the first Markdown table
    in `text` whose header has the three columns (matched without case).
    Raises TableError when there is none, or a row is malformed."""
    lines = text.splitlines()
    for index, line in enumerate(lines[:-1]):
        if "|" not in line or not _SEPARATOR.match(lines[index + 1]):
            continue
        header = [cell.lower() for cell in _cells(line)]
        if not all(name in header for name in (SCREEN, AUDIT, PICTURES)):
            continue
        at = {name: header.index(name) for name in (SCREEN, AUDIT, PICTURES)}
        out = []
        for raw in lines[index + 2:]:
            if "|" not in raw or not raw.strip():
                break
            cells = _cells(raw)
            if len(cells) != len(header):
                raise TableError(f"a row has {len(cells)} cells, the header {len(header)}: {raw[:80]!r}")
            pictures = [p.strip() for p in cells[at[PICTURES]].split(",") if p.strip()]
            if not cells[at[SCREEN]] or not pictures:
                raise TableError(f"a row names no screen or no pictures: {raw[:80]!r}")
            if len(pictures) > MAX_PICTURES:
                raise TableError(f"{cells[at[SCREEN]]}: more than {MAX_PICTURES} pictures")
            out.append({"screen": cells[at[SCREEN]][:MAX_CELL], "audit": cells[at[AUDIT]][:MAX_CELL], "pictures": pictures})
            if len(out) > MAX_ROWS:
                raise TableError(f"more than {MAX_ROWS} rows")
        if not out:
            raise TableError("the table has no rows")
        return out
    raise TableError(f"no table with the columns Screen, Verdict (audit) and Pictures")


def asset_for(name: str, ids: list[str]) -> str | None:
    """The render whose asset id is `name`, else the shortest id that ends in
    `-<name>` (`board` is desktop-board, not desktop-company-board); None
    when there is none, or two of that shortest length."""
    if name in ids:
        return name
    found = sorted((i for i in ids if i.endswith("-" + name)), key=len)
    if not found or (len(found) > 1 and len(found[0]) == len(found[1])):
        return None
    return found[0]


def audit_keeps(audit: str) -> bool:
    """Does the audit keep the screen exactly as it is? Only a verdict of
    "Keep" alone; "Keep, rework ..." or "Keep as People" asks for a change."""
    return re.sub(r"[^a-z]+", " ", audit.lower()).strip() == "keep"


def agrees(audit: str, verdict: str) -> bool | None:
    """True when the judge's verdict agrees with the audit's, False when it
    does not, None when the judge gave none."""
    if verdict not in ("pass", "fail"):
        return None
    return (verdict == "pass") == audit_keeps(audit)


def acceptance(statements: str, audit: str) -> str:
    """What the judge holds the screen to: the job's statements, and the
    audit's verdict as context only (the judge scores the screen as shown)."""
    return (statements.strip() + "\n\nFor context only, an earlier audit's verdict on this screen (judge the screen as shown, "
            "against the statements above): " + audit.strip())


def _cell(text: str, most: int = 200) -> str:
    one = " ".join(str(text or "").split()).replace("|", "/")
    return one if len(one) <= most else one[: most - 1] + "…"


def markdown(results: list[dict], model: str) -> str:
    """The verdict table for the digest, written by code: each screen, the
    audit's verdict, the judge's, whether they agree, and the judge's
    summary; then the screens to file, the ones for the lead, and the ones
    not judged."""
    word = {True: "yes", False: "no", None: "not judged"}
    lines = [f"## The design judge's verdicts ({model or 'no model'})", "",
             "Written by code from the judge's answers; whether the two agree is decided by code: an audit that keeps a screen as it is agrees with a pass, any change with a fail.",
             "", "| Screen | Audit | Judge | Agree | Judge's summary |", "|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {_cell(r['screen'], 60)} | {_cell(r['audit'], 120)} | {r['verdict']} | {word[r['agree']]} | {_cell(r.get('summary') or r.get('note') or '', 200)} |")
    agree = [r["screen"] for r in results if r["agree"] is True]
    differ = [r["screen"] for r in results if r["agree"] is False]
    unjudged = [r["screen"] for r in results if r["agree"] is None]
    lines += ["", f"**Both agree ({len(agree)}): file their tickets.** " + ("; ".join(agree) or "none"),
              "", f"**They disagree ({len(differ)}): for the lead.** " + ("; ".join(differ) or "none"),
              "", f"**Not judged ({len(unjudged)}).** " + ("; ".join(f"{r['screen']} ({_cell(r.get('note') or 'no verdict', 80)})" for r in results if r["agree"] is None) or "none")]
    for r in results:
        points = [p for p in (r.get("points") or []) if isinstance(p, dict)]
        if points:
            lines += ["", f"### {_cell(r['screen'], 60)}: the judge's points"]
            lines += [f"- {p.get('severity', 'should')}: {_cell(p.get('plain', ''), 200)}" + (f" (where: {_cell(p['where'], 60)})" if p.get("where") else "") for p in points[:8]]
    return "\n".join(lines) + "\n"


def record(results: list[dict]) -> list[dict]:
    """The run's record of it (run.json `judged`): names and verdicts only."""
    return [{"screen": _cell(r["screen"], 60), "audit_keeps": audit_keeps(r["audit"]), "verdict": r["verdict"], "agree": r["agree"]} for r in results][:MAX_ROWS]
