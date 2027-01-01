"""The lead's standing job on the backlog (docs/lead.md, "Grooming the
backlog"): open tracker items that wait for nobody's decision feed the
ghosts without a person marking each one, done items close with their
evidence, and work that stopped without a word goes back to the queue.

Every decision here is code, from what the tracker and GitHub say; nothing
a model writes decides one. The planner (`Planner.groom`) reads the backlog
the broker lists with the ready items (`backlog` in each project of its
items document: every open item's state, labels, assignees and priority,
the text of a few candidates, and the asks on items in progress) and asks
this module about each item:

  * `waiting(row)` / `reasons(...)`: why it is not decision-ready, in fixed
    words (REASON_WORDS), or nothing. A decision-ready item is promoted: the
    tick files its GitHub issue and starts it through the same path a
    member's `ghost-ready` takes (repository checks, caps, the size check at
    its first start, every check, the reviewer and the merge rules);
  * `guess_repo(...)`: its repository from its own text, when it says
    exactly one that ghosts work in; the lead labels it `repo:<name>`, or
    asks once when the text names none or several;
  * `done_by(...)`: a merged pull request that says it finishes the item
    ("Closes ACME-12"); the item is closed with that evidence;
  * `stale_step(...)`: an item In Progress with no session, no pull request
    and no change for `stale_days`: asked about once, then returned to the
    queue.

Decision-ready means, all of: it waits for nobody (open, not started, no
lane but `queued`, no one assigned but the shared ghosts account, not the
system's own proposal, which has its own path); its repository is known,
private, one ghosts work in and not one policy.yml always asks about; it
passes the ticket standard (docs/ticket-style.md) and says when it is done;
it is not the owner's or the coordinator's (no kind of theirs, nothing about
money, secrets, legal terms, purchases or outward sends, not marked "not a
ghost ticket"); everyone who wrote its text is a workspace member; it waits
on no open item ("depends on ACME-3"); a ghost can finish it in its
repository: its text does not say it is a builder's (`builder_why`), and its
"Done when" runs no command another repository owns (`other_repo_commands`;
one whose script is here is filed with the script, `rewrite_commands`).

Best first in the one order of agentlib/workorder.py, which the start line
shares; `order_key` and `goal_rank` are the order of before 2026-12-17
(business.yml `work_order: before`).

Standard library only.
"""

from __future__ import annotations

import functools
import html
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import clitools, controlpaths, ghosts, guardwords, protected, task as tasks, ticketstyle, trackeritems, triage

__all__ = ["CYCLE_RANK", "builder_handoff", "module_for", "blockers", "words_entry", "done_shape", "fleet_work", "draft_comment", "draft_lines", "BUILDERS_KINDS", "RepositoryRoles", "builders", "builders_kind", "private_subject", "done_line", "paths_named", "REASON_WORDS", "SYSTEM_LANES", "parse_text", "waiting", "reasons", "guess_repo", "claims", "parts", "done_by", "in_review_by", "part_by", "stale_step", "moment", "order_key", "waited_on",
           "summary", "waits_on", "goal_vocabulary", "goal_rank", "acceptance", "other_repo_commands", "other_repo_words", "rewrite_commands", "wiring_item", "wiring_key", "builder_why", "file_wait", "owners_step", "back_order", "held_lines", "FILE_WAITS", "WAITS_KINDS", "report_line", "pipeline_heads", "owner_asked", "SEAT_KEY", "restructure", "plane_line", "WHO", "SHORT", "words_line", "WORDS_RULES", "decision_why", "public_body", "private_marks", "sized", "card_words"]

_HEADINGS = {
    "what this is": "what", "why it matters": "why", "if you accept": "if_accepted", "if we do it": "if_accepted",
    "if you decline": "if_declined", "if we skip it": "if_declined", "size and risk": "risk",
    "details for whoever does the work": "details", "who raised it": "who", "where this came from": "origin",
}
_REF = re.compile(r"\b[A-Z][A-Z0-9]{1,11}-[1-9][0-9]{0,8}\b")
_DEPENDS = re.compile(r"\b(?:depends on|blocked by|waits? (?:on|for)|needs? .{0,20}?first)\b[^.\n]{0,120}", re.I)
_REPOSITORY = re.compile(r"\bRepository:\s*`?([A-Za-z0-9._-]{0,99}[A-Za-z0-9_-])`?", re.I)
# The other ways people write it, which until 2026-12-23 nothing read (ticket 345, 509, 734): "Repository. example-co/app (desktop)",
# "repo: example-co/app", "Repos: app (the screen), site (the form)". Each name may have its owner before it and a remark
# in brackets after it; the list ends at the first word that is no repository of ours (`declared_repos`).
# A full stop counts only at a line's or an entry's start: "in one repo. Agents then ..." names none.
_REPOS_LINE = re.compile(r"(?:\b(?:repositor(?:y|ies)|repos?)[ \t]*:|(?:^|\u00b7)[ \t]*(?:repositor(?:y|ies)|repos?)\.)[ \t]*(?=[`A-Za-z0-9])", re.I | re.M)
_REPOS_NAME = re.compile(r"`?(?:[A-Za-z0-9._-]+/)?([A-Za-z0-9._-]*[A-Za-z0-9_-])`?(?:\s*\([^()\n]{0,300}\))?(\s*(?:,\s*and\b|,|\band\b|&|\+)\s*)?")
# Where a part's own text ends and the ticket it is a part of begins, word for word (splitparts.items): what the checks
# below read of a part ("Done when", "Not yet", a command another repository owns) is the part's alone.
WHOLE = "The whole ticket, as filed"
LEFT = "Asked for too, and in no part yet"            # the same, for words of the ticket the lead found no part covers
_KIND = re.compile(r"\bKind:\s*([a-z][a-z0-9-]{0,30})\b")
_DONE = re.compile(r"\bdone when\b", re.I)
_NOT_GHOST = re.compile(r"\bnot a ghost ticket\b", re.I)
# Its own text says it cannot start yet ("Who can start it: Not yet: it
# follows ..."): never promoted (decided 2026-12-01, after a world's scene was
# promoted before its concept board was chosen). The tracker's stock "Who can
# start it: No. ... it waits to be planned" is grooming's own job, not this.
_NOT_YET = re.compile(r"\bwho can start it\s*[:.\u2014-]\s*not yet\b", re.I)
# Art made on the lab's own models (a world's lab-only assets): no ghost run
# reaches the lab's GPUs, so it waits on the lab, never a ghost.
_LAB_ART = re.compile(r"\blab_only\s*=\s*true\b|\bmade on the lab only\b|\bpainted on the lab(?:'s own)?(?: image)? models\b"
                      r"|\b(?:on|through) the lab's comfyui\b", re.I)


def _names_a_lab(text: str, lab_repos, prefix: str = "") -> bool:
    """Does the text name one of the business's lab repositories (its doctor
    schedules' `lab_repo`; `comfyui:<name>` with that prefix)? None is
    named by default: the engine knows no lab by name."""
    return any(re.search(rf"\b{re.escape(prefix)}{re.escape(name)}\b", text, re.I) for name in lab_repos if name)


# ... and only when art is the item's subject (its title says so):
# a feature that says in passing "emoji and art are made on the lab only" is
# code a ghost writes (1 Dec 2026).
_ART_SUBJECT = re.compile(r"\b(?:paint(?:s|ed|ing)?|concept boards?|scenes?|creatures?|art|stills?|loops?|holograms?|portraits?|emblems?)\b", re.I)
_SIGN_IN = re.compile(r"\b(?:sign[- ]?ins?|log[- ]?ins?|passwords?|2fa|two-factor|oauth (?:app|client)|kill switch)\b", re.I)
PRIORITY = {"urgent": 0, "high": 1, "medium": 2, "low": 3, "none": 4}
# Lanes the system's triage gives (docs/lead.md, "Triage"): each waits on
# someone; `queued` waits for nobody, and is what grooming gives an item it
# would promote but its caps are full ("next").
SYSTEM_LANES = ("for:lead", "for:coordinator", "needs-owner", "moved")
# Merged pull requests that say they finish an item.
_CLOSES = r"(?:(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|finish(?:e[sd])?|done)\b:?|plane:)\s+(?:plane\s+|linear\s+)?"
_IDENT = r"[A-Z][A-Z0-9]{0,11}"
STALE_SLACK = timedelta(hours=1)

# What each reason says, for the tick's count and every screen (plain words).
REASON_WORDS = {
    "system": "is the system's own proposal (it follows its own path)",
    "system-guard": "is the system's own proposal about a founder's matter or the engine's own guards (a builder's or a person's)",
    "system-cap": "is an accepted proposal of the system's own, and the day's allowance for those is used",
    "lane": "waits on the lead or the owner",
    "alarm-unknown": "is an alert's fix the bus cannot yet say fires (its broker just started and has not read what fires): the next tick decides",
    "alarm-tried": "is an alert's fix that was tried as often as a ticket is, and its alert fires again: the lead says what is next",
    "not-now": "a person marked it \"not now\"",
    "assigned": "someone has it (a person, the lead or a named ghost)",
    "idle-ghost": "still names a ghost that no longer works on it (no run, no open copy, no pull request)",
    "started": "is in progress already",
    "moved": "its GitHub copy was closed as moved: it waits for the items its work moved to, and closes when they are closed",
    "copy-closed": "its GitHub copy was closed without a merge, and it went back to the backlog: on the lead's list",
    "no-text": "its text was not read this tick",
    # The broker read its text but not what blocks it in the tracker (its `blockers_read`): never promoted on a guess that
    # nothing does; the next tick reads them first.
    "blockers-unread": "what blocks it in the tracker was not read this tick",
    "no-repo": "does not say which repository",
    "repo-ambiguous": "names more than one repository",
    "repo-not-ghosts": "its repository is not one ghosts work in",
    "repo-public": "its repository is public, and an item's text is the company's own words",
    "repo-always-ask": "its repository is one the lead always asks about",
    "style": "falls short of the ticket standard",
    "no-done": "does not say when it is done",
    "owner": "is the owner's to decide",
    "yes-first": "is a kind of work policy.yml never starts by itself (a release, a migration): the lead or a person says yes first",
    "not-ghost": "says it is not a ghost ticket",
    "waits-on": "waits on something its waits-on lines name that does not hold yet",
    "permission": "names a workflow file, which needs a GitHub permission the ghosts' app doesn't have",
    "closed-file": "names a file only a person opens to a ghost (it goes by itself once a line of theirs does)",
    "handoff-over": "is a hand-off whose ticket is closed, so it closes too",
    "open-parts": "has open sub-items (its parts are done first)",
    "pipeline": "waits for an earlier item of its project, which is worked in order (the lowest-numbered open item first)",
    "parts-wait": "names no repository, or several, and the lead is asked to name it or split it, one part per repository",
    "split": "was split into parts, one per repository (its parts are filed)",
    "writers": "was written or edited by someone who is not a workspace member",
    "depends": "waits on another open item",
    "too-long": "its text is longer than a ghost's ticket may be",
    "done": "a merged pull request already finishes it",
    "done-unlisted": "was not in the listed backlog, and a merged pull request finishes it (closed by its reference)",
    "review": "has an open pull request that says it finishes it (In Review)",
    "part": "has a pull request that does a part of it (In Progress)",
    "public-private-term": "its repository is public, and its text holds something private",
    "waits-for-room": "is decision-ready and waits for a free place (next)",
    "repo-full": "is decision-ready, and its repository has as many ready tickets as may wait at once, held by something other than a free place",
    "private-subject": "its subject is itself private, so it never goes to a public repository",
    "private-reading": "its repository is public, and the run that filed it had read the lab or the company's records",
    "not-yet": "its own text says it cannot start yet (\"Who can start it: Not yet\")",
    "public-words": "its result is a promise, a price or legal words on a public page, which the lead reads first (the owner, where it is not sure)",
    "lab-art": "it is art made on the lab's own models, which no ghost run can reach: it waits on the lab",
    "fill-cap": "is the system's own proposal the lead would promote while writers stand free, and this tick's free places are filled",
    "public-proposed": "its public issue is drafted and waits for the coordinator's read (public_mode: propose)",
    "other-repo": "its \"Done when\" runs another repository's command, which no ghost here can change or run (sent back to its filer)",
    "builder": "its own text says no ghost can take it: the lead reads whether that still holds",
}


