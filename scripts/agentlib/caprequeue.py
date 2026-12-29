"""One requeue at the review cap for a ticket with kept work (ticket 2446;
docs/how-it-works.md, "Kept work and the review cap").

At `max_reviews_per_ticket` the tick starts no further attempt: it tries the
size check's narrowing once, then the hand-off ladder moves the ticket on.
A ticket that reaches the cap while its last attempt kept commits that passed
every check still has work worth finishing, so it is requeued, once:

- **its kept work**: the next attempt carries on the latest kept line of the
  label period (`prior`, as any kept work's resume), never one held for its
  scope, past its retention, whose archive was reported gone, or that a
  start since already carried on;
- **every finding**: every finding the kept line records, whatever its state,
  those still open first, so the writer answers what stands and sees what
  it already fixed;
- **a fresh review budget**: the reviews counted toward the cap start again
  from the requeue's line (`budget`), as from a person's
  `agent-reviews-reset:` line;
- **exactly once**: a ticket requeued once is never requeued again, a
  person's or the lead's reset of the review count included (the reset
  gives more reviews, not another requeue); at its second cap it goes on to
  the ladder as before (decision 20261202-210000).

At that second cap (`second`) the ticket gets one card that lists
every finding still unresolved, those of the kept work the requeue
carried, of its send-backs after the requeue and of any work kept since,
each once, and its stopping words are the
review cap's, which the Unstick classes read as `review_cap`: the ticket goes
on up the hand-off ladder (the same writer once more, another model family,
VECTOR, a builder), never to a person and never into another requeue
(VECTOR's narrowing of ticket 2455, 2026-12-15).

The requeue is recorded as one line in the `Reviews` ledger, written by the
bot only (`marker`, `requeues`):

    <!-- agent-cap-requeue repo=<repo> issue=<n> kept=<kept line's run> head=<kept head> -->

This module decides and words it; the planner (a gated path,
`controlpaths.CONTROL_GATED`) wires it into the tick: the narrowed ticket
leaves that part for a person's review. The cap's own count
(`reviewcap.used`) is read, never changed.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from . import markers, reviewcap

__all__ = ["LedgerError", "marker", "requeues", "budget_since", "budget", "findings", "prior", "plan", "unresolved", "second"]

_LINE = re.compile(r"\A<!-- agent-cap-requeue repo=([A-Za-z0-9._-]{1,100}) issue=([0-9]{1,9}) kept=([0-9]{1,15}) head=([0-9a-f]{40}) -->")


class LedgerError(ValueError):
    """A requeue line the bot wrote that cannot be read whole (no time, or
    a time that does not parse): the ticket's requeue history is uncertain,
    so nothing is requeued on it. Also the kept line a requeue carried, not
    found among the kept lines read: its findings cannot be listed, so no
    second-cap card is made on a guess (`unresolved`, `second`)."""


# The finding states a kept line records (markers.kept_entries), still open first.
_ORDER = {"still open": 0, "new": 1, "fixed": 2, "passed": 3}
# A finding's state word at its start, as the reviewer and the kept line write it.
_STATE = re.compile(r"\A\s*\[(still open|new|fixed|passed)\]\s*", re.I)
# The states that say a finding no longer stands.
_RESOLVED = ("fixed", "passed")
# Where a send-back line with no time sorts: before every timed row.
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def marker(repo: str, issue: int, kept: dict) -> str:
    """The Reviews ledger line that records the requeue of repo#issue on
    `kept` (a kept line, markers.kept_entries)."""
    line = f"<!-- agent-cap-requeue repo={repo} issue={int(issue)} kept={int(kept['run'])} head={kept['head']} -->"
    if not _LINE.match(line):
        raise ValueError("bad cap requeue line")
    return line


def requeues(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed requeue line written by `author` (the bot), oldest
    first: {repo, issue, kept, head, at}. Anyone else's is ignored: a line in
    a person's comment never uses up the requeue or resets the budget.
    Raises LedgerError for a bot-written line whose time is missing or does
    not parse: dropping it could requeue the ticket a second time."""
    out = []
    for comment in comments or []:
        if ((comment.get("user") or {}).get("login") or "") != author:
            continue
        found = _LINE.match(str(comment.get("body") or ""))
        if not found:
            continue
        try:
            at = markers.parse_time(comment["created_at"])
        except (KeyError, TypeError, ValueError) as error:
            raise LedgerError(f"a requeue line for {found.group(1)}#{found.group(2)} has no readable time "
                              f"({comment.get('created_at')!r})") from error
        out.append({"repo": found.group(1), "issue": int(found.group(2)), "kept": int(found.group(3)), "head": found.group(4), "at": at})
    out.sort(key=lambda r: r["at"])
    return out


