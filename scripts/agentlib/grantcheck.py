"""The old grants, checked once (docs/security.md, "Grants the tick makes",
"Grants from before the move").

A grant (agentlib/grants.py) counts only while nobody ever edited its line.
For a line that is a comment only GitHub knows that, and a run on the lab's
forge has no GitHub to ask. So once the `Grants` ledger is the session
store's alone, the tick at GitHub asks about each grant that was copied from
a comment, and writes the answer into the store as a line of the same ledger:

    <!-- agent-grant-checked comment=ID text=SHA256 edited=no|yes run=ID -->

`text` is the SHA-256 of the grant's line as the store has it, so the answer
is for that text and no other. `edited=yes` too when GitHub's comment is
gone, or is not the store's line any more.

An answer counts only when the store itself holds it: as a comment, whoever
can edit the grant could edit the answer. A grant without one does not count
on the forge, and is given again. Runs at GitHub ask GitHub, as before.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime

from . import grants, ledgerread, ledgersource, ledgerstore, ledgerwrite, markers, starts
from .github import ACTIONS_BOT

__all__ = ["MOST", "line", "checked", "record"]

LEDGER = ledgerstore.BY_TITLE[grants.TITLE]
# The most grants one tick asks about: a call each, and one for every hundred. The next tick goes on.
MOST = 60
_LINE = re.compile(r"\A<!-- agent-grant-checked comment=([1-9][0-9]{0,14}) text=([0-9a-f]{64}) edited=(no|yes) run=([1-9][0-9]{0,14}) -->\Z")


def line(comment: int, text: str, edited: bool, run: int) -> str:
    """The answer for one grant; `text`: its line as the store has it."""
    made = f"<!-- agent-grant-checked comment={int(comment)} text={ledgerstore.digest(text)} edited={'yes' if edited else 'no'} run={int(run)} -->"
    if not _LINE.match(made):
        raise ValueError("not a checked grant's line")
    return made


def _own(comment: dict) -> bool:
    """A line the store itself holds, never a comment's copy."""
    return type(comment.get("id")) is int and comment["id"] >= ledgerread.DIRECT_ID_BASE


def _by_the_engine(comment: dict) -> bool:
    return (comment.get("user") or {}).get("login") == ACTIONS_BOT


def checked(gh, cfg, comments: list, only: set | None = None) -> dict[int, bool]:
    """{a comment's id: whether nobody ever edited it}, from the answers among
    the Grants ledger's `comments`, which a reader has already. False when one
    says it was edited, or is for another text than the ledger's. An id that
    is not there was never checked, or its answer does not hold: one that is
    a comment itself, or that no tick.yml run of the control repository wrote.
    `only`: these comments alone are asked about. Raises GitHubError when such a run cannot be read."""
    texts = {c["id"]: str(c.get("body") or "") for c in comments or () if type(c.get("id")) is int and not _own(c) and (only is None or c["id"] in only)}
    answers = []
    for comment in comments or ():
        found = _LINE.match(str(comment.get("body") or "")) if _own(comment) and _by_the_engine(comment) else None
        if found and int(found.group(1)) in texts:
            try:
                answers.append((int(found.group(1)), found.group(2), found.group(3) == "no", int(found.group(4)), markers.parse_time(comment.get("created_at"))))
            except (TypeError, ValueError):
                continue
    if not answers:
        return {}
    branch, runs, out = starts.own_branch(gh, cfg.org, cfg.control_repo), {}, {}
    for number, text, unedited, run, at in answers:
        if run not in runs:
            runs[run] = gh.workflow_run(cfg.org, cfg.control_repo, run)
        if starts.checked_run(gh, cfg.org, cfg.control_repo, run, runs[run], (starts.TICK,), branch, at=at):
            out[number] = out.get(number, True) and unedited and text == ledgerstore.digest(texts[number])
    return out


def record(gh, cfg, ledgers: dict | None, now: datetime, run: int) -> str:
    """The tick's part, at GitHub: asks about every copied grant that has no
    answer yet, and writes the answers. What it did, in words; '' while there
    is nothing to do. It starts only when nothing can come from GitHub any
    more: the ledger is written to the store alone, and a complete copy made
    after that read every comment's edit time (`ledgerread.settled`). Raises
    GitHubError when GitHub or the store does not answer; what is written by
    then stands, and the next tick does the rest."""
    if (getattr(cfg, "ledger_sources", None) or {}).get(LEDGER) != ledgersource.STORE:
        return ""
    part = (ledgers or {}).get(LEDGER)
    spans = ledgersource.intervals(part, LEDGER) if isinstance(part, dict) else None
    if not spans or ledgersource.current(spans) != ledgersource.STORE:
        return "not begun: the Grants ledger is not the store's alone yet"
    complete = part.get("complete") if isinstance(part.get("complete"), dict) else {}
    try:
        settled = ledgerread.settled(spans, markers.parse_time(complete.get("at")))
    except (TypeError, ValueError):
        settled = False
    if not settled:
        return "not begun: no complete copy was made since the Grants ledger became the store's alone"
    comments, how = ledgerread.comments(gh, cfg, grants.TITLE, now, {LEDGER: part}, months=grants.MONTHS)
    if how.get("source") != "store":
        return f"not begun: the store's copy of the Grants ledger could not be used ({how.get('why_code')})"
    old = {c["id"]: c for c in comments if not _own(c) and grants.lines([c], ACTIONS_BOT)}
    known = checked(gh, cfg, comments)
    left = [number for number in sorted(old) if number not in known]
    if not left:
        return f"all {len(old)} old grants are checked ({sum(not known[n] for n in old)} edited)" if old else ""
    asked, nodes = left[:MOST], {}
    for number in asked:
        theirs = ledgerread.one_comment(gh, cfg, number) or {}
        if theirs.get("node_id") and _by_the_engine(theirs) and all(theirs.get(key) == old[number].get(key) for key in ("id", "body", "created_at")):
            nodes[number] = theirs["node_id"]
    # Asked after the texts were read: an edit in between shows.
    edited = gh.edited_comments(list(nodes.values())) if nodes else set()
    wrong = 0
    for number in asked:
        was = number not in nodes or nodes[number] in edited
        ledgerwrite.append(gh, cfg, grants.TITLE, line(number, old[number]["body"], was, run), grants.BODY, once=f"grant {number} checked by run {run}")
        wrong += was
    return f"{len(asked)} old grants checked now ({wrong} edited), {len(left) - len(asked)} left"