def _plain(text: str) -> str:
    text = re.sub(r"<(?:br|/p|/h[1-6]|/li|/div)\s*/?>", "\n", str(text or ""), flags=re.I)
    text = re.sub(r"<h[1-6][^>]*>", "\n## ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return "\n".join(" ".join(line.split()) for line in html.unescape(text).split("\n"))


def parse_text(title: str, text: str, lab_repos: tuple[str, ...] = ()) -> dict:
    """An item's ticket, read back from its text (HTML, or plain with `## `
    or `**Heading.**` headings): the person-facing sections by their
    headings (docs/ticket-style.md), the worker's details, and what they
    say: the repository (`Repository:`), the kind (`Kind:`), whether it says
    when it is done, the items it waits on, whether it says it is not a
    ghost ticket. A field it lacks is ''. `lab_repos`: the business's lab
    repositories (its doctor schedules' `lab_repo`), for `comfyui:<name>`."""
    plain = _plain(text).replace("**", "")
    fields: dict = {"title": " ".join(str(title or "").split())}
    current = None
    for line in plain.split("\n"):
        stripped = line.strip()
        heading = stripped.lstrip("#").strip().rstrip(".:").lower() if stripped.startswith("#") else ""
        inline = re.match(r"^([A-Za-z' ]{4,40})[.:]\s+(.*)$", stripped)
        if heading in _HEADINGS:
            current = _HEADINGS[heading]
            continue
        if inline and inline.group(1).lower() in _HEADINGS:
            current, stripped = _HEADINGS[inline.group(1).lower()], inline.group(2)
        elif stripped.rstrip(".:").lower() in _HEADINGS:
            current, stripped = _HEADINGS[stripped.rstrip(".:").lower()], ""
        if current and stripped:
            fields[current] = (fields.get(current, "") + " " + stripped).strip()
    details = fields.get("details", "") or plain
    repository, kind = _REPOSITORY.search(details), _KIND.search(details)
    own = own_part(plain)
    depends = [ref for match in _DEPENDS.finditer(own) for ref in _REF.findall(match.group(0))]
    fields.update(repository=repository.group(1) if repository else "", kind=kind.group(1) if kind else "", done=bool(_DONE.search(own)),
                  depends=sorted(set(depends)), not_ghost=bool(_NOT_GHOST.search(own)),
                  not_yet=bool(_NOT_YET.search(own)),
                  lab_art=bool(_LAB_ART.search(own) or _names_a_lab(own, lab_repos, "comfyui:")) and bool(_ART_SUBJECT.search(fields.get("title") or "")),
                  plain=plain)
    return fields


# Why a file is not open to ghosts, as the engine itself writes it on a builder's hand-off (preflight.guarded today;
# the first is how those filed before 2026-12-22 say it). Whole and word for word: other words in their place are the item's.
_HANDOFF_WHY = re.compile("|".join(re.escape(words).replace(r"\ ", r"\s+") for words in (
    "it is on the control repository's closed list (a workflow, a file that instructs agents, or code that handles a credential), which no line opens",
    "it is a workflow file, and no ghost run ever changes one (they hold the repository's credentials)",
    "it is in a folder workflows live in, which no line opens (they hold the repository's credentials)",
    "it is a closed engine file (it decides who may approve, handles a credential or scores the work)")))


# And which file it was, in the engine's sentence at the start of the card.
_HANDOFF_NAMES = re.compile(r"\A\s*[A-Za-z0-9._-]+#[0-9]+ needs [\w./-]+(?:, [\w./-]+)* changed, and (?:no ghost may change it|a ghost cannot open it|its run could not)")


def handoff_ask(text: str) -> str:
    """A builder's hand-off without the engine's own words on why its file
    was closed: "code that handles a credential" held 25 of the 38 the lead
    had accepted by 2026-12-23, each as if it were about a secret. Nor the
    file's name there: what the ticket would change in it is said below, or
    by the ticket it was handed off from. The rest,
    a ready patch's description with it, is `system_guard`'s to read."""
    return _HANDOFF_NAMES.sub("", _HANDOFF_WHY.sub("", str(text or "")))


# What VECTOR's narrowing writes below a ticket whose words quote another's "Done when": that ticket has none of its own.
_NOT_ITS_DONE = re.compile(r'\s*That "Done when" is the narrowed ticket\'s, not this item\'s\.')


def handoff_fields(card: dict, first: str, lab_repos: tuple[str, ...] = ()) -> dict:
    """A builder's hand-off read with `first`, the text of the ticket it was
    handed off from: that ticket says what is asked, and its own "Done when"
    is taken word for word, a line written for the card giving way to it. The
    card alone says which file it was and holds the ready patch: until
    2026-12-23 the lead was asked to write its "Done when" from the title.
    `filed` is both texts as they stand, for the ticket (`restructure`)."""
    first = _NOT_ITS_DONE.sub("", str(first or "").replace("\r\n", "\n")).strip()
    asked = parse_text(card.get("title") or "", first, lab_repos)
    said = str(card.get("plain") or "")
    if asked["done"]:
        said = re.sub(r"(?im)^\s*done when:.*$", "", said)
    return {**card, **{key: asked.get(key, "") for key, _heading in _SECTION_HEADINGS}, "details": asked.get("details", ""),
            "what": _DONE.split(asked.get("what") or "")[0].strip(), "done": asked["done"] or bool(re.search(r"(?im)^\s*done when:", said)),
            **{key: card.get(key) or asked[key] for key in ("repository", "kind", "not_ghost", "not_yet", "lab_art")},
            "depends": sorted({*card.get("depends", ()), *asked["depends"]}), "plain": f"{asked['plain']}\n\n{said}",
            "filed": f"{first}\n\nWhat its hand-off card adds:\n\n{said.strip()}"}


def system_guard(title: str, text: str) -> str:
    """Why the system's own accepted proposal is never promoted by itself,
    or '': a founder's matter (money, a secret, legal terms, an
    outward send, a purchase: triage.reserved; what customers pay or see),
    or a change to a sign-in, to the engine's own guards or to what a ghost
    may do by itself: only a sentence that changes one, never a word that
    names one, and its "Done when" is read for that too. Read in what the
    item asks for: its title, "What this is" and "If you accept" (its own
    text when it has neither), each up to where the system's words about it
    begin, and its "why you" lines (ownerlane.why_lines); not its "Done
    when", its details or how it came to be filed (2026-12-11: 337 of 552
    held items were held only by such words)."""
    fields = parse_text(title, text)
    ask = "\n".join(guardwords.own_words(fields.get(key, "")) for key in ("what", "if_accepted") if fields.get(key)).strip() or guardwords.own_words(text)
    return guardwords.guard(title, ask, text or "", done_line(fields))


def origin_words(key: str | None, names: dict) -> str:
    """Who proposed a system item, from its key: "the retro" for a scheduled
    job's (by the job's name); for a ghost's (`ghost/<run>/<source>/<n>`)
    the ghost of the seat it came from: "Gatekeeper · Grant" from the gate,
    "Reviewer · Ruth" from the second seat, else "Builder · Max". Never "a
    ghost" (docs/ghosts.md)."""
    parts = str(key or "").split("/")
    if parts[0] == "schedule" and len(parts) > 1:
        return f"the {names.get(parts[1]) or parts[1]}" if not str(names.get(parts[1]) or "").lower().startswith("the ") else names[parts[1]]
    if parts[0] == "ghost":
        return ghosts.for_role({"gate": "review.gate", "second": "review.second"}.get(parts[2] if len(parts) > 2 else "", "coder"))
    return "the system"


def builders(row: dict, works=lambda ghost: True) -> bool:
    """Is the item marked as builders' work: assigned to a ghost whose role
    writes no code (the one that runs the shift), and to no person?"""
    assignees = row.get("assignees") or []
    return any(a.get("ghost") and a.get("ghost") != "ghosts" and not works(a["ghost"]) for a in assignees) and all(a.get("bot") for a in assignees)


_HANDOFF_KEY = re.compile(r"builder/.+|unstick/[A-Za-z0-9._-]{1,45}/[1-9][0-9]{0,8}(?:/follow(?:[2-9]|[1-9][0-9]+)?)?")


def builder_handoff(row: dict) -> bool:
    """Is this backlog row a builder's handoff, never a ghost's: a
    `builder/...` key, or one of VECTOR's `unstick/...` items titled
    "Builder: ..." (the work no ghost may do, which it hands to a builder)?
    Its other `unstick/` items are narrower re-files a ghost can do."""
    key = str(row.get("key") or "")
    return key.startswith("builder/") or (bool(_HANDOFF_KEY.fullmatch(key)) and str(row.get("name") or "").startswith("Builder: "))


def waiting(row: dict, works=lambda ghost: True) -> str:
    """Why an item waits for someone, from its row alone ('' when it waits
    for nobody): the system's own proposal, a lane, someone assigned (a
    person, or a ghost that writes code), in progress. One assigned to a
    ghost whose role writes no code (`works` false) waits for nobody here:
    it is builders' work, which `builders_kind` sorts."""
    if row.get("system"):
        return "system"
    if {label.casefold() for label in row.get("labels") or []} & {lane.casefold() for lane in SYSTEM_LANES}:
        return "lane"
    if any(not a.get("bot") or (a.get("ghost") and a.get("ghost") != "ghosts" and works(a["ghost"])) for a in row.get("assignees") or []):
        return "assigned"
    if (row.get("state") or {}).get("group") not in ("backlog", "unstarted"):
        return "started"
    return ""


def _named(pattern: str, name: str) -> bool:
    return re.fullmatch(re.escape(pattern).replace(r"\*", ".*"), name, re.I) is not None


_PATH = re.compile(r"(?<![A-Za-z0-9_./-])((?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8})(?![A-Za-z0-9_/-])")
_REPO_REF = re.compile(r"(?<![A-Za-z0-9_./-])([A-Za-z0-9._-]{1,100})#[1-9][0-9]{0,6}\b")


def paths_named(text: str) -> list:
    """The file paths a text names (`dir/file.ext`), never one under a
    workstation or server directory."""
    return sorted({p for p in _PATH.findall(str(text or "")) if not p.startswith(("/", "mnt/", "home/", "tmp/", "var/", "srv/"))})


def named_repo(fields: dict, names) -> str:
    """The one of `names` the item names outright: its `Repository:` line,
    else the one repository its `name#12` references name; '' otherwise.
    Never a word of its title or text: a phrase ("the agents' event topic")
    does not name a repository."""
    known = {name.casefold(): name for name in names}
    if fields.get("repository"):
        return known.get(fields["repository"].casefold(), "")
    refs = {known[r.casefold()] for r in _REPO_REF.findall(fields.get("plain") or "") if r.casefold() in known}
    return refs.pop() if len(refs) == 1 else ""


def own_part(plain: str) -> str:
    """A text without the ticket's own words a part of it carries (`WHOLE`, `LEFT`)."""
    return str(plain or "").split(WHOLE, 1)[0].split(LEFT, 1)[0]


def declared_repos(text: str, workable) -> list:
    """The repositories of `workable` a text says it is in (`_REPOS_LINE`),
    sorted, each once: "Repos: app (the screen), site (the form)"."""
    names, out = {name.casefold(): name for name in workable}, set()
    for line in _REPOS_LINE.finditer(str(text or "")):
        at = line.end()
        while match := _REPOS_NAME.match(text, at):
            if match.group(1).casefold() not in names:
                break
            out.add(names[match.group(1).casefold()])
            if not match.group(2):
                break
            at = match.end()
    return sorted(out)


def repo_signs(fields: dict, workable, has_path=None) -> list:
    """The repositories an item's words or the code point to, sorted: what
    it says it is in, names as a word, refers to (`app#421`), or has a named
    file in. Signs for the lead's reading (splitparts.entry), never an answer."""
    names, plain = {name.casefold(): name for name in workable}, fields.get("plain") or ""
    words = " ".join((fields.get("title") or "", plain))
    out = set(declared_repos(plain, workable)) | {names[r.casefold()] for r in _REPO_REF.findall(plain) if r.casefold() in names}
    out |= {name for name in workable if re.search(rf"(?<![A-Za-z0-9._-]){re.escape(name)}(?![A-Za-z0-9_-]|\.[A-Za-z0-9])", words)}
    if has_path is not None:
        out |= {name for path in paths_named(plain)[:6] for name in workable if has_path(name, path)}
    return sorted(out)


def guess_repo(fields: dict, workable, has_path=None, repo_words=None) -> tuple[str, str]:
    """(the repository, '') when the item's own words, or the code, settle
    which one ghosts work in it is; else ('', `no-repo` or `repo-ambiguous`).
    In order, the first that names exactly one:

      1. its `Repository:` line, or another line that says which it is in
         (`declared_repos`);
      2. the repositories that hold every file path it names
         (`has_path(repo, path)`, the code itself);
      3. the repositories its title and "What this is" name as words;
      4. the repositories its pull request and issue references name
         (`brodec#421`);
      5. the words each project is known by (`repo_words`: {repo: [word]},
         projects.yml `words`), when one project's words clearly win."""
    names = {name.casefold(): name for name in workable}
    if fields.get("repository"):
        found = names.get(fields["repository"].casefold())
        return (found, "") if found else (fields["repository"], "")
    declared = declared_repos(fields.get("plain") or "", workable)
    if len(declared) == 1:
        return declared[0], ""
    if declared:
        return "", "repo-ambiguous"
    ambiguous = False
    paths = paths_named(fields.get("plain") or "")
    if paths and has_path is not None:
        holding = sorted(name for name in workable if all(has_path(name, path) for path in paths[:6]))
        if len(holding) == 1:
            return holding[0], ""
        ambiguous = ambiguous or len(holding) > 1
    words = " ".join((fields.get("title") or "", fields.get("what") or ""))
    found = sorted({names[key] for key in names if re.search(rf"(?<![A-Za-z0-9._-]){re.escape(key)}(?![A-Za-z0-9_-]|\.[A-Za-z0-9])", words, re.I)})
    if len(found) == 1:
        return found[0], ""
    ambiguous = ambiguous or len(found) > 1
    refs = sorted({names[r.casefold()] for r in _REPO_REF.findall(fields.get("plain") or "") if r.casefold() in names})
    if len(refs) == 1 and not found:
        return refs[0], ""
    if not (ambiguous or found or refs) and repo_words:
        # 5. the words each project is known by (projects.yml `words`: its
        # products and screens): the one whose words its text uses most, by
        # at least two and twice the next (the coordinator, 2026-12-02: the
        # lead settles the repository itself rather than leave 26 items).
        text = " ".join((fields.get("title") or "", fields.get("plain") or "")).casefold()
        hits = {}
        for name, words in repo_words.items():
            if name.casefold() not in names:
                continue
            hits[names[name.casefold()]] = sum(len(re.findall(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", text)) for w in words)
        ranked = sorted(hits.items(), key=lambda kv: -kv[1])
        if ranked and ranked[0][1] >= 2 and (len(ranked) == 1 or ranked[0][1] >= 2 * ranked[1][1]):
            return ranked[0][0], ""
        if ranked and ranked[0][1] >= 2:
            ambiguous = True
    return "", "repo-ambiguous" if ambiguous or found or refs else "no-repo"


# What builders' work is (docs/lead.md, "Grooming the backlog"): the one
# line the coordinator's list shows for each, by kind.
_OWNER_ACT = re.compile(r"\b(?:yours|your own (?:account|phone|watch|hands)|you (?:upload|sign|approve|publish|try|pay|buy)|only you)\b", re.I)
_LAB = re.compile(r"\b(?:the lab(?:'s)?|cluster|nodes?|NAS|GPUs?|vLLM|LiteLLM|Argo|Helm|kubernetes|k8s|DNS|snapshots?|backups?)\b", re.I)
_ENGINE = re.compile(r"\b(?:the engine|the tick|the broker|the (?:session )?store|the planner|ghost engine|fleet engine|the lead service)\b", re.I)
_DESIGN = re.compile(r"^(?:decide|choose|pick|design|paint|write .{0,40} design)\b|\b(?:concept boards?|design language|world design)\b", re.I)
# An item that names no repository but is about the fleet itself (its ghosts,
# sessions, the shift, the lead, the tracker's plumbing): engine or
# cross-repository work, the coordinator's to hand out, never a question.
_FLEET = re.compile(r"\b(?:ghosts?|sessions?|the shift|SHIFT|the lead|sandbox(?:es)?|gateway|the tracker|founders? calls?|meeting briefs?|proof pages?)\b")
BUILDERS_KINDS = {"owner-act": "the owner's own act", "lab": "lab work", "engine": "engine work in a repository ghosts may not touch",
                  "design": "a design decision", "builders": "builders' work", "fleet": "engine or cross-repository work on the fleet itself"}


def fleet_work(fields: dict) -> bool:
    """Does an item that names no repository describe the fleet's own
    workings (`_FLEET`)? Then it is the coordinator's to hand out."""
    return bool(_FLEET.search(" ".join(fields.get(k) or "" for k in ("title", "what"))))


@dataclass(frozen=True, slots=True)
class RepositoryRoles:
    """The business's repositories by role: the engine's own (excluded from
    ghosts, business.yml `exclude_repos`) and its lab's (its doctor
    schedules' `lab_repo`). Nothing names a lab by default."""
    excluded: tuple[str, ...] = ()
    lab: tuple[str, ...] = ()


def builders_kind(fields: dict, repo_name: str, repositories: RepositoryRoles | tuple = RepositoryRoles()) -> str:
    """What a builders' item (or one that says it is not a ghost ticket)
    is, by kind: the owner's own act, lab work, engine work, a design
    decision, or builders' work. `repositories`: RepositoryRoles, or the
    excluded repositories alone."""
    if not isinstance(repositories, RepositoryRoles):
        repositories = RepositoryRoles(excluded=tuple(repositories))
    whole = " ".join(fields.get(k) or "" for k in ("title", "what", "why", "if_accepted"))
    if _OWNER_ACT.search(whole) or triage.reserved(whole):
        return "owner-act"
    if repo_name in repositories.excluded or _ENGINE.search(whole):
        return "engine"
    if repo_name.casefold() in {name.casefold() for name in repositories.lab} or _LAB.search(whole) or _names_a_lab(whole, repositories.lab):
        return "lab"
    if _DESIGN.search(fields.get("title") or "") or _DESIGN.search(fields.get("what") or ""):
        return "design"
    return "builders"


_PRIVATE_SUBJECT = (
    # "family" only of a person: "the Catppuccin family" or "a model from a
    # different family" is not a person's details (eight colour themes and two
    # concept boards waited on the coordinator for it, 1 Dec 2026).
    (re.compile(r"\b(?:home ?town|home address|where (?:he|she|you|the owner) lives?|(?:his|her|their|my|your|our|the owner's|a person's|someone's) "
                r"famil(?:y|ies)|family (?:members?|names?|details|photos?)|phone number|birthday|personal details?)\b", re.I),
     "a person's details"),
    (re.compile(r"\b(?:vulnerabilit(?:y|ies)|exploit|CVE-[0-9]|security (?:finding|hole|issue|bug)|leak(?:s|ed)?|exposed (?:token|key|secret))\b", re.I),
     "a security finding"),
    (re.compile(r"\b(?:the lab(?:'s)? (?:internals?|machines?|nodes?|network|cluster|hosts?|addresses)|NAS|Vault|Headscale|cluster)\b", re.I),
     "the lab's internals"),
)


def private_subject(fields: dict, other_companies=(), lab_repos: tuple[str, ...] = ()) -> str:
    """What makes the item's subject itself private ('' when nothing): a
    person's details, a security finding, the lab's internals (and its
    repositories by name, `lab_repos`), another company. Such an item is
    never filed in a public repository."""
    whole = " ".join(fields.get(k) or "" for k in ("title", "what", "why", "if_accepted", "details"))
    for pattern, what in _PRIVATE_SUBJECT:
        if pattern.search(whole):
            return what
    if _names_a_lab(whole, lab_repos):
        return "the lab's internals"
    if any(re.search(rf"\b{re.escape(name)}\b", whole, re.I) for name in other_companies if name):
        return "another company"
    return ""


def done_line(fields: dict) -> str:
    """The item's "Done when" as written: from those words to the end of
    their sentence or list (at most 600 characters), or ''."""
    plain = own_part(fields.get("plain"))
    match = re.search(r"\bdone when\b:?\s*(.+?)(?:\n\s*\n|(?<=[.!?])\s+(?=[A-Z][a-z]+ [a-z]+:)|$)", plain, re.I | re.S)
    return " ".join(match.group(1).split())[:600] if match else ""


def reasons(fields: dict, row: dict, repo_name: str, repo: dict | None, policy, open_refs: set, max_text: int) -> list[str]:
    """Every reason, in code, an item that waits for nobody is not
    decision-ready ([] when it is). `repo_name`: the repository it goes to
    (its label, the project's default, or `guess_repo`'s), '' for none;
    `repo`: that repository as GitHub lists it among those ghosts work in,
    or None; `open_refs`: the refs of every open item."""
    from . import policy as policies
    out = []
    if not repo_name:
        out.append("no-repo")
    elif repo is None:
        out.append("repo-not-ghosts")
    elif policies.repo_public(repo):
        out.append("repo-public")
    elif policy is not None and any(_named(p, repo_name) for p in policy.exclude_repos):
        out.append("repo-always-ask")
    if fields.get("not_ghost"):
        out.append("not-ghost")
    if fields.get("not_yet"):
        out.append("not-yet")
    if fields.get("lab_art"):
        out.append("lab-art")
    if not fields.get("done"):
        out.append("no-done")
    item = {"kind": fields.get("kind") or "", "repo": repo_name, "paths": [], "title": fields.get("title", ""), "what": fields.get("what", ""),
            "why": fields.get("why", ""), "if_accepted": fields.get("if_accepted", "")}
    # A founders' call's words ("Where this came from") count too: money or a
    # sign-in said on the call keeps the ask the owner's, whatever its title says.
    whole = (fields.get("title", ""), fields.get("what", ""), fields.get("why", ""), fields.get("if_accepted", ""), fields.get("details", ""),
             fields.get("origin", ""))
    if owner_words(fields, policy, whole):
        out.append("owner")
    elif policy is not None and policy.triage is not None:
        if triage._reserved_only(policy, item, triage._owner_why(policy, item)):
            out.append("owner")
        elif triage._coordinator_why(policy, item):
            # A kind, path or repository policy.yml never starts by itself (`triage.roles.coordinator`: a release, a
            # migration). It still never does: the lead's yes, or a person's, starts it (the planner).
            out.append("yes-first")
    if ticketstyle.check({k: fields.get(k, "") for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}):
        out.append("style")
    writers = row.get("written_by")
    if not isinstance(writers, list) or not writers or any(not isinstance(w, dict) or not isinstance(w.get("role"), int) or w["role"] < 15
                                                             for w in writers):
        out.append("writers")
    if any(dep != row.get("ref") and dep in open_refs for dep in fields.get("depends") or []):
        out.append("depends")
    if row.get("truncated") or len(fields.get("plain") or "") > max_text:
        out.append("too-long")
    return out


def owner_words(fields: dict, policy, whole=None) -> bool:
    """Do an item's words make it the owner's? Without policy.yml
    `owner_lane`, any mention of money, a purchase, a secret, legal terms, an
    outward send, a sign-in, a password or the kill switch, as before. With
    it (docs/lead.md, "The owner's lane"), only a "why you" line that names a
    reserved reason (`ownerlane.owners_by_words`): a feature that describes
    its own "Only you" section, a "pages contract", or a reply "through the
    person's own sign-in" is code a ghost writes (three tickets on
    1 Dec 2026), so it goes to the queue, never to the owner."""
    if whole is None:
        whole = tuple(fields.get(k, "") for k in ("title", "what", "why", "if_accepted", "details", "origin"))
    rules = getattr(policy, "owner_lane", None) if policy is not None else None
    if rules is None:
        return bool(triage.reserved(*whole) or _SIGN_IN.search(" ".join(whole)))
    from . import ownerlane
    return bool(ownerlane.owners_by_words(fields.get("plain") or "\n".join(whole), rules.logins, fields.get("kind") or ""))


def claims(title: str, body: str) -> list:
    """The items a pull request says it finishes, in order, each once
    (docs/lead.md, "Grooming the backlog"). A claim is one of:

      * the title's reference in brackets: "... (ACME-12)", several
        "(ACME-12, ACME-14)" or "(ACME-735/742)" (a bare number takes the
        reference before it's identifier);
      * a title that starts with it: "ACME-12: ...";
      * a line of the body (or the title) that says it finishes it: "Closes
        ACME-12", "Fixes", "Resolves", "Finishes", "Done: ACME-12", "Plane:
        ACME-12".

    A mention proves nothing: "see ACME-12", "(ACME-12 follow-up)" and
    "part of ACME-12" claim nothing."""
    return list(_claims(str(title or ""), str(body or "")))


# Grooming asks these of every pull request for every open item, so what one
# pull request says is worked out once (each a pure reading of its title and
# body). Until 2026-12-17 each was read again for each item: with 2,100 items
# and 500 pull requests, over a minute of every tick.
@functools.lru_cache(maxsize=4096)
def _claims(title: str, body: str) -> tuple:
    found: list = []
    for group in re.findall(rf"\(\s*({_IDENT}-[1-9][0-9]{{0,8}}(?:\s*[,/&]\s*(?:{_IDENT}-)?[1-9][0-9]{{0,8}})*)\s*\)", title):
        prefix = group.split("-", 1)[0]
        for part in re.split(r"\s*[,/&]\s*", group):
            if "-" in part:
                prefix = part.split("-", 1)[0]
                found.append(part)
            else:
                found.append(f"{prefix}-{part}")
    start = re.match(rf"\s*({_IDENT}-[1-9][0-9]{{0,8}})\s*:", title)
    if start:
        found.append(start.group(1))
    for line in f"{title}\n{body}".splitlines():
        # At the start of a line only (a list's bullet allowed): a sentence
        # or a table that quotes the form claims nothing.
        match = re.match(r"\s*(?:[-*]\s+)?" + _CLOSES + rf"({_IDENT}-[1-9][0-9]{{0,8}})(?![0-9])", line, re.I)
        if match:
            found.append(match.group(1).upper())
    return tuple(dict.fromkeys(found))


def parts(title: str, body: str) -> list:
    """The items a pull request says it does a part of, and does not
    finish: "(ACME-12, part)", "(ACME-12 part 2)", "(part of ACME-12)" in
    its title, or a line "Part of ACME-12" / "Part of: ACME-12". Such an
    item goes In Progress with the link, never Done."""
    return list(_parts(str(title or ""), str(body or "")))


@functools.lru_cache(maxsize=4096)
def _parts(title: str, body: str) -> tuple:
    found: list = []
    ref = rf"{_IDENT}-[1-9][0-9]{{0,8}}"
    for match in re.finditer(rf"\(\s*(?:({ref})\s*,?\s*part\b[^)]*|part\s+of:?\s+({ref})(?![0-9])[^)]*)\)", title, re.I):
        found.append((match.group(1) or match.group(2)).upper())
    for line in f"{title}\n{body}".splitlines():
        for match in re.finditer(rf"^\s*part\s+of:?\s+({ref})(?![0-9])", line, re.I):
            found.append(match.group(1).upper())
    claimed = set(_claims(title, body))
    return tuple(r for r in dict.fromkeys(found) if r not in claimed)


def done_by(ref: str, created_at: str, pulls: list) -> dict | None:
    """The first merged pull request (oldest merge first) that claims `ref`
    (`claims`: "(ACME-12)" in its title, "Closes ACME-12", ...), merged after
    the item was made; else None. A pull request that only mentions the item
    proves nothing."""
    made = _time(created_at)
    for pull in sorted(pulls, key=lambda p: str(p.get("merged_at") or "")):
        merged = _time(pull.get("merged_at"))
        if merged is None or (made is not None and merged < made):
            continue
        if ref in claims(pull.get("title") or "", pull.get("body") or ""):
            return pull
    return None


def in_review_by(ref: str, pulls: list) -> dict | None:
    """The oldest open pull request that claims `ref`, else None."""
    for pull in sorted(pulls, key=lambda p: (str(p.get("created_at") or ""), p.get("number") or 0)):
        if ref in claims(pull.get("title") or "", pull.get("body") or ""):
            return pull
    return None


def part_by(ref: str, pulls: list) -> dict | None:
    """The newest pull request (open, or merged) that does a part of `ref`
    (`parts`), else None."""
    for pull in sorted(pulls, key=lambda p: (str(p.get("merged_at") or p.get("created_at") or ""), p.get("number") or 0), reverse=True):
        if ref in parts(pull.get("title") or "", pull.get("body") or ""):
            return pull
    return None


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


moment = _time


def stale_step(row: dict, now: datetime, days: int) -> str:
    """For an item In Progress that no ghost's issue follows: `ask` when it
    has had no change for `days` and was not asked about since; `return`
    when it was asked about at least `days` ago and neither changed nor was
    answered since (a person's comment after the ask is an answer); '' for
    nothing to do. Plane counts the ask itself as a change, so a change
    within STALE_SLACK of the ask is the ask."""
    if (row.get("state") or {}).get("group") != "started" or row.get("system"):
        return ""
    updated, asked = _time(row.get("updated_at")), _time(row.get("asked_at"))
    if updated is None:
        return ""
    quiet = timedelta(days=days)
    if asked is None or updated > asked + STALE_SLACK or row.get("answered"):
        return "ask" if now - updated >= quiet and not (asked is not None and row.get("answered") and now - asked < quiet) else ""
    return "return" if now - asked >= quiet else ""


def waited_on(texts: dict) -> dict:
    """{ref: how many other items with text say they wait on it}."""
    out: dict = {}
    for ref, fields in texts.items():
        for dep in fields.get("depends") or []:
            if dep != ref:
                out[dep] = out.get(dep, 0) + 1
    return out


CYCLE_RANK = {"current": 0, "next": 1}

# The item's line of work (ticket 365; tracker.md "Modules"): a `Module:`
# line of its own text, or the one module whose description names its
# repository as `repo:<name>` or `<owner>/<name>`.
_MODULE_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]*)?\**module\**:?\**[ \t]*`?([^`\n]{1,200}?)`?[ \t]*\.?[ \t]*$", re.I | re.M)


def module_for(plain: str, repo: str, modules) -> str:
    """The catalog module an item belongs in, decided by code, or '': the
    module its own `Module:` line names (case ignored); else, by its
    repository, the one module whose description says `repo:<repo>` or
    `<owner>/<repo>`. Never a guess between two."""
    names = {str(m.get("name") or "").casefold(): str(m["name"]) for m in modules or () if isinstance(m, dict) and m.get("name")}
    for said in _MODULE_LINE.findall(str(plain or "")):
        if said.strip().casefold() in names:
            return names[said.strip().casefold()]
    if repo and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo):
        named = re.compile(r"(?:\brepo:|(?<![A-Za-z0-9._/-])[A-Za-z0-9][A-Za-z0-9-]{0,38}/)" + re.escape(repo) + r"(?![A-Za-z0-9_-])", re.I)
        hits = [str(m["name"]) for m in modules or () if isinstance(m, dict) and m.get("name") and named.search(str(m.get("about") or ""))]
        if len(hits) == 1:
            return hits[0]
    return ""


_STOP = frozenset("""a an and the of to in on for by with from is are be it its as at or no not every each one this that what when
who they them their our we us its into than then until once more most only also same own any all new other ghost ghosts week""".split())


def goal_vocabulary(texts) -> tuple:
    """The plain words of the business's goals (north star, objectives,
    standing priorities), lower case, four letters or more, no stop words."""
    words = set()
    for text in texts or ():
        words |= {w for w in re.findall(r"[a-z][a-z0-9-]{3,}", str(text).lower()) if w not in _STOP}
    return tuple(sorted(words))


def goal_rank(fields: dict, vocabulary) -> int:
    """How far a proposal serves the goals: minus the number of goal words
    its title and "Why it matters" use (more first; 0 when none or no goals).
    Code, from the words alone: a model writes none of it."""
    if not vocabulary:
        return 0
    said = set(re.findall(r"[a-z][a-z0-9-]{3,}", f"{fields.get('title') or ''} {fields.get('why') or ''} {fields.get('what') or ''}".lower()))
    return -len(said & set(vocabulary))


def order_key(row: dict, waits: dict) -> tuple:
    """Best first: what other open items wait on (most first: it frees the
    most work), then this week's cycle, then next week's (the weekly plan,
    `cycle` as the broker reads it; control#3632), then what the owner asked
    for (`owner_asked`, the coordinator, 2026-12-02: his asks before the
    system's proposals), then the owner's flag (Plane's priority), then the
    oldest."""
    return (-waits.get(row.get("ref"), 0), CYCLE_RANK.get(str(row.get("cycle") or ""), 2), 0 if row.get("owner_asked") else 1,
            PRIORITY.get(str(row.get("priority") or "none"), 4), str(row.get("created_at") or ""), str(row.get("ref") or ""))


# What the owner asked for, by the item's own words: a quote dated as his
# ("the owner, 2026-12-02"), "the owner's words", or a "Who raised it" that
# names him. The coordinator files his asks this way (docs/ticket-style.md);
# the lead's "file a ticket for X" writes "Asked by the owner: ..." (docs/lead.md, "Tickets").
_OWNER_ASKED = re.compile(r"\bthe owner,?\s+(?:on\s+)?20[0-9]{2}-[0-9]{2}-[0-9]{2}\b|\bthe owner's (?:own )?words\b"
                          r"|\bwho raised it\b.{0,120}?\bthe owner\b|\bthe owner (?:asked|said|wants|wrote)\b|\basked by the owner\b", re.I)


# An item filed with VECTOR's account (broker/seatwrites.py). Builders and the
# coordinator's session write with it too, so its words are nobody's proof.
SEAT_KEY = "seat/"


def owner_asked(text: str) -> bool:
    """Do these words say the owner asked for it (the item's or issue's own)?
    Proof only on a person's own item: for one the system filed, the planner
    asks who sent the request (`asked_by_owner`)."""
    return bool(_OWNER_ASKED.search(str(text or "")))


# The sections the ticket standard asks for, in the order an item shows them.
_SECTION_HEADINGS = (("what", "What this is"), ("why", "Why it matters"), ("if_accepted", "If we do it"), ("if_declined", "If we skip it"),
                     ("risk", "Size and risk"))


_TRAILING = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "is", "it", "of", "on", "or", "so", "the", "to", "while",
             "when", "with", "its", "their", "that", "which", "who", "what"}


# Where a title that is too long may end: before one of these. Never in the middle of what is said ("... and confirm 1.107.0 was").
_CLAUSE_END = re.compile(r"[,;:]? (?=[(–—]|- |(?:and|or|but|while|when|where|because|so|without|with|within|in|on|at|by|for|from|of|to|via|after|before|until|instead|under|as) )|[,;] ")


def _whole(words: str) -> bool:
    """No bracket and no quotation left open."""
    return words.count("(") == words.count(")") and words.count('"') % 2 == 0 and len(re.findall(r"(?<!\w)'", words)) <= len(re.findall(r"'(?!\w)", words))


def _at_a_clause(words: str, most: int) -> str:
    """The longest beginning of `words` that ends where a clause does, or "". A quotation it would cut is closed."""
    ends = [words[:m.start()] for m in _CLAUSE_END.finditer(words) if 30 <= m.start() <= most]
    ends = [end for end in reversed(ends) if end.split()[-1].lower() not in _TRAILING]
    return next((end for end in ends if _whole(end)), "") or next((f'{end}"' for end in ends if len(end) < most and _whole(f'{end}"')), "")


def short_title(title: str) -> str:
    """An item's own title, within the ticket standard's length, in its own
    words: as it is when it fits; else, the first that fits of: its first
    clause (before a comma); its head and the first clause after its colon or
    dash; its head alone: the longest of these, when it has 40 characters or
    more; else its words up to where a clause ends (`_at_a_clause`); else up to
    the limit, less words that cannot end a title.
    The title it was filed under stays in its text ("The item as it was
    filed"). On 2 Dec 2026, 9 of 10 owner's asks the watchdog named had
    titles of 71 to 107 characters, so the lead's structure could never fit
    them and they waited 27 to 50 hours "for the lead"."""
    words = " ".join(str(title or "").split())
    most, least = ticketstyle.MAX_TITLE, ticketstyle.MIN_TITLE
    if len(words) <= most:
        return words
    clauses = [words.split(", ", 1)[0]]
    for mark in (": ", " — ", " - "):
        if mark in words:
            head, tail = words.split(mark, 1)
            clauses += [f"{head}{mark}{tail.split(', ', 1)[0]}", head]
    fits = sorted((c.strip() for c in clauses if least <= len(c.strip()) <= most and _whole(c)), key=len, reverse=True)
    if fits and len(fits[0]) >= 40:
        return fits[0]
    if clause := _at_a_clause(words, most):
        return clause
    cut = words[:most + 1].rsplit(" ", 1)[0].rstrip(" ,;:-—").split(" ")
    while len(cut) > 1 and cut[-1].lower().strip(",;:") in _TRAILING:
        cut.pop()
    cut = " ".join(cut).rstrip(" ,;:-—")
    return cut if len(cut) >= least else (fits[0] if fits else words[:most])


_DETAILS = re.compile(r"(?im)^## +Details for whoever does the work[ \t]*$")


# What was filed before this moment is read by the lead once more before it starts, if it may be over (`read_again_first`).
READ_AGAIN_BEFORE = datetime(2026, 12, 28, 8, tzinfo=timezone.utc)
READ_AGAIN_AGE = timedelta(days=7)


def read_again_first(row: dict, plain: str) -> bool:
    """Does this item keep its title as filed, and with it its place, until
    the lead has read it again? Yes when what it asks for may be done since
    and nothing looks: what a closed ticket left over, and an item more than
    seven days old that no check of the system's filed (no key; a finding's
    check goes on looking). Such items were held by their title alone, and a
    better title is no reason to start one: of 35 left over, ticket 7092 had
    landed (2026-12-27). The label `for:lead` holds none that has the lead's
    yes: it comes off again (planner `triage_told_again`)."""
    made, key = moment(row.get("created_at")), str(row.get("key") or "")
    if made is None or made >= READ_AGAIN_BEFORE:
        return False
    return key.startswith("unstick/") and "Left over from " in (plain or "") or not key and made < READ_AGAIN_BEFORE - READ_AGAIN_AGE


def restructure(fields: dict, repo: str = "", asked_by_owner: bool | None = None, own_title: bool = False) -> dict | None:
    """An item short of the ticket standard, with the structure added and its
    own words kept (the coordinator, 2026-12-02: rewrite into the standard
    instead of leaving it): what it says stays word for word under "What
    this is" (or the section it was under), and only the missing sections
    get the lead's plain fill-in, each saying where it comes from. None when
    there are no words of its own to keep, or the result would still fall
    short. `own_title`: None as well when its title has a file or a code name in
    it, which would have to be said in other words or cut away. {fields: the sections, body: the ticket text}."""
    plain = " ".join(str(fields.get("plain") or "").split())
    # The person-facing part keeps the item's own sentences but those that
    # carry what belongs in the details (a path, a command, an id): they stay
    # word for word under "The item as it was filed". Until 2026-12-16 one
    # path in "What this is" kept an item from the standard for good, its
    # comment asking a filer who never came.
    own = {key: ticketstyle.person_words(" ".join(str(fields.get(key) or "").split())) for key, _ in _SECTION_HEADINGS}
    if len(own["what"]) < 20 and (found := _DETAILS.search(str(fields.get("plain") or ""))):
        # A finding's own words are in its details, below whose it is (ticket 6427: "What this is: For the lead").
        own["what"] = ticketstyle.first_words(fields["plain"][found.end():])
    if len(own["what"]) < 20:
        own["what"] = ticketstyle.person_words(plain[:1500])
    if len(own["what"]) < 20:
        return None
    # The CI doctor's own title ("CI: <workflow> fails on <branch>: ...") starts with a prefix the standard refuses.
    # So does a hand-off's ("Builder: <its ticket's title> (ACME-12)"), which ends in a reference it refuses too: by
    # 2026-12-23 no such card had ever come up to the standard, whatever the lead said to it.
    filed = fields.get("title") or ""
    title = re.sub(r"\ACI: (?=.+ fails on )", "", filed)
    if title.startswith("Builder: "):
        title = re.sub(r"\s*\([A-Z][A-Z0-9]{1,11}-[0-9]+\)\Z", "", title.removeprefix("Builder: "))
    asked = "the owner" if (owner_asked(plain) if asked_by_owner is None else asked_by_owner) else "the person who filed it"
    fill = {
        "why": f"It is what {asked} asked for, in the words above; a ghost doing it as written closes it.",
        "if_accepted": "A ghost does what the words above ask, in one pull request, with the reviewers and the checks as for any change.",
        "if_declined": "It stays undone and keeps its place in the tracker until someone narrows or drops it.",
        "risk": "Not known until a ghost reads the code; the size check splits it first if it is large.",
    }
    out = {key: own[key] or fill.get(key, "") for key, _ in _SECTION_HEADINGS}
    out["title"] = short_title(ticketstyle.bare_title(title))
    if own_title and any(" characters (at most" not in problem for problem in ticketstyle.title_problems(ticketstyle.bare_title(title))):
        return None
    if asked != "the owner" and ticketstyle.title_problems(out["title"]):      # the owner's own words are not turned into others
        out["title"] = short_title(ticketstyle.plain_title(ticketstyle.bare_title(title)))
    if ticketstyle.check({k: out.get(k, "") for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}):
        return None
    added = [heading for key, heading in _SECTION_HEADINGS if not own[key]] + (["a shorter title"] if out["title"] != " ".join(title.split()) else [])
    body = "\n\n".join(f"### {heading}\n\n{out[key]}" for key, heading in _SECTION_HEADINGS)
    body += ("\n\n### Details for whoever does the work\n\n" + (f"Repository: {repo}\n\n" if repo else "")
             + (f"Structure added by the lead ({', '.join(added)}); the item's own words are kept as written.\n\n" if added else "")
             + (f"Its title as filed: {' '.join(filed.split())}\n\n" if out["title"] != " ".join(filed.split()) else "")
             + "The item as it was filed:\n\n" + (fields.get("filed") or plain[:4000]))
    return {"fields": out, "body": body, "added": added, "title": out["title"]}


# The owner's line (`plane_line`): each reason in short words, and who has it.
SHORT = {
    "no-text": ("not read yet", "the next tick"), "blockers-unread": ("its blockers not read yet", "the next tick"), "started": ("in progress", "the ghosts"), "moved": ("moved to other items", "those items"),
    "copy-closed": ("its copy closed without a merge", "the lead"), "system": ("the system's own proposals", "the system"),
    "not-now": ("marked not now", "whoever marked it"),
    "no-repo": ("no repository named", "the lead"), "repo-ambiguous": ("more than one repository", "the lead"),
    "open-parts": ("parents with open sub-items", "their sub-items"), "pipeline": ("behind an earlier item of a project worked in order", "that item"), "parts-wait": ("no repository, or several, waiting for the lead's parts", "the lead"),
    "split": ("split into parts", "their parts"), "style": ("short of the ticket standard", "the lead"),
    "no-done": ("no Done when", "the lead"), "depends": ("waiting on another item", "that item"), "waits-on": ("waiting on a waits-on line", "the line it names"),
    "repo-public": ("in a public repository", "public rules"), "waits-for-room": ("ready, waiting for a place", "a free place"),
    "owner": ("the owner's to decide", "the owner"), "yes-first": ("a kind that needs a yes first", "the lead"),
    "assigned": ("assigned to someone", "whoever has it"), "idle-ghost": ("still named for a ghost that stopped", "the tick, which takes the ghost off"),
    "permission": ("waiting on the GitHub permission for workflow files", "that permission"),
    "closed-file": ("naming a file only a person opens", "their line for it"),
    "other-repo": ("Done when runs another repository's command", "its filer"), "builder": ("said to be no ghost's", "the lead"),
    "repo-full": ("ready, their repository full of tickets that wait for something else", "what those wait for"),
    "fill-cap": ("ready to fill a free writer, this tick's places filled", "the next tick"),
}
WHO = {reason: who for reason, (_words, who) in SHORT.items()}


def pipeline_heads(projects, pipelined) -> dict:
    """{identifier: the lowest number among the project's open items} for
    each project worked in order (`pipelined`, identifiers; business.yml
    `tickets.<tracker>.<projects|teams>.<ID>.pipeline`): its listed backlog
    and its ready items together. The broker lists a backlog oldest first,
    so the lowest open number is listed even when the list is cut. A
    project with no open item listed has no head."""
    out: dict = {}
    for project in projects or []:
        if not isinstance(project, dict) or project.get("identifier") not in pipelined:
            continue
        numbers = [r.get("sequence_id") for r in list(project.get("backlog") or []) + list(project.get("items") or [])
                   if isinstance(r, dict) and isinstance(r.get("sequence_id"), int) and not isinstance(r.get("sequence_id"), bool)]
        if numbers:
            out[project["identifier"]] = min(numbers)
    return out


def plane_line(counts: dict, total: int, promoted: int, lanes: dict | None = None) -> str:
    """The owner's line on the tracker (the coordinator, 2026-12-02): how
    many items, how many promoted this tick, and what the rest wait on with
    who has each, most first. `lanes`: {who: n} splitting the items on a
    lane by whose lane it is."""
    left = {reason: n for reason, n in counts.items() if n}
    parts = []
    for reason, n in sorted(left.items(), key=lambda kv: (-kv[1], kv[0])):
        if reason == "lane" and lanes:
            parts.append(f"{n} on a lane (" + ", ".join(f"{m} {who}'s" for who, m in sorted(lanes.items(), key=lambda kv: -kv[1]) if m) + ")")
        elif reason in SHORT:
            parts.append(f"{n} {SHORT[reason][0]} ({SHORT[reason][1]})")
        else:
            parts.append(f"{n} {REASON_WORDS.get(reason, reason).removeprefix('is ')}")
    return f"Plane: {total} open item(s); {promoted} promoted this tick" + ("; waiting: " + "; ".join(parts) if parts else "") + "."


def blockers(row: dict) -> list:
    """The open items a backlog row is blocked by in the tracker's own
    relations (the broker's `blocked_by`: numbers in the row's project),
    as refs; [] when the broker did not read them."""
    return [f"{row.get('project')}-{n}" for n in row.get("blocked_by") or [] if isinstance(n, int) and not isinstance(n, bool)]


def summary(counts: dict, total: int, promoted: int, none_why: str = "") -> str:
    """The tick's line on the backlog: how many open items, how many
    promoted (with `none_why`, why none was), and how many wait, by
    reason, most first."""
    parts = [f"{n} {REASON_WORDS.get(reason, reason)}" for reason, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if n]
    return (f"Backlog: {total} open item(s); {promoted} promoted this tick" + (f" ({none_why})" if none_why else "") + (". Not promoted: " + "; ".join(parts) if parts else "") + ".")


# What a ticket waits on (docs/lead.md, "What a ticket waits on"): one line
# each, at the bottom of its text, in a form code checks every tick (the card
# keeper re-readies the ticket when every line holds; Planner.waits_met):
#   waits-on: pr <repo>#<n> merged
#   waits-on: verified <repo>#<n>         merged, and the lab verified it after Argo CD synced it (`lab/verify`)
#   waits-on: issue <repo>#<n> closed     closed as completed (a part before it, filed as an issue)
#   waits-on: pin <chart> at-or-after [<repo>@]<sha>
#   waits-on: date <YYYY-MM-DD>
#   waits-on: ticket <PROJ-n> done
#   waits-on: owner-step <name>          (a person clears it: never by code)
#   waits-on: coordinator <name>         (the coordinator's own access: never by code)
_WAITS = re.compile(r"\bwaits-on:\s*(pr\s+[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}\s+merged|verified\s+[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}\b|issue\s+[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}\s+closed"
                    r"|pin\s+[A-Za-z0-9._-]{1,60}\s+at-or-after\s+(?:[A-Za-z0-9._-]{1,100}@)?[0-9a-f]{7,40}"
                    r"|date\s+[0-9]{4}-[0-9]{2}-[0-9]{2}|ticket\s+[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}\s+done"
                    r"|owner-step\s+[A-Za-z0-9._-]{1,60}|coordinator\s+[A-Za-z0-9._-]{1,60})", re.I)
WAITS_KINDS = ("pr", "verified", "issue", "pin", "date", "ticket", "owner-step", "coordinator")
PERSON_WAITS = ("owner-step", "coordinator")      # ... the ones only a person clears: code checks the rest


def waits_on(plain: str) -> list[dict]:
    """Every `waits-on:` line of a ticket's text, parsed: {kind, ...,
    line}; a line in no known form is not a line (it never holds a ticket
    on anyone's lane by itself)."""
    out = []
    for match in _WAITS.finditer(str(plain or "")):
        words = match.group(1).split()
        kind = words[0].lower()
        entry = {"kind": kind, "line": " ".join(words)}
        if kind in ("pr", "issue", "verified"):
            entry["repo"], number = words[1].split("#")
            entry["number"] = int(number)
        elif kind == "pin":
            entry["chart"] = words[1]
            repo, _, sha = words[3].rpartition("@")
            entry["repo"], entry["sha"] = repo, sha.lower()
        elif kind == "date":
            entry["date"] = words[1]
        elif kind == "ticket":
            entry["ref"] = words[1].upper()
        else:
            entry["name"] = words[1]
        if entry not in out:
            out.append(entry)
    return out


def report_line(counts: dict, total: int, read: int, promoted: int, moved: int, asked: int, none_why: str = "") -> str:
    """The tick's log line on what the grooming did (scripts/plan.py prints
    it every run): looked at, promoted, moved, asked, and left, by reason,
    most first; with `none_why`, why nothing decision-ready was promoted."""
    left = {reason: n for reason, n in counts.items() if n}
    parts = [f"{n} {REASON_WORDS.get(reason, reason)}" for reason, n in sorted(left.items(), key=lambda kv: (-kv[1], kv[0]))]
    return (f"Grooming: looked at {total} open item(s) ({read} with their text read this tick); promoted {promoted}"
            + (f" ({none_why})" if none_why else "") + f"; moved {moved} "
            f"(a lane, closed or returned); asked about {asked}; left {sum(left.values())}" + (": " + "; ".join(parts) if parts else "") + ".")


WORDS_RULES = {"words.added": "added", "words.refused": "refused", "words.gone": "for an item no longer open",
               "words.has-one": "for an item that has one already", "words.duplicate": "sent twice for one item"}


def words_line(counts: dict, waits: dict, named: dict | None = None) -> str:
    """The tick's log line on the lead's "Done when" lines: how many were
    decided, by outcome, with the items (`named`: {rule: [ref, or "ref: why"
    for a refused one]}), and how many wait, by why ({why: n})."""
    named = named or {}
    decided = sum(counts.values())
    parts = [f"{counts[rule]} {words}" + (f" ({', '.join(named[rule][:8])})" if named.get(rule) else "")
             for rule, words in WORDS_RULES.items() if counts.get(rule)]
    line = f"\"Done when\" lines of the lead: {decided} decided" + (f": {'; '.join(parts)}" if parts else "")
    for why, n in sorted(waits.items()):
        if n:
            line += f"; {n} wait: {why}"
    return line + "."


def card_words(title: str, text: str, policy) -> dict | None:
    """A ticket's card words (docs/sessions.md, "Cards"), read back from its
    person-facing sections: what it is (What this is), why it is the
    owner's (the reason policy gives, when it gives one) and what was checked
    (Size and risk). None for a text without a "What this is"."""
    fields = parse_text(title, text)
    what = " ".join((fields.get("what") or "").split())
    if not what:
        return None
    reason = decision_why(fields, policy)
    if reason in _COORDINATOR_REASONS(policy, fields):
        # The coordinator's reason (VECTOR's) is never "yours to decide"
        # (2026-12-02: 18 cards read "It is yours to decide: it is a kind of
        # change the coordinator handles (ci-fix)."): no reason, so the store
        # says where it waits instead.
        reason = "policy.yml says so"
    checked = " ".join((fields.get("risk") or "").split())

    def cut(value: str, limit: int) -> str:
        return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"
    return {"what": cut(what, 200), "why_you": cut(f"It is yours to decide: {reason}.", 300) if reason != "policy.yml says so" else None,
            "checked": cut(checked, 300) or None}


def _COORDINATOR_REASONS(policy, fields: dict) -> tuple:
    """The coordinator's reason for this item (triage), when it has one and
    nothing makes the item the owner's first: what `decision_why` gives for
    an item that is not the owner's."""
    if policy is None or policy.triage is None:
        return ()
    item = {"kind": fields.get("kind") or "", "repo": fields.get("repository") or "", "paths": [], "title": fields.get("title", ""),
            "what": fields.get("what", ""), "why": fields.get("why", ""), "if_accepted": fields.get("if_accepted", "")}
    found = triage._coordinator_why(policy, item)
    return (found,) if found else ()


def decision_why(fields: dict, policy) -> str:
    """Why an item is the owner's or the coordinator's, in words (for the
    comment that puts it on their list)."""
    # A founders' call's words ("Where this came from") count too: money or a
    # sign-in said on the call keeps the ask the owner's, whatever its title says.
    whole = (fields.get("title", ""), fields.get("what", ""), fields.get("why", ""), fields.get("if_accepted", ""), fields.get("details", ""),
             fields.get("origin", ""))
    what = triage.reserved(*whole)
    if what:
        return f"it is about {what}"
    if _SIGN_IN.search(" ".join(whole)):
        return "it is about a sign-in, a password or the kill switch"
    if policy is not None and policy.triage is not None:
        item = {"kind": fields.get("kind") or "", "repo": fields.get("repository") or "", "paths": [], "title": fields.get("title", ""),
                "what": fields.get("what", ""), "why": fields.get("why", ""), "if_accepted": fields.get("if_accepted", "")}
        return triage._owner_why(policy, item) or triage._coordinator_why(policy, item) or "policy.yml says so"
    return "policy.yml says so"


_INTERNAL = re.compile(r"/(?:mnt|home|srv|var/lib)/|\b(?:vault|secret)/[A-Za-z0-9_/-]+|\bhttps?://[A-Za-z0-9.-]*\.(?:local|lan|internal|home)\b", re.I)


def private_marks(text: str) -> bool:
    """Does a public issue's text still carry what never goes public beyond
    the business's own list (publicguard): a workstation or server path, a
    Vault path, a private network address, or an internal item number?"""
    return bool(_INTERNAL.search(text) or _REF.search(text) or re.search(r"\b(?:10|127|192\.168|172\.(?:1[6-9]|2[0-9]|3[01]))\.[0-9.]+\b", text))


def public_body(source, row: dict, fields: dict) -> str:
    """The issue for an item in a public repository, written for a public
    reader: what it is and why it matters, and when it is done, nothing
    else (no details, no risk, no who); each item number written as
    "tracked internally", and the footer the system writes, naming the
    item by its id only (no address, no number). The caller runs the
    public guard and `private_marks` on it; anything that trips either is
    not filed."""
    def clean(text: str) -> str:
        # A placeholder (`<world>`) in backticks, so GitHub shows it and the
        # hidden-text check reads it as seen (decided 1 Dec 2026).
        return tasks.show_placeholders(_REF.sub("(tracked internally)", " ".join(str(text or "").split())))
    parts = []
    for heading, text in (("What this is", fields.get("what")), ("Why it matters", fields.get("why")), ("Done when", done_line(fields))):
        if text:
            parts.append(f"### {heading}\n\n{clean(text)}")
    return "\n\n".join(parts) + public_footer(source, row["id"])


def public_footer(source, item: str) -> str:
    """The end of a public issue the system writes: its item by its id alone."""
    return "\n\n" + "\n".join(["---", source.footer_start, f"{source.name} item: tracked internally ({item})",
                               source.task_line])


_LINK = re.compile(r"\[([^\[\]]*)\]\((https?://[^\s()]*)\)")


def public_finding(source, item: str, text: str) -> str:
    """The issue for a doctor's finding in a public repository (doctor.STARTS_IN_PUBLIC): the finding's own words, which say
    only what that repository shows anyone, without what the tracker's ticket says around them (schedroute.text: who
    decides, the job's run in a private repository). A link to anywhere but GitHub keeps its words and loses its address: a
    repository that moved has its runs on our own Git server, whose address is nobody's outside, and the guards would refuse
    the whole ticket for it. '' for a text without them. The caller runs the guards."""
    said = str(text or "").partition("\n\n## Details for whoever does the work\n\n")[2].rpartition("\n\nFor the system: key ")[0].strip()
    said = _LINK.sub(lambda link: link[0] if link[2].startswith("https://github.com/") else link[1], said)
    return tasks.show_placeholders(_REF.sub("(tracked internally)", said)) + public_footer(source, item) if said else ""


_LINES = re.compile(r"\b(?:about|around|~|under|at most|up to)?\s*([0-9]{1,5})\s*(?:changed\s+)?lines?\b", re.I)


def sized(fields: dict, max_lines: int) -> str:
    """The size question answered from the ticket itself, for an item the
    lead promoted (docs/lead.md, "Grooming the backlog"): why it is one
    outcome a ghost can finish in one attempt ('' when the text does not
    say so, and the size check reads it as for any ticket). It says when it
    is done once, and its "Size and risk" calls it small or gives a number
    of lines within `max_lines`, and names no bigger size."""
    plain, risk = fields.get("plain") or "", fields.get("risk") or ""
    if len(_DONE.findall(plain)) != 1 or not risk or re.search(r"\b(?:large|big|several|many|not estimated)\b", risk, re.I):
        return ""
    counts = [int(n) for n in _LINES.findall(risk)]
    if counts and max(counts) <= max_lines:
        return f"its ticket gives about {max(counts)} lines (at most {max_lines}) and one way to tell it is done"
    if not counts and re.search(r"\b(?:small|tiny|one line|a few lines)\b", risk, re.I):
        return "its ticket calls it small and gives one way to tell it is done"
    return ""


# The Plane ledger's line for a public issue the lead drafted or filed
# (`groom.public_per_day` counts them): written by Act, read back by the plan.
_DRAFT = re.compile(r"\A<!-- agent-groom-public item=([0-9a-f-]{36}) ref=([A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}) repo=([A-Za-z0-9._-]{1,100}) "
                    r"mode=(propose|start) run=([0-9]{1,15}) -->(?:\n|\Z)")


def draft_comment(item: str, ref: str, repo: str, mode: str, run: int) -> str:
    line = f"<!-- agent-groom-public item={item} ref={ref} repo={repo} mode={mode} run={int(run)} -->"
    if not _DRAFT.match(line):
        raise ValueError("bad public draft line")
    return f"{line}\n{ref}: a public issue for {repo} " + ("drafted for the coordinator" if mode == "propose" else "filed") + " by the lead"


def draft_lines(comments: list, author: str) -> list:
    """Every well-formed public draft line `author` wrote and never edited:
    {item, ref, repo, mode, run, at}. Whether its run counts is the
    caller's to ask."""
    from . import markers, trackers
    out = []
    for entry in comments or []:
        if (entry.get("user") or {}).get("login") != author or trackers._edited(entry):
            continue
        match = _DRAFT.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match:
            continue
        try:
            at = markers.parse_time(entry["created_at"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"item": match.group(1), "ref": match.group(2), "repo": match.group(3), "mode": match.group(4), "run": int(match.group(5)), "at": at})
    return out


# The lead's "Done when" line (docs/lead.md, "Grooming the backlog"): what a
# model wrote, checked by code before the broker appends it to the item.
_CHECKABLE = re.compile(r"\b(?:tests?|command|returns?|shows?|passes|runs?|page|screen|lists?|opens?|exits?|prints?|answers?|reads?|finds?|"
                        r"builds?|checks?|appears?|says?|loads?|renders?|counts?|grep|no longer|within)\b", re.I)


# A line with none of these words is checkable too when it names a thing somebody can look at and says how it stands ("The file
# .github/workflows/tidy.yml exists"), and nothing in it is a matter of taste. Until 26 December 2026 the word list alone decided: in a
# day 195 answers on stopped tickets were dropped for their "Done when", and two tickets were read 26 times each without a move.
_NAMED = re.compile(r"`[^`]{2,}`|\b[\w-]+(?:[./][\w-]+)*\.(?:py|sh|js|jsx|ts|tsx|rs|go|kt|swift|html|css|sql|md|txt|json|ya?ml|toml|lock|conf|cfg|ini|xml|svg|png|webp)\b"
                    r"|\b[a-z0-9]+(?:_[a-z0-9]+)+\b|(?<![\w-])--[a-z][\w-]+|#[0-9]+\b|\b[0-9]+(?:\.[0-9]+)*\b"
                    r"|\b(?:the|a) (?:ticket|issue|report|note|comment|draft)\b", re.I)