def _mine(lines: list[dict], repo: str, issue: int, since: datetime | None) -> list[dict]:
    return [r for r in lines if r["repo"] == repo and r["issue"] == issue and r.get("at") is not None and (since is None or r["at"] > since)]


def budget_since(lines: list[dict], repo: str, issue: int, reset_at: datetime | None) -> datetime | None:
    """Where repo#issue's review count starts: its requeue after the latest
    reset (a person's or the lead's), else that reset, else None (from the
    first review)."""
    mine = _mine(lines, repo, issue, reset_at)
    return mine[-1]["at"] if mine else reset_at


def budget(entries: list[markers.ReviewEntry], lines: list[dict], repo: str, issue: int, cap: int,
           reset_at: datetime | None = None) -> tuple[int, int]:
    """(the reviews of repo#issue that count toward the cap, from
    `budget_since`; the cap): `reviewcap.used`, with a requeue starting the
    count again."""
    return reviewcap.used(entries, repo, issue, budget_since(lines, repo, issue, reset_at)), int(cap)


def findings(kept: dict) -> list[str]:
    """Every finding the kept line records, as "[state] text": those still
    open first, then the new ones, then what was fixed or passed, each group
    in the kept line's own order. None is dropped."""
    rows = list(enumerate(kept.get("findings") or []))
    rows.sort(key=lambda r: (_ORDER.get(r[1][0], len(_ORDER)), r[0]))
    return [f"[{state}] {text}" for _, (state, text) in rows]


def prior(kept: dict) -> str:
    """The next attempt's `prior` for the kept work, as the planner writes it
    for any resume of kept work (with the writer's session, when kept)."""
    out = f"{kept['run']}.{kept['archive']}.{kept['sha256']}.{kept['head']}.{kept['base']}.{kept['contract']}"
    if kept.get("session"):
        out += f".r{kept['session']['artifact']}.{kept['session']['sha256']}"
    return out


def plan(entries: list[markers.ReviewEntry], kept_lines: list[dict], run_lines: list[dict], lines: list[dict], repo: str, issue: int,
         cap: int, now: datetime, label_at: datetime | None, reset_at: datetime | None = None, mode: str = "new") -> tuple[dict | None, str]:
    """(the requeue of repo#issue, why there is none, or ''). A requeue is
    {repo, issue, kept, resume: {prior}, findings, budget: (0, cap), line,
    words}. None when:

    - the ticket is below its cap (counted as `budget`);
    - it was requeued already, at any time (a reset does not make it
      eligible again): the second cap goes on to the ladder;
    - it has no kept work of `mode` in the label period (from `label_at`),
      or that work is held for its scope, past its retention (a day to
      spare), its archive was reported gone, or a start since carried it on.
    """
    used, cap = budget(entries, lines, repo, issue, cap, reset_at)
    if used < cap:
        return None, f"{reviewcap.words(used, cap)}: below the cap"
    done = _mine(lines, repo, issue, None)
    if done:
        return None, (f"requeued once at its cap already ({markers.iso(done[-1]['at'])}, kept work at {done[-1]['head'][:12]}); "
                      "the second cap goes on to the ladder")
    mine = [k for k in kept_lines if k["repo"] == repo and k["issue"] == issue and k.get("at") is not None
            and (label_at is None or k["at"] >= label_at) and not k.get("subject")]
    if not mine:
        return None, "no kept work in this label period"
    kept = mine[-1]
    if kept.get("scope_hold"):
        return None, "its kept work is held for its scope"
    if (mode == "fix") != (kept["contract"] == "none"):
        return None, "its kept work is of the other mode"
    if now - kept["at"] >= timedelta(days=markers.KEPT_DAYS - 1):
        return None, "its kept work is past its retention"
    ours = [l for l in run_lines if l.get("repo") == repo and l.get("issue") == issue]
    if any(l.get("kind") == "refund" and l.get("gone") == kept["run"] for l in ours):
        return None, "its kept archive is gone"
    later = [l for l in ours if l.get("at") is not None and l["at"] > kept["at"]]
    if len([l for l in later if l["kind"] == "start"]) > len([l for l in later if l["kind"] == "refund"]):
        return None, "its kept work was carried on already"
    found = findings(kept)
    still = sum(1 for f in found if f.startswith(("[still open] ", "[new] ")))
    words = (f"{reviewcap.words(used, cap)}: requeued once with attempt {kept['attempt']}'s kept work at {kept['head'][:12]} and all "
             f"{len(found)} of its findings ({still} still to answer); the review count starts again from here. "
             "At the cap a second time it goes on to the ladder.")
    return {"repo": repo, "issue": int(issue), "kept": kept, "resume": {"prior": prior(kept)}, "findings": found,
            "budget": (0, cap), "line": marker(repo, issue, kept), "words": words}, ""


