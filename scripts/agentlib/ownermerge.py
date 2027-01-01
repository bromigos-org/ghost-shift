"""The owner's question about a change only they may land (docs/how-it-works.md,
"Work that stalls"; the owner's side, 2026-12-25).

A finished change to a file that decides who may approve (agentlib/controlpaths.py
`person_only`) waits for the owner, whatever two reviewers said. Until this
module it went on the coordinator's lane, or on no list at all when a builder
wrote it, so nobody told the owner: 22 such changes landed by hand in 27 hours.

It is a question, never an approval. No answer to it lands anything, and
nothing here is read by what decides a merge: that stays the owner's own
Approve on the pull request on the lab's forge, or their own queueing on GitHub.

One question a day at most, however many changes wait; the rest go in the next
day's. Each change is asked once for each head (its `gate` line in the Stalls
ledger), and the question closes when all its changes are over.

It also tells of a file a person closed for a ticket (`agent-may-not-edit:`)
that the ticket's change turned out to need. VECTOR may not open such a file, so
the change waited with nobody told, and its line said VECTOR would open it. The
question says who closed it, once for each ticket and file, and opens nothing.
"""

from __future__ import annotations

import re

from . import approvals, controlpaths, prompts, trackeritems

__all__ = ["PREFIX", "key_of", "is_question", "reason_paths", "change", "question", "changes_in", "CLOSED", "closed_file", "files_in"]

PREFIX = "ownermerge/"
DECIDES = " decides who may approve"        # how `controlpaths.person_only` says it
CLOSED = "closed it for this ticket"        # how a wait says it, after who did
SUMMARY, SAID, PATHS = 500, 220, 5          # characters of what it changes and of each reviewer's words; files named
ROOM = trackeritems.MAX_TEXT_CHARS - 1500   # the changes' part of the text; the rest is what holds for all of them
_MACHINE = re.compile(r"^- change ([A-Za-z0-9._-]{1,100}) issue ([0-9]{1,9}) pr ([1-9][0-9]{0,8}) head ([0-9a-f]{40})$", re.M)
_FILE = re.compile(r"^- closed file ([A-Za-z0-9._-]{1,100}) issue ([1-9][0-9]{0,8}) pr ([1-9][0-9]{0,8}) path (.{1,300})$", re.M)
_NOISE = re.compile(r"\A(?:#|<!--|---|Co-Authored-By:|(?:closes|fixes|part of|refs?)\b[^.]{0,80}\Z|.{0,4}Generated with )", re.I)


def key_of(day) -> str:
    """The question's key in the tracker: one a day."""
    return f"{PREFIX}{day.isoformat()}"