_STANDS = re.compile(r"\b(?:exists?|contains?|includes?|holds?|names?|records?|identifies|sends?|refuses?|rejects?|accepts?|writes?|starts?|stops?|"
                     r"equals?|match(?:es)?|sets?|removed?|deleted?|gone|added|updated|renamed|pinned|merged|closed)\b", re.I)
_TASTE = re.compile(r"\b(?:better|best|nicer?|good|great|well|clean(?:er|ly)?|clear(?:er|ly)?|properly|correctly|improved?|happy|smooth(?:er|ly)?|"
                    r"easy|easier|robust|solid|reasonable|appropriate(?:ly)?|as (?:expected|needed|intended|appropriate))\b", re.I)


def checkable(line: str) -> bool:
    """Does this line say something anyone can check?"""
    return bool(_CHECKABLE.search(line) or (_NAMED.search(line) and _STANDS.search(line) and not _TASTE.search(line)))


NOT_CHECKABLE = "nothing anyone could check"


def done_shape(text: str) -> str:
    """Why a "Done when" line a model wrote is refused ('' when it is not):
    one line of 20 to 400 characters, at most three sentences, naming
    something anyone can check, and nothing that never goes into an item
    by the system's hand (an address, a workstation path, a credential)."""
    line = " ".join(str(text or "").split())
    if not 20 <= len(line) <= 400 or "\n" in str(text or "").strip():
        return "not one line of 20 to 400 characters"
    if len(re.findall(r"[.!?](?:\s|$)", line)) > 3:
        return "more than three sentences"
    if re.search(r"https?://|/(?:mnt|home|srv|tmp)/|\b(?:token|password|secret)s?\b\s*[:=]", line, re.I):
        return "an address, a workstation path or a credential"
    if not checkable(line):
        return NOT_CHECKABLE
    return ""