def unresolved(entries: list[markers.ReviewEntry], kept_lines: list[dict], repo: str, issue: int, since: datetime | None,
               carried: dict | None = None) -> list[str]:
    """Every finding of repo#issue still unresolved after `since` (its
    requeue), as "[state] text", each once (the same text in another state
    word is the same finding; the text itself is matched exactly, case and
    inner whitespace included, so a path that differs only by case or by a
    space is another finding). Read
    from the kept line the requeue carried (`carried`, a requeue line: the
    kept line of its run and head, whenever it was written), every kept line
    after `since` and every send-back after `since`: a send-back with
    no time is left out when `since` is known, as its order cannot be told.
    Each reviewer that asked for changes counts,
    even when another approved the same commit. The rows are taken oldest
    first and a finding's latest state wins, so a finding stands until a
    later row marks it fixed or passed (a later send-back that only leaves
    it out does not close it), one still open on the kept line and fixed in
    a later send-back is closed, and one fixed earlier and open again later
    stands. An approval closes only what it marks. Fixed and passed ones
    are left out; a send-back's finding with no state word stands. Still
    open ones first, then new, each in the order first seen. Raises
    LedgerError when `carried` names kept work whose line is not in
    `kept_lines`: its findings cannot be listed, and a list without them
    is not the card's (control#4633)."""
    rows: list[tuple[datetime, str, str]] = []
    if carried is not None:
        # The requeue carried this kept work with all its findings: what is still open on it stands until a later row closes it.
        base = [k for k in kept_lines if k["repo"] == repo and k["issue"] == issue and k.get("at") is not None and not k.get("subject")
                and k["run"] == carried["kept"] and k["head"] == carried["head"]]
        if not base:
            # Its findings cannot be listed: a card without them would say less stands than does (control#4633).
            raise LedgerError(f"the kept work {repo}#{issue}'s requeue carried (run {carried['kept']}, head {carried['head'][:12]}) "
                              "is not among the kept lines read, so its findings cannot be listed")
        rows += [(base[-1]["at"], state, _text(text)) for state, text in base[-1].get("findings") or []]
    kept = [k for k in kept_lines if k["repo"] == repo and k["issue"] == issue and k.get("at") is not None
            and not k.get("subject") and (since is None or k["at"] > since)]
    # Every kept line since the requeue, oldest first: a finding or a fix recorded only on an earlier one is not lost.
    for line in kept:
        rows += [(line["at"], state, _text(text)) for state, text in line.get("findings") or []]
    for entry in entries:
        if entry.repo != repo or entry.issue != issue or not reviewcap.sent_back(entry):
            continue
        if since is not None and (entry.at is None or entry.at <= since):
            continue
        for reason in entry.reasons:
            text = _text(reason)
            found = _STATE.match(text)
            state, text = (found.group(1).lower(), text[found.end():]) if found else ("still open", text)
            # An approval closes what it names fixed or passed; its other rows neither raise nor reopen a finding.
            if entry.verdict == "approve" and state not in _RESOLVED:
                continue
            # Every send-back since the requeue counts: a finding stands until a later row marks it fixed or passed.
            rows.append((entry.at or _EPOCH, state, text))
    latest: dict[str, tuple[int, str, str]] = {}
    for index, (_, state, text) in enumerate(sorted(rows, key=lambda r: r[0])):
        key = _key(text)
        if key:
            latest[key] = (latest[key][0] if key in latest else index, state, text)
    stand = [row for row in latest.values() if row[1] not in _RESOLVED]
    stand.sort(key=lambda r: (_ORDER.get(r[1], len(_ORDER)), r[0]))
    return [f"[{state}] {text}" for _, state, text in stand]


