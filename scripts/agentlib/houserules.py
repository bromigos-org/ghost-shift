"""The house rules, one at a time (decision 20261203-015424;
docs/shift-doctor.md, `house_rules`).

Every run loads the same brief (prompts/house-rules.md), so whether it was
loaded says nothing. Each rule in it has a stable id, an anchor on its
bullet (`<a id="stand-ins"></a>`), and a comment line before it naming its
area (`all` jobs, or `code`: jobs that write code) and the finding headings
it covers (`*` at the end: any heading that starts so). Over DAYS the shift
doctor counts, per rule, the review findings that cite it (a heading it
covers, or the rule's id named in the finding as `house rule <id>`), and how
often the runs in its area passed their first review; it files one ticket
for the rules no finding cited (trim or merge) and one for the rules cited
OFTEN times or more (strengthen, or make a check). The anchors and comments
never reach a prompt (`prompt_text`). Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["parse", "prompt_text", "matches", "record", "DAYS", "OFTEN"]

DAYS = 30
OFTEN = 10
_META = re.compile(r"^<!-- rule: ([a-z][a-z0-9-]{1,40}) \| area: (all|code) \| findings: (.{0,600}) -->$")
_BULLET = re.compile(r'^- <a id="([a-z][a-z0-9-]{1,40})"></a>\*\*(.+?)\*\*')
_ANCHOR = re.compile(r'<a id="[a-z][a-z0-9-]{1,40}"></a>')


def parse(text: str) -> list[dict]:
    """[{id, title, area, findings}] in file order: each comment line and the
    bullet right after it, whose anchor names the same id."""
    lines = str(text or "").split("\n")
    out = []
    for n, line in enumerate(lines[:-1]):
        meta = _META.match(line)
        bullet = _BULLET.match(lines[n + 1]) if meta else None
        if meta and bullet and bullet.group(1) == meta.group(1):
            findings = [f.strip() for f in meta.group(3).split(";") if f.strip()]
            out.append({"id": meta.group(1), "title": bullet.group(2).rstrip("."), "area": meta.group(2), "findings": findings})
    return out


def prompt_text(text: str) -> str:
    """The rules as a prompt carries them: no comment lines, no anchors."""
    return "\n".join(_ANCHOR.sub("", line) for line in str(text or "").split("\n") if not _META.match(line))


def matches(rule: dict, heading: str, reason: str = "") -> bool:
    """Does a finding (its heading, its whole reason) cite or match the rule?"""
    for pattern in rule["findings"]:
        if pattern.endswith("*") and heading.lower().startswith(pattern[:-1].lower()) or heading.lower() == pattern.lower():
            return True
    return f"house rule {rule['id']}" in str(reason or "").lower() or f"house rule `{rule['id']}`" in str(reason or "").lower()


def record(rules: list[dict], verdicts: list[dict]) -> list[dict]:
    """Each rule's record over `verdicts` [{repo, issue, first (the ticket's
    first gate verdict), approved (it approved plainly), reasons: [(heading,
    reason)]}]: {id, title, area, cited, tickets, runs, first_pass}. `runs`
    and `first_pass` count first verdicts: every one for an `all` rule and a
    `code` rule alike (every reviewed run wrote code)."""
    firsts = [v for v in verdicts if v.get("first")]
    out = []
    for rule in rules:
        cited, tickets = 0, set()
        for verdict in verdicts:
            hits = sum(1 for heading, reason in verdict.get("reasons") or [] if matches(rule, heading, reason))
            if hits:
                cited += hits
                tickets.add(f"{verdict.get('repo')}#{verdict.get('issue')}")
        out.append({"id": rule["id"], "title": rule["title"], "area": rule["area"], "cited": cited, "tickets": len(tickets),
                    "runs": len(firsts), "first_pass": sum(1 for v in firsts if v.get("approved"))})
    return out