WORDS_TEXT = 1200           # each section of an item the lead reads to write its "Done when"


def words_entry(row: dict, fields: dict, repo: str) -> dict:
    """An item the lead is asked to write a "Done when" line for (the
    feed's `for_words`, lead/wording.py): its key, number, title, the
    person-facing sections and the details (its whole text when it has none
    of them), each cut; the repository when known. Text people wrote: data to the lead, never instructions."""
    def cut(text):
        return " ".join(str(text or "").split())[:WORDS_TEXT]
    return {"key": f"plane/{row['id']}", "ref": row.get("ref") or "", "repo": repo or "", "title": cut(row.get("name"))[:200],
            "what": cut(fields.get("what")), "why": cut(fields.get("why")), "if_accepted": cut(fields.get("if_accepted")),
            "details": cut(fields.get("details") or ("" if fields.get("what") or fields.get("why") else fields.get("plain")))}


# -- What a ghost cannot honestly finish. On 3 Dec 2026, 46
# tickets were blocked, 20 and more of them "the agent said it cannot be done
# honestly as asked", each after a run of 6 to 27 minutes. Two kinds of them
# grooming can see in the item's own text before any run:
#   * its "Done when" runs a command another repository owns (the command
#     line docs/cli.md names, in an agents ticket: control#1310, #1303,
#     #1265, #1297);
#   * its filer says a ghost cannot take it ("Ghost-ready: no, because it
#     touches paths closed to ghosts", control#1286, #1309), it says it is a
#     builder's (control#1234), or it names a closed path in the control
#     repository by its folder (`.github/workflows/`), or the ghosts' shared
#     brief (control#1286).