def _text(text) -> str:
    """A finding's text as it is shown: as written, without the space
    around it."""
    return str(text).strip()


def _key(text) -> str:
    """The key that makes the same finding one, whichever line wrote it: its
    exact text, case and inner whitespace kept (a path may differ by either)."""
    return _text(text)


def second(entries: list[markers.ReviewEntry], kept_lines: list[dict], lines: list[dict], repo: str, issue: int, cap: int,
           reset_at: datetime | None = None) -> dict | None:
    """The card of repo#issue at its review cap a second time, or None.

    Second-cap detection: the ticket was requeued once (a requeue line in
    `lines`, `requeues`) and its review count (`budget`) reached the cap.
    The review count starts at the requeue or at the later reset when one
    applies. `plan` never requeues it again; this is what goes on the ticket
    instead:

    {repo, issue, used, cap, requeued (the requeue line), findings
    (`unresolved` since the requeue), stop, text, klass}. `stop` is the
    stopping words, which unstick.classify reads as `review_cap`, one of the
    ladder's classes (ladder.CLASSES): the planner passes them to its
    ladder step as for any stop, so the ticket climbs the hand-off ladder
    (decision 20261202-210000) and no person is asked. `text` is the whole
    card: the stop, then every unresolved finding, none cut.

    The findings are read from the requeue on, never from a later reset:
    a reset starts the review count again, but a finding recorded between
    the requeue and the reset still stands until it is fixed. Raises
    LedgerError when the kept line the requeue carried is not in
    `kept_lines` (`unresolved`)."""
    done = _mine(lines, repo, issue, None)
    if not done:
        return None
    used, cap = budget(entries, lines, repo, issue, cap, reset_at)
    if used < cap:
        return None
    requeued = done[-1]
    found = unresolved(entries, kept_lines, repo, issue, requeued["at"], requeued)
    # The count starts at the requeue, or at a later reset when one applies (`budget_since`): the stop says which.
    start = budget_since(lines, repo, issue, reset_at)
    since = (f"since its requeue ({markers.iso(requeued['at'])}, kept work at {requeued['head'][:12]})" if start == requeued["at"] else
             f"since the reset of its review count ({markers.iso(start)})")
    # Reaching the cap and going over it read differently; both keep words unstick.classify reads as `review_cap`.
    over = ("which is the cap (`max_reviews_per_ticket` in business.yml)" if used == cap else
            f"which exceeds the cap by {used - cap}: {cap} reviews, the cap (`max_reviews_per_ticket` in business.yml)")
    stop = (f"At the cap a second time: the reviewer has reviewed this ticket {used} times {since}, {over}. "
            f"It was requeued once already ({markers.iso(requeued['at'])}, kept work at "
            f"{requeued['head'][:12]}), so it is not requeued again: it goes on to the hand-off ladder, with the findings below.")
    rows = [f"- {f}" for f in found]
    head = f"Unresolved findings ({len(found)}):" if found else "Unresolved findings: none recorded since the requeue."
    return {"repo": repo, "issue": int(issue), "used": used, "cap": cap, "requeued": requeued, "findings": found, "stop": stop,
            "text": "\n".join([stop, "", head, *rows]), "klass": "review_cap"}
