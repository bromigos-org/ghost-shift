"""Who a published page says wrote it, against who did (docs/schedules.md,
"The guide and blog writers").

A page may say in its frontmatter that the lab's own model wrote it
(`written_by: lab`; `ai` is any other model, `hand` a person). Until
2026-12-26 the ticket's text dictated the value: six articles written by
Claude or GPT said `lab`. The run's own family says it now, never the
ticket: the writer is told the value (`words`), and a change that makes a
page say `lab` when another family wrote any of it is refused (`refusal`).

Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["FIELD", "LAB", "OTHER", "said", "value", "words", "refused", "refusal"]

FIELD = "written_by"
LAB, OTHER = "lab", "ai"
SUFFIXES = (".md", ".mdx")
_HEAD = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", re.S | re.M)
_REFUSED = re.compile(rf"says `{FIELD}: {LAB}`, but not only the lab's own model wrote it")
_LINE = re.compile(r"^written_by:[ \t]*[\"']?([A-Za-z-]{1,40})[\"']?[ \t]*(?:#.*)?\r?$", re.M)


def said(text: str | None) -> str:
    """The page's own `written_by`, from its frontmatter only (an example
    further down says nothing of the page); '' without one."""
    head = _HEAD.match(text or "")
    found = _LINE.findall(head.group(1)) if head else []
    return found[-1].lower() if found else ""


def value(families) -> str:
    """What a page these model families wrote may say: `lab` only when the
    lab's model wrote all of it."""
    return LAB if set(families) == {LAB} else OTHER


def words(ticket: str, families) -> str:
    """The writer's own line, for a ticket that speaks of the field; '' for
    any other."""
    if FIELD not in (ticket or ""):
        return ""
    true = value(families)
    return (f"\nWho wrote it: a page you add says `{FIELD}: {true}`, whatever the ticket says, because "
            + ("the lab's own model writes it.\n" if true == LAB else
               f"not only the lab's own model wrote it (`{LAB}` would be false). If the site's own list of values has no `{OTHER}`, do not write "
               f"`{LAB}` instead: say so in `OUT/blocked.md`.\n"))


def refused(reasons) -> bool:
    """Is this the word of `refusal` about a commit, as the checks' line in
    the Reviews ledger has it? Only a writer can answer it: the same commit is
    refused each time."""
    return any(_REFUSED.search(str(reason)) for reason in reasons or [])


def refusal(pages, families) -> str:
    """`pages` is (path, its text before the change or None, its text after
    or None) of every changed page. Why the change may not be published, or
    ''. A page that said `lab` before keeps it (a small correction does not
    change who wrote it), also under a new name."""
    if value(families) == LAB:
        return ""
    new = [path for path, before, after in pages if said(after) == LAB and said(before) != LAB]
    moved = [path for path, before, after in pages if after is None and said(before) == LAB]
    if len(new) <= len(moved):
        return ""
    return (f"{new[0]} says `{FIELD}: {LAB}`, but not only the lab's own model wrote it: a page names who really wrote it "
            f"(`{FIELD}: {OTHER}` for any other model)")