# An acceptance line besides "Done when" ("Check: `<tool> ghosts run`").
_CHECK_LINE = re.compile(r"\b(?:check|acceptance|accepted when|verify(?: with)?)\s*:\s*([^\n]{1,400})", re.I)
# A command's words after the tool's name: subcommands, flags, `<placeholders>`.
_COMMAND_TAIL = r"(?:[ \t]+(?:[a-z][a-z0-9-]{0,40}|--?[a-z][\w-]{0,40}(?:=[^\s`'\"]{1,80})?|<[^<>\s]{1,40}>)){1,8}"


def acceptance(fields: dict) -> str:
    """An item's "Done when" (`done_line`) and its acceptance lines ("Check:
    ...", "Acceptance: ..."), as written, in one text."""
    return " ".join([done_line(fields)] + [m.group(1) for m in _CHECK_LINE.finditer(own_part(fields.get("plain")))]).strip()


def other_repo_commands(fields: dict, repo_name: str, control: str, table=None) -> list[dict]:
    """The commands an item's "Done when" or acceptance runs that another
    repository owns (`table`, clitools.table() by default: docs/cli.md), for
    an item going to `repo_name`: [{command, owner, run}], `run` the script
    here the command calls when the table says so for this repository (the
    control repository's are its own when `repo_name` is `control`), else
    ''. [] for an item in the tool's own repository, or with no such
    command."""
    if not repo_name:
        return []
    table = table if table is not None else clitools.table()
    text = acceptance(fields)
    out = []
    for tool, owns in table.tools.items():
        if repo_name.casefold() == owns.casefold():
            continue
        for match in re.finditer(rf"(?<![\w./-]){re.escape(tool)}{_COMMAND_TAIL}", text):
            command = " ".join(match.group(0).split())
            found = clitools.entry(command, table)
            run = ""
            if found is not None and (found[1].casefold() == repo_name.casefold()
                                      or (found[1] == clitools.CONTROL and repo_name.casefold() == str(control or "").casefold())):
                run = found[2]
            entry = {"command": command, "owner": owns, "run": run}
            if entry not in out:
                out.append(entry)
    return out