def is_question(key) -> bool:
    return bool(re.fullmatch(re.escape(PREFIX) + r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", str(key or "")))


def reason_paths(files) -> list:
    """The changed files that decide who may approve; [] when none does."""
    if not files or isinstance(files, (str, bytes)):
        return []
    return [path for path in files if controlpaths.person_only(path).endswith(DECIDES)]


def _summary(body) -> str:
    """What changes and why, in its writer's words: the start of the description, without headings and trailers."""
    text = re.sub(r"<!--.*?-->", " ", str(body or ""), flags=re.S)
    return prompts.one_line(" ".join(line for line in (raw.strip() for raw in text.splitlines()) if line and not _NOISE.match(line)), SUMMARY)


def change(repo: str, issue: int, pull: dict, sha: str, url: str, files, entries, found: approvals.Pair, there: bool) -> dict:
    """One change as the question tells it. `found`: the two approvals of exactly this head (approvals.pair)."""
    said = [prompts.one_line("; ".join(str(r) for r in e.reasons), SAID) for e in entries if e.comment in found.comments and e.reasons]
    return {"repo": repo, "issue": int(issue), "pr": int(pull["number"]), "sha": sha, "url": url, "there": bool(there),
            "title": prompts.one_line(pull.get("title") or f"{repo}#{pull['number']}", 100), "what": _summary(pull.get("body")),
            "files": reason_paths(files), "by": found.words, "said": list(dict.fromkeys(s for s in said if s))}


def closed_file(repo: str, issue: int, pull: dict, url: str, path: str, who: str) -> dict:
    """One file `who` closed for a ticket, as the question tells it. `url`: the ticket's."""
    return {"repo": repo, "issue": int(issue), "pr": int(pull["number"]), "url": url, "path": path, "who": who,
            "title": prompts.one_line(pull.get("title") or f"{repo}#{pull['number']}", 100)}


def _told_file(n: int, c: dict) -> str:
    return "\n".join([
        f"{n}. {c['title']}",
        f"What it waits for: its change needs `{c['path'][:120]}`, and {c['who']} {CLOSED} with a line `agent-may-not-edit: {c['path'][:120]}`. The rest is on "
        f"{c['repo']}#{c['pr']}, and this part is on the ticket as a ready patch.",
        f"Link: {c['url']}",
    ])


def _told(n: int, c: dict) -> str:
    more = len(c["files"]) - PATHS
    return "\n".join([
        f"{n}. {c['title']}",
        f"What changes and why: {c['what'] or 'its description is empty; the link shows the change.'}",
        "What it changes of who may approve: " + ", ".join(f"`{p[:120]}`" for p in c["files"][:PATHS]) + (f" and {more} more" if more > 0 else ""),
        f"What the reviewers said: {c['by']} approved it." + "".join(f" \"{s}\"" for s in c["said"]),
        f"Link: {c['url']} at {c['sha'][:12]}",
    ])


def question(changes: list, files=()) -> tuple[str, str, list]:
    """(title, text, the changes it holds): as many as fit, oldest first; the rest are for the next day's.
    `files`: those a person closed (`closed_file`), after the changes and in the same room."""
    taken, told, size = [], [], 0
    for c in changes:
        part = _told(len(taken) + 1, c)
        if taken and size + len(part) > ROOM:
            break
        taken.append(c)
        told.append(part)
        size += len(part) + 2 + 200          # its line of machine text too
    shut = []
    for c in files:
        part = _told_file(len(taken) + len(shut) + 1, c)
        if (taken or shut) and size + len(part) > ROOM:
            break
        shut.append((c, part))
        size += len(part) + 2 + 400
    if not taken:
        return (*_files_alone(shut), []) if shut else ("", "", [])
    n = len(taken)
    one = n == 1
    steps = []
    if any(c["there"] for c in taken):
        steps.append("on our own Git server, open its link and press Approve on the pull request with your own account")
    if any(not c["there"] for c in taken):
        steps.append("on GitHub, open its link and put it in the merge queue with your own account (the label `merge-queue`)")
    text = "\n\n".join([
        f"Why: {'a finished change touches' if one else f'{n} finished changes touch'} the files that decide who may approve, so only you may land "
        f"{'it' if one else 'them'}. All else is done: every check is green, and reviewers of two companies approved exactly what is there now.",
        *told,
        "\n".join([
            "An answer on this card is not an approval: Accept and Decline only take it off your list, and land or stop nothing.",
            f"To land {'it' if one else 'one'}: " + "; ".join(steps) + ". The merge queue tests it on the newest main and lands it.",
            "What you don't want: close it at its link, or say why there. The same version isn't asked about twice; a new one is.",
            "If accepted: the card leaves your list. Nothing lands by it.",
            "If declined: the card leaves your list. The change stays open at its link.",
            f"Size: one press{'' if one else ' for each'}.",
        ]),
        *(["Also waiting, for a file a person closed:", *(part for _c, part in shut), FILE_STEPS] if shut else []),
        "\n".join(["---", "Machine text (the trail):", *(f"- change {c['repo']} issue {c['issue']} pr {c['pr']} head {c['sha']}" for c in taken), *_file_lines(shut)]),
    ])
    title = f"Only you can land this: {taken[0]['title']}" if one else f"Only you can land these: {n} changes to who may approve"
    return title[:120], text[:trackeritems.MAX_TEXT_CHARS], taken


FILE_STEPS = ("To let a ghost finish it: delete that line on the ticket. The file still merges by its own rules. To land the part yourself: apply the ticket's patch on "
              "the pull request's branch. If you don't want it: close the pull request. It isn't asked about again.")


def _file_lines(shut) -> list:
    return [f"- closed file {c['repo']} issue {c['issue']} pr {c['pr']} path {c['path']}" for c, _part in shut]


def _files_alone(shut) -> tuple[str, str]:
    one = len(shut) == 1
    text = "\n\n".join([
        f"Why: {'a change is' if one else f'{len(shut)} changes are'} done but for a file a person closed for {'its ticket' if one else 'their tickets'}. Nobody else may open it, VECTOR neither.",
        *(part for _c, part in shut),
        "\n".join([FILE_STEPS, "If accepted or declined: the card leaves your list, and no file is opened by it.", f"Size: one line to delete{'' if one else ' for each'}."]),
        "\n".join(["---", "Machine text (the trail):", *_file_lines(shut)]),
    ])
    title = f"{shut[0][0]['who']} closed a file this change needs: {shut[0][0]['title']}" if one else f"{len(shut)} changes wait for a file a person closed"
    return title[:120], text[:trackeritems.MAX_TEXT_CHARS]


def files_in(text) -> list:
    """[(repo, issue, pr, path)] of the closed files a question told of, from its own machine text."""
    _, mark, machine = str(text or "").rpartition("\nMachine text (the trail):\n")
    return [(m[1], int(m[2]), int(m[3]), m[4]) for m in _FILE.finditer(machine)] if mark else []


def changes_in(text) -> list:
    """[(repo, issue, pr, head)] a question holds, from its own machine text (never from a change's words, which stand before it)."""
    _, mark, machine = str(text or "").rpartition("\nMachine text (the trail):\n")
    return [(m[1], int(m[2]), int(m[3]), m[4]) for m in _MACHINE.finditer(machine)] if mark else []