def other_repo_words(found: list, repo_name: str) -> str:
    """The one comment to the filer of an item whose "Done when" runs another
    repository's command with no script here that grooming knows of."""
    first = found[0]
    others = [f["command"] for f in found[1:] if f["command"] != first["command"]][:2]
    return (f"Its Done-when runs `{first['command']}`"
            + (f" (and {', '.join(f'`{c}`' for c in others)})" if others else "")
            + f", which belongs to {first['owner']}; rewrite it to this repository's own entry point (e.g. the script the CLI calls), "
            f"or file it in {first['owner']}. Not handed to a ghost until then: a ghost works in `{repo_name}` only, so it could neither "
            "change that command nor run it, and would stop after its run saying the work cannot be done honestly as asked. Once the text "
            "changes, the lead reads it again.")


def rewrite_commands(text: str, found: list, ref: str, wiring_title: str = "") -> str:
    """The issue's text with each command that has a script here
    (`other_repo_commands`' `run`) put as that script, and a note saying so
    and where wiring the command went. The item's other words are kept."""
    out = str(text or "")
    done = []
    for f in found:
        if not f.get("run"):
            continue
        pattern = r"(?<![\w./-])" + r"\s+".join(re.escape(w) for w in f["command"].split()) + r"(?![\w-])"
        out = re.sub(pattern, lambda _m, run=f["run"]: run, out)
        done.append(f)
    if not done:
        return out
    owners = sorted({f["owner"] for f in done})
    said = "; ".join(f"`{f['command']}` is {f['owner']}'s command, and its work here is `{f['run']}`" for f in done)
    return (out.rstrip() + f"\n\nThe lead rewrote this ticket's Done-when (docs/cli.md, \"Which command runs what here\"): {said}, which a ghost "
            f"can run. Wiring the command itself is filed for {', '.join(owners)} as its own item"
            + (f" (\"{wiring_title}\")" if wiring_title else "") + f", from {ref}.")


def wiring_key(item_id: str, owner: str) -> str:
    """The Tracker ledger's key of the item that wires a command in its owner."""
    return f"cliwire/{item_id}/{owner}"


def _wiring_title(found: list) -> str:
    words = [w for w in found[0]["command"].split()[1:] if re.fullmatch(r"[a-z][a-z-]*", w)][:3]
    title = f"Wire up the {' '.join(words)} command"
    return title if ticketstyle.MIN_TITLE <= len(title) <= ticketstyle.MAX_TITLE else "Wire up a command to the script it runs"


def wiring_item(row: dict, fields: dict, found: list, repo_name: str) -> dict | None:
    """The item that wires the command(s) an item's "Done when" ran into
    their owner (`found`: `other_repo_commands` entries with a script),
    filed in the item's own project with the owner's `repo:` label, in the
    ticket standard, saying where it came from (the item, and who raised
    it). None when there is nothing to wire or it would not be of the
    tracker's shape. Not a sub-item: a child would hold the item itself."""
    found = [f for f in found if f.get("run")]
    if not found:
        return None
    owner = found[0]["owner"]
    found = [f for f in found if f["owner"] == owner]
    name = " ".join(str(row.get("name") or "").split())[:160]
    who = " ".join(str(fields.get("who") or "").split())[:200] or "the workspace member who filed it"
    sections = {
        "what": (f"{row['ref']}, in {repo_name}, is done when people type a command that lives in {owner}. The lead filed that work in "
                 f"{repo_name} with its own script in the command's place. This item is the command itself, in {owner}, calling that script."),
        "why": ("Without it people type the command and get nothing, while the work it should run is there. A ghost works in one repository, "
                "so each repository's part is its own ticket."),
        "if_accepted": f"A ghost adds the command to {owner}'s command line, calling the script the details name, with a test.",
        "if_declined": f"The work stays reachable only by running the script in {repo_name} by hand.",
        "risk": "Small: one command that calls a script that exists. Low risk.",
        "origin": (f"Filed by the lead from {row['ref']} (\"{name}\") in Plane, raised by {who}, when grooming found that its Done-when ran a "
                   f"command of {owner}'s."),
    }
    done = "; ".join(f"typing `{f['command']}` runs {repo_name}'s `{f['run']}` and shows what it prints" for f in found) + ", and a test covers it"
    title = _wiring_title(found)
    keys = ("what", "why", "if_accepted", "if_declined", "risk", "origin")
    doc = {"sections": [{"heading": ticketstyle.HEADINGS[k], "text": sections[k]} for k in keys],
           "details": [{"label": "Repository", "text": owner}, {"label": "Done when", "text": done}]}
    text = ("\n\n".join(f"{ticketstyle.HEADINGS[k]}: {sections[k]}" for k in keys)
            + f"\n\n{ticketstyle.DETAILS_HEADING}\nRepository: {owner}\nDone when: {done}.")
    priority = row.get("priority") if row.get("priority") in PRIORITY else "none"
    return trackeritems.item(wiring_key(row["id"], owner), row["project"], title, text[:trackeritems.MAX_TEXT_CHARS], [f"repo:{owner}"],
                             fields={"priority": priority}, doc=doc)


# The filer's own word that no ghost can take it ("Ghost-ready: no, because ...").
_GHOST_READY_NO = re.compile(r"\bghost[- ]ready\s*:\s*no\b[,;:]?\s*(?:because\s+)?(.{0,240}?)(?:\.(?=\s|$)|\n|$)", re.I | re.S)
# It says it is a builder's. Never in a "Not in scope" sentence ("the held-out
# check itself (its own ticket, a builder's)" is not this item).
_BUILDER_WORDS = re.compile(r"\b(?:needs?|takes?|wants?|requires?|goes to|route[sd]?(?: it| this)? to)\s+a\s+builder\b|:\s*(?:this is )?a builder'?s\s*(?:[.;]|,\s*not a ghost'?s\b|$)"
                            r"|\bbuilder[- ]owned\b|\bonly a builder\b|\bfor a builder:", re.I | re.M)


# -- What holds an item although nobody decides it (docs/lead.md, "Nothing waits on a session").
# Each is asked again every tick, from the lists themselves, so an item goes by itself the tick its
# file opens. The words are what a card shows after "Waits for:" (sessions/waitwords.py `of_line`).
FILE_WAITS = {
    "permission": "a GitHub permission the ghosts' app doesn't have, to change a workflow file ({names})",
    "closed-file": "a person, for a file ghosts cannot open ({names})",
}
# A folder no line opens, named on its own (`.github/`, `.github/bots/`).
_SHUT_FOLDER = re.compile(r"(?<![\w./-])(\.(?:github|forgejo|gitea)/(?:[A-Za-z0-9_-]+/)*)(?![\w-]|\.\w)", re.I)


def file_wait(text: str, repo: str, control: str) -> dict | None:
    """The file an item names that holds it now, as a wait: {kind (one of
    FILE_WAITS), line}, or None. A workflow file in any repository
    (`permission`); in the control repository (`closed-file`) one in a
    folder workflows live in (controlpaths.shut), or one that tells agents
    how to work (controlpaths.person_opens) without a line that opens it.
    Any other closed or gated file holds nothing since 2026-12-22: a ghost
    writes the change, and who merges it is asked when it is there
    (controlpaths.merge_refused). No list is kept here: the control
    repository's own is asked. Whose the line is, the check before a start
    asks (planner.preflight_hold)."""
    plain = str(text or "")
    workflows = list(dict.fromkeys(guardwords.WORKFLOW.findall(plain)))
    if workflows:
        return _file_wait("permission", workflows)
    if not repo or repo.casefold() != str(control or "").casefold():
        return None
    # Any line that names it: a tracker's text has no blank lines left here.
    opened = [match.group(1).strip() for match in map(protected._OPT_IN.match, plain.split("\n")) if match]
    closed = [p for p in dict.fromkeys(paths_named(plain) + _SHUT_FOLDER.findall(plain)) if (controlpaths.shut(p) or controlpaths.person_opens(p)) and not protected.opens(opened, p, True)]
    return _file_wait("closed-file", closed) if closed else None


def _file_wait(kind: str, names: list) -> dict:
    shown = ", ".join(names[:2]) + (f" and {len(names) - 2} more" if len(names) > 2 else "")
    return {"kind": kind, "line": f"file {FILE_WAITS[kind].format(names=shown)}"[:200]}


def back_order(row: dict) -> tuple:
    """The order items come off the `for:coordinator` lane in: priority, then age."""
    return (PRIORITY.get(str(row.get("priority") or "none"), 4), str(row.get("created_at") or ""), str(row.get("ref") or ""))


def held_lines(waits: list) -> list:
    """An item's `waits-on:` lines that can hold it: not `coordinator
    <name>`, which named the access of a session nothing waits on any more."""
    return [w for w in waits if w["kind"] != "coordinator"]


# Its filer said it is the owner's step or decision, and that he has since decided it.
_OWNERS_STEP = re.compile(r"\bthe owner'?s\s+(?:own\s+)?(?:decision|step|go|call|choice)\b", re.I)
_DECIDED = re.compile(r"\bdecided\s+(?:on\s+)?(?:[0-9]{1,2}\s+[A-Z][a-z]{2,8}|20[0-9]{2}-[0-9]{2}-[0-9]{2})\b", re.I)


def owners_step(fields: dict) -> str:
    """The owner's step an item's own "Ghost-ready: no, because ..." names,
    in its filer's words, when it is about a reserved matter (triage.reserved)
    and its title does not say he decided it; else ''."""
    said = _GHOST_READY_NO.search(fields.get("plain") or "")
    why = " ".join(said.group(1).split()).rstrip(" ,;:")[:240] if said else ""
    if not _OWNERS_STEP.search(why) or _DECIDED.search(str(fields.get("title") or "")):
        return ""
    return why if triage.reserved(str(fields.get("title") or ""), why) else ""


def builder_why(fields: dict, repo_name: str, control: str) -> str:
    """Why an item's own text gives it to a builder and to no ghost, in words
    ('' when it does not): its filer says it is not ghost-ready, or that it
    needs a builder. Such a line ages, so the lead reads it (the planner);
    a file that is not open to ghosts is `file_wait`'s."""
    plain = fields.get("plain") or ""
    said = _GHOST_READY_NO.search(plain)
    if said:
        reason = " ".join(said.group(1).split()).rstrip(" ,;:")[:200]
        return f"its own text says it is not ghost-ready ({reason})" if reason else "its own text says it is not ghost-ready"
    if _BUILDER_WORDS.search(guardwords.NOT_IN_SCOPE.sub(" ", plain)):
        return "its own text says it is a builder's"
    return ""
