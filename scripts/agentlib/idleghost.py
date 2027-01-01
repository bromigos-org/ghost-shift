"""A tracker item that still names a ghost nobody runs (docs/lead.md, "A
ghost that let go").

While a ghost works on an item, the item is assigned to that ghost's own
account in the tracker, and grooming leaves it alone: someone has it. Until
2026-12-22 the ghost stayed on when its GitHub copy closed without a merge.
The item went "back to the lead", into the backlog, and the lead then passed
it over for good: 383 of one company's 578 open items with the builder or the
verifier on them sat there, and the tick's line counted most of them as "the
system's own proposal".

Now the ghost comes off in the step that sends the item back (planner
`follow_closed_copy`), and `IdleGhosts` finds the items it was left on, takes
it off where policy.yml says so (`groom.free_idle`), and counts them for the
tick's line and the shift doctor (`idle_ghost`).

A ghost is idle on an item when all of this holds:
  - only ghosts are assigned to it: no person, and not the lead, who holds
    items on purpose. A bot's account the register does not know counts as a
    ghost's (`unknown`): when the cast changed on 2026-12-09 the old one's
    accounts left the register with their items, and 129 of them were on
    nobody's list until 2026-12-23: grooming waited for a text the broker
    reads only of accounts it knows;
  - it is in the backlog or not started (or In Progress with every copy
    closed and none merged: counted, and the follow-back moves it);
  - none of its GitHub copies is open, every copy's repository was read this
    tick, no run works on it, and no pull request is open for it: neither
    from a copy's branch, nor in the lab, nor one that names the item.
What cannot be read is never idle. The ghost is taken off only where a copy
proves it had the item and stopped; one with no copy is counted, not touched,
since a person may have just handed it over. But for one that only accounts
the register does not know have, and that no person ever gave to one
(`stray`): it goes to the lead's list, then the account comes off. 161 such
items on the old cast's accounts stood for good until 2026-12-26 (control#6759).

VECTOR closed most of those copies itself (its `drop`, the Unstick ledger): it
filed a narrower ticket in its place, or gave it up with its reason. 311 of the
383 on 2026-12-22. Grooming knows nothing of that and would start each again
beside its replacement, so `idle_way` sorts them, by code:
  - replaced, and the replacement (found by its key) is open or finished: the
    item is closed as replaced, with a link; anyone can open it again. Only
    when code can tell that nothing is lost: the new one has the same title
    (`same_title`), or a check filed the item and says its finding is over.
    Any other goes to the lead's list with both titles: the replacement may
    be only a first step. Found 2026-12-23, before this was turned on: "Update
    desktop CI to run the lock screen parser tests with zero skips" by
    "Document desktop CI change for lock screen parser tests";
  - VECTOR's reason says a part was left for later, or the replacement was
    cancelled or is nowhere, or nothing replaced it: the lead's list, with what
    VECTOR did in front of its text (`dropped_said`) and the part named;
  - replaced, but someone may have asked for it (`lead_never_cancels`: the
    owner, 2026-12-17): never closed by code. It waits while the replacement
    is open, then goes to the lead's list.
A copy closed from a card (as not needed, or as a copy of another) is a try
that ended too: the lead's list, with the reason (`carded`). Until 2026-12-23
that and a copy found done both read as "groomed again": four of the 20 longest
idle items, one of them finished for twelve days.
A copy that was closed as done (`done_already`) closes its item only when it was
the whole of it (`done_way`, asked here and by the planner's
`follow_closed_copy`). On 2026-12-26 a ticket's copy had been narrowed to one
part, a ghost found that part done, and the owner's whole ask closed:
  - what VECTOR's moves on the copy left over is still open elsewhere: the item
    stays open and keeps its ghost, so nothing starts it a second time
    (`part`), until that is done or cancelled;
  - that rest was cancelled, or is nowhere, and someone may have asked for
    the item: it stays open and is groomed as a whole (`part`). One a machine
    filed goes to the lead's list (`lead-rest`): a rest nobody did is no rest
    that is done, and the lead decides whether it is wanted;
  - the owner asked for it, and only a ghost's word says that nothing is left:
    it waits In Review for them to look (`look`), with no card and no question;
  - nothing names the change or the ticket that did it (`proof_of`): the
    lead's list too (`lead-proof`). Each close says which one it was;
  - else it is done.
A drop that put narrower words on the item itself (`home`) is groomed like any
other. The lane label goes on a tick before the ghost comes off: a step that
dies in between leaves an item nobody starts, never one started twice.

Standard library and agentlib only.
"""

from __future__ import annotations

import itertools
import json
import os
import re
from datetime import datetime, timedelta, timezone

from . import choices as choices_mod, groom as groom_mod, heldcopies, labpulls, markers, prompts, schedroute, stillfound, trackerclose, trackers, triage, unstick, workorder
from .github import ACTIONS_BOT, GitHubError

__all__ = ["IdleGhosts", "REASON", "NAMED", "PREFIXES", "left_for_later"]

REASON = "idle-ghost"
NAMED = 20                         # items the status feed names, the longest idle first
LONG = timedelta(days=1)           # idle longer than this is the shift doctor's (`check_idle_ghost`)
LEAD_READS = 40                    # the items on its list whose text the broker reads a tick (broker.py MAX_PLANE_LEAD_TEXTS)
FOUND_READS = 40                   # first tickets read a tick, to know what one filed again was first for (an unchanged one costs GitHub's allowance nothing)
OPEN_READ = 500                    # the open pull requests one search reads (planner GROOM_PULL_PAGES): as many may be a cut list
_DOCTOR = re.compile(r"schedule:(?:[a-z0-9-]*-)?doctor(?:-[a-z0-9-]*)?")
_DOCTORS = re.compile(r"\b(?:shift|CI|media) doctor\b", re.I)
ASSIGNEES = 10                     # the most the broker lists of one item (broker.py MAX_PLANE_ASSIGNEES)
PREFIXES = ("idle/", "idlelead/", "idledone/", "idlepart/", "idlelook/", "tooearly/", "replaced/")     # the updates' keys: sent after everything else (scripts/tickets_tick.py)
PROOF_READS = 20                   # done copies a tick whose proof is read: the comments, and what closed them or the changes they name
PROOF_NAMED = 6                    # ... and how many of the changes one names are looked at
_NAMED = re.compile(r"(?<![\w/.-])(?:(?:[A-Za-z0-9-]{1,40}/)?([A-Za-z0-9._-]{1,100}))?#([1-9][0-9]{0,8})\b")
DONE_READS = 20                    # closed copies read a tick to see whether one was done already: each is a call of the GitHub allowance all share
SAID_READS = 40                    # and the most read to see what was said last on one no ledger knows the end of (kept with its ETag: unchanged, it costs nothing)
TOO_EARLY = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "closed-too-early.json")
_WAIT = ("waits", "found", "part", "look")         # left as they are on purpose
_ORDER = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
# VECTOR's reason says a part was left out for later. Wide on purpose: a wrong match asks the lead one question, a
# missed one closes an item with its rest on nobody's list.
_LATER = re.compile(r"\bseparate(?:ly)?\b|\bfollow-?ups?\b|\bfollows? as\b|\blater\b|\bpending\b|\boutstanding\b|\bunrun\b|\bunresolved\b|\bstart(?:ing)? with\b"
                    r"|\bsplit(?:s|ting)?\b|\bfirst\b|\bits own ticket\b|\bomits?\b|\bstill (?:needed|needs?|matters|required)\b|\bneeds its own\b"
                    r"|\bout of the replacement\b|\bleav(?:e|es|ing)\b(?![^.;]*\b(?:unchanged|untouched|intact)\b)|\bremain(?:s|ing|der)?\b|\bunfinished\b|\bunaddressed\b"
                    r"|\bleft (?:for|out|to)\b|\bfuture\b|(?<!-)\bonly\b|\bjust the\b|\bafter (?:part|it|that)\b|\bdefer|\bpostpone|\bnot (?:covered|included|part of)\b|\bout of scope\b|\bexclud|\bthe rest\b|\bnext\b"
                    r"|\b(?:another|other|second|further|own) tickets?\b|\bon hold\b|\b(?:must|has to|have to|should|can|will|may) wait\b|\bwaits? (?:for|on|until)\b|\buntil\b|\bonce\b|\bnot yet\b|\bpart (?:two|2)\b", re.I)


def too_early() -> list:
    """The list of `open_again`, or [] when there is none (another business, or a file that does not read). `time`: 2 for one
    that closed too early a second time, since each update is written once."""
    try:
        with open(TOO_EARLY, encoding="utf-8") as handle:
            items = json.load(handle)["items"]
        return [entry for entry in items if set(entry) - {"time"} == {"ref", "item", "project", "copy", "ghost", "at", "until", "state", "left", "behind"}]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def report(done: dict, live: bool) -> str:
    """The tick's line on what becomes of the items idle ghosts have; with the switch off, what would."""
    words = {"free": "groomed again", "done": "closed as done, as their GitHub copy was closed as done and was the whole of them",
             "part": "stay open, as only a part of them was done", "look": "wait in review for the owner to look, as a ghost says that nothing is left to do", "close": "closed as replaced", "lead-part": "to the lead's list with the part left for later",
             "lead-ended": "to the lead's list, as a ghost that left the cast had them and no ledger says how the last try ended",
             "lead-stray": "to the lead's list, as only accounts the ghost register does not know have them, no person gave them one and they never had a GitHub copy",
             "lead-rest": "to the lead's list, as what their GitHub copy left over was cancelled or is nowhere",
             "lead-proof": "to the lead's list, as their GitHub copy was closed as done and nothing names what did it",
             "lead-gone": "to the lead's list, as what replaced them was cancelled or is gone", "lead-given": "to the lead's list, as VECTOR gave them up", "lead-card": "to the lead's list, as they were closed from a card",
             "lead-asked": "to the lead's list, as they may be someone's ask", "later": "wait for room on the lead's list",
             "lead-other": "to the lead's list, as what replaced them has another title",
             "found": "stay, as what a doctor or an alert filed them for still stands or is not known to be over",
             "left": "never had a GitHub copy and stay with the ghost", "waits": "may be someone's ask and wait for what replaced them", "unread": "could not be read this tick"}
    return ("Items a ghost no longer works on: " if live else "Items a ghost no longer works on (`groom.free_idle` is off, nothing is written; it would be): ") + ", ".join(f"{done[way]} {said}" for way, said in words.items() if done.get(way)) + "."


def left_for_later(why: str) -> str:
    """The sentences of VECTOR's reason that leave a part for later, or ''."""
    return " ".join(part.strip() for part in re.split(r"(?<=[.;])\s+", str(why or "")) if _LATER.search(part))


# What a title may carry beside its words: the ticket or repository it came from, in front or in brackets.
_FROM = re.compile(r"^(?:[A-Z][A-Z0-9]*-[0-9]+|[\w.-]+#[0-9]+|[\w.-]+/[\w.-]+)\s*(?:\([^()]*\))?\s*:\s+|\([A-Z][A-Z0-9]*-[0-9]+\)")


def same_title(old: str, new: str) -> bool:
    """Do two tickets have the same title, word for word? Never by likeness: "Document X" and "Do X" are alike."""
    def words(title) -> list:
        return re.findall(r"\w+", _FROM.sub(" ", str(title or "").strip()).casefold())
    return bool(words(old)) and words(old) == words(new)


class IdleGhosts:
    """The planner's part."""

    def idle_ghost(self, kind: str, row: dict, working: str = "") -> dict | None:
        """{"ghosts", "unknown", "since", "copy", "started", "sure"} when a ghost is idle on this item, else None. `unknown`: the accounts
        on it that the register does not know. `copy`: the ledger line of
        its newest GitHub copy, or None. `started`: it is In Progress (`working`, that state's name). `sure`: the open pull
        requests and the lab's were all read this tick; without it the item is counted, never touched. `since`: when anything
        last ran on it (its newest copy or run; without a copy, its last change)."""
        people = [a if isinstance(a, dict) else {} for a in row.get("assignees") or []]
        unknown = [str(a["unknown"]) for a in people if not a.get("ghost") and a.get("bot") and a.get("unknown")]
        names = [a.get("ghost") or (a.get("unknown") if a.get("bot") else None) for a in people]
        lead = self.ghosts.lead if self.ghosts is not None else ""
        if not names or any(not name or name == lead for name in names) or all(name == trackers.SHARED for name in names):
            return None
        state, ref = row.get("state") or {}, row["ref"]
        started = state.get("group") == "started" and bool(working) and str(state.get("name") or "").casefold() == working.casefold()
        if state.get("group") not in ("backlog", "unstarted") and not started:
            return None
        copies = [line for line in self.ticket_lines[kind] if line["item"] == row["id"]]
        for line in copies:
            key = (line["repo"], line["issue"])
            if (not self.copy_closed(line) or key in self.active_work or self.plane_pulls.get(key)
                    or labpulls.current(self.lab_pulls.get(key)) and labpulls.stage(self.lab_pulls[key]) != "landed"):
                return None
        subject = f"plane:{ref}"
        if any(run.get("status") != "completed" for (_repo, what), runs in self.work_run_list.items() if what == subject for run in runs):
            return None
        # Any open pull request that names it, whatever it says of it.
        exact, named = re.compile(rf"(?<![A-Za-z0-9]){re.escape(ref)}(?![0-9])", re.I), self.open_naming(row["project"])
        if any(what == subject for _repo, what in self.plane_pulls) or any(exact.search(f"{pull.get('title')}\n{pull.get('body')}") for pull in self.open_hits(row["project"])):
            return None
        # The search knows no branch names and lags behind: the repositories' own lists too.
        lists = [self.open_in(repo) for repo in sorted({line["repo"] for line in copies})]
        if any(exact.search(f"{pull.get('title')}\n{pull.get('body')}\n{(pull.get('head') or {}).get('ref')}") for pulls in lists for pull in pulls or []):
            return None
        held = {(line["repo"], line["issue"]) for line in copies}
        if started and (not held or any((line["repo"], line["issue"]) in held for line in self.merged_lines)):
            return None
        filed = [line["at"] for line in copies if line.get("at")]
        times = filed + [line["at"] for line in self.run_lines or [] if line.get("at") and (markers.work_key(line) in held or line.get("subject") == subject)]
        # A person who gave it to this ghost after its last copy was filed (`given_at`, '' for never) is not overruled, whatever
        # ran on that copy since. Not read, or from a broker that does not say: not known.
        given = row.get("given_at") if len(people) < ASSIGNEES else None       # a cut list may leave a person out
        handed = _time(given) if given else None
        if handed and (not filed or handed > max(filed)):
            return None
        since = max(times) if times else _time(row.get("updated_at")) or _time(row.get("created_at")) or self.now
        return {"ghosts": [name for name in names if name != trackers.SHARED], "unknown": unknown, "copy": self.newest_copy(row["id"]), "started": started, "since": since, "tried": bool(copies),
                "sure": isinstance(given, str) and named is not None and len(named) < OPEN_READ and None not in lists and not self.lab_unread}

    def open_naming(self, project: str) -> list | None:
        """Every open pull request that names this project (`groom_pulls`), once a tick; None when they could not all be read."""
        if project not in self._open_naming:
            self._open_naming[project] = self.groom_pulls([project], "open").get(project)
        return None if ("open", project) in self.pulls_half else self._open_naming[project]

    def open_hits(self, project: str) -> list:
        """The ones that were read, maybe not all: for what follows from one that is there, never from one that is missing."""
        self.open_naming(project)
        return self._open_naming[project] or []

    def open_in(self, repo: str) -> list | None:
        """The repository's open pull requests, once a tick; None when they could not be read."""
        if repo not in self._open_in:
            try:
                self._open_in[repo] = self.gh.open_pulls(self.org, repo)
            except GitHubError:
                self._open_in[repo] = None
        return self._open_in[repo]

    def frees(self) -> bool:
        """policy.yml `groom.free_idle` (off by default: counted and reported, nothing written, nothing decided otherwise)."""
        on = getattr(getattr(self.ghost_policy.get("policy"), "groom", None), "free_idle", False)
        return self.now >= on if isinstance(on, datetime) else on

    def told_from(self) -> datetime | None:
        """The moment from which the lead is told how an item's last try ended, when policy.yml names it."""
        on = getattr(getattr(self.ghost_policy.get("policy"), "groom", None), "free_idle", False)
        return on if isinstance(on, datetime) else None

    @staticmethod
    def stray(row: dict, idle: dict) -> bool:
        """Is every account on this item one the register does not know, and
        did the broker read that no person ever gave it to one of them
        (`given_at` '')? Then nothing hands it over and no ghost works on it."""
        return bool(idle["ghosts"]) and set(idle["ghosts"]) <= set(idle["unknown"]) and row.get("given_at") == ""

    def left_cast(self, copy: dict | None) -> bool:
        """Did a ghost have this copy that is in the cast no longer? Such a copy may be older than the ledgers that say how a try ended."""
        had = ((copy or {}).get("ghost") or {}).get("id")
        return bool(had) and self.ghosts is not None and not self.ghosts.known(had)

    def join_shared(self) -> None:
        """With the switch on, an item a bot gave to the shared account is in
        the backlog like any other, once the broker has read its text, what
        it waits on and, on a lane, whether the owner answered there: past that it would sit apart for as long as it is
        among the last changed. Off: as before, it is not."""
        doc = self.docs.get("plane")
        if not self.frees() or not isinstance(doc, dict) or not isinstance(doc.get("projects"), list):
            return
        lanes = {triage.label(triage.OWNER), triage.label(triage.LEAD), triage.label(triage.COORDINATOR)}
        ready = lambda row: (isinstance(row, dict) and isinstance(row.get("blocked_by"), list) and isinstance(row.get("description_html"), str)
                             and (row.get("system") or row.get("founder_answer_read") is True or not lanes & set(row.get("labels") or [])))
        self.docs["plane"] = {**doc, "projects": [
            {**p, "backlog": p["backlog"] + [r for r in p["by_bot"] if ready(r)], "by_bot": [r for r in p["by_bot"] if not ready(r)]}
            if isinstance(p, dict) and isinstance(p.get("backlog"), list) and isinstance(p.get("by_bot"), list) else p for p in doc["projects"]]}

    def aside_rows(self) -> list:
        """What a bot assigned and nobody handed over (the broker's
        `by_bot`), in the shape of the backlog's rows. Such an item is among
        the ready items while the broker still looks at who assigned it, so
        no other step takes it for the backlog's: here alone is it looked at
        (`join_shared` for one whose ghost is off)."""
        return [{**row, "project_id": project.get("id"), "project": project.get("identifier"), "ref": f"{project.get('identifier')}-{row['sequence_id']}",
                 "name": str(row.get("name") or "")} for project in (self.docs.get("plane") or {}).get("projects") or [] if isinstance(project, dict)
                for row in project.get("by_bot") or [] if isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("sequence_id"), int)
                and isinstance(row.get("labels"), list) and isinstance(row.get("state"), dict)]

    def shared_account(self, source) -> str:
        """The shared any-ghost account an item goes to when its ghost comes
        off: it waits for nobody, so the lead reads it. '' with the switch
        off, or where the broker gives no such account, or cannot be asked to
        leave a changed item alone (`as_read`)."""
        return self.tracker_account(source, None) if source.kind == "plane" and self.frees() and (self.docs.get("plane") or {}).get("if_unchanged") is True else ""

    def as_read(self, row: dict | None) -> str:
        """The change time an update names as what it was decided on: the
        broker leaves an item changed since as it is. '' with the switch off,
        and for a broker that does not take it."""
        return str((row or {}).get("updated_at") or "") if self.frees() and (self.docs.get("plane") or {}).get("if_unchanged") is True else ""

    def ghost_off(self, source, row: dict | None) -> tuple:
        """(the account that takes this item from its ghost, the ghost's
        name) for a step that moves the item anyway: only when the ghost is
        idle on it and grooming may have it at once; ("", "") otherwise, and
        `free_idle` sees to it the next tick."""
        account = self.shared_account(source) if row is not None else ""
        idle = self.idle_ghost(source.kind, row, str((row.get("state") or {}).get("name") or "")) if account else None
        if idle is None or not idle["sure"] or idle["copy"] is None or self.idle_way(row, idle)[0] != "free":
            return "", ""
        return account, self.ghosts_named(idle["ghosts"])

    def backlog_row(self, source, item: str) -> dict | None:
        """The item's row in the tracker's backlog list, as grooming reads it, or None."""
        for project in (self.docs.get(source.kind) or {}).get("projects") or []:
            for row in project.get("backlog") or [] if isinstance(project, dict) else []:
                if isinstance(row, dict) and row.get("id") == item and isinstance(row.get("sequence_id"), int):
                    return {**row, "project_id": project.get("id"), "project": project.get("identifier"), "ref": f"{project.get('identifier')}-{row['sequence_id']}"}
        if source.kind == "plane":
            return next((row for row in self.aside_rows() if row["id"] == item), None)
        return None

    # --------------------------------------------------- what becomes of one

    def idle_way(self, row: dict, idle: dict) -> tuple:
        """(what to do, VECTOR's drop or None, words) for an item a ghost is
        idle on: `free` (the ghost comes off), `lead-...` (the lead's list
        first, by why), `close` (replaced), `waits` (its replacement is open and it
        is not ours to close), `found` (what a check filed it for still stands, or that is not known), `left`, or `unread` (not known this tick)."""
        copy = idle["copy"]
        if not idle["tried"]:
            if not self.stray(row, idle):
                return "left", None, ""        # never had a copy: a person may have just handed it over
            # Only on accounts no ghost runs, and no person ever gave it to one: no hand-over to wait for, and nobody will
            # take it (control#6759). No ledger says what became of it, so the lead decides first, as for the old cast's copies.
            decided = self.triage_standing(f"plane/{row['id']}", freed=True)
            if decided is not None and decided["decision"] == "decline":
                return "left", None, ""        # declined and still open: never groomed over that no
            return ("free" if groom_mod.waiting(dict(row, system=False, assignees=[])) == "lane" else "lead-stray"), None, ""
        if copy is None or self.tries_unread(row["id"]):
            return "unread", None, ""
        move = self.dropped(copy)
        on_lane = groom_mod.waiting(dict(row, system=False, assignees=[])) == "lane"
        if on_lane and {"needs-owner", "moved"} & {str(label).casefold() for label in row["labels"]}:
            return "free", move, ""            # on the owner's list or moved elsewhere, it stays there
        decided = self.triage_standing(f"plane/{row['id']}", freed=True)
        declined = decided is not None and decided["decision"] == "decline"
        if not declined and move is None and (decided is None or not copy.get("at") or decided["at"] <= copy["at"]):
            # Before the lane is looked at: one on the lead's list that was found done would be offered and started again.
            done = self.done_already(copy)
            if done is not False:
                way, words, idle["behind"] = ("unread", "", []) if done is None else self.done_way(row, copy)
                return "free" if on_lane and way.startswith("lead") else way, None, words          # on the lead's list already, it stays there
        if on_lane:
            return "free", move, ""            # on the lead's list already, it stays there
        if declined:
            return "left", move, ""            # declined and still open: the tracker did not take it, or a person opened it again. Never groomed over that no
        if move is None and decided is None and self.left_cast(copy):
            # From before the ledgers: some of these were split by hand or finished in parts, which only the copy's last comment says.
            # Groomed like any other they would be built a second time.
            words = self.last_said(copy)
            return ("unread", None, "") if words is None else ("lead-ended", None, words)
        if move is None or decided is not None:
            return "free", move, ""            # decided since: that stands
        if move.get("from_card"):
            return "lead-card", move, ""
        if not move["refile"]:
            return "lead-given", move, ""
        ref, group = self.refiled_as(move["refile"])
        if group == "unread":
            return "unread", move, ""
        if group not in ("open", "completed"):
            return "lead-gone", move, ""
        later = left_for_later(move["why"])
        if later:
            return "lead-part", move, f"A part was left for later: \"{prompts.one_line(later, 400)}\""
        if not self.plane_listed_whole():
            return "unread", move, ""          # what waits on it is not known (as for the lead's decline)
        if group == "open" and self.ending(ref):
            return "unread", move, ""          # this tick closes that one: how it ended is said the next
        asked = self.someones(row, "-")        # what no text can change, before one is read
        if not asked:
            text = self.item_text(row)
            if text is None:
                return "unread", move, ""
            asked = self.someones(row, text)
        if asked:
            return ("waits", move, asked) if group == "open" else ("lead-asked", move, f"It is not closed by itself: {asked}.")
        if self.still_checked(row, text) is not False:
            return "found", move, ""
        if self.a_checks(row, text) is not True and not workorder.from_bus(str(row.get("key") or "")) and not same_title(row.get("name"), self.title_of(ref)):
            return "lead-other", move, ("The new one has another title, so code can't tell that it is the same work. If it does all of this, decline this one as "
                                        "replaced by it; if not, accept what is left.")
        return "close", move, ref

    def still_checked(self, row: dict, text: str) -> bool | None:
        """Is what this item was filed for still there (stillfound.py `finding_stands`)? False only when that is known: the
        doctor or the event bus says it is over, or no check filed the item. None when this tick can't tell, also for one
        that a check may have filed and that names no finding to ask about. A replacement does not make a fault go away:
        two tickets on a real one were dropped with nothing checked, and it stood for 80 hours (found 2026-12-22)."""
        key, title = str(row.get("key") or ""), str(row.get("name") or "")
        # The first tickets it reads are counted apart: the stopped tickets' cards have a number of their own.
        others = self.__dict__.setdefault("_named_issues", {})
        self._named_issues = self.__dict__.setdefault("_idle_named", {})
        try:
            stands = self.finding_stands(key, title, text, most=FOUND_READS)
        finally:
            self._named_issues = others
        if stands is not False:
            return stands
        by_check = self.a_checks(row, text)
        asked = workorder.from_bus(key) or schedroute.IDENTITY_RE.fullmatch(key) or stillfound.sources(text) or by_check is None and key.startswith("unstick/")
        return False if by_check is False or asked else None

    def a_checks(self, row: dict, text: str) -> bool | None:
        """Is it a doctor's or an alert's? None when that can't be told: one
        VECTOR filed again has its own key, not the finding's."""
        key = str(row.get("key") or "")
        source = next((line["source"] for line in reversed(self.tracker_lines) if line["key"] == key), "")
        if "/event/" in key or _DOCTOR.fullmatch(source) or _DOCTORS.search(f"{row.get('name')}\n{text}"):
            return True
        return False if source and not key.startswith("unstick/") else None

    def refiled_as(self, key: str, seen: tuple = ()) -> tuple:
        """(reference, `open`, `completed`, `cancelled`, `stopped`, `none` or `unread`)
        of the item VECTOR filed under this key, from the broker's `refiles`
        (open, being worked on, or closed). A broker from before that list
        names only the open ones: any other is not known then. One that
        was itself replaced is followed, unless that left a part for later:
        it is `stopped` then, or when VECTOR gave it up, and the lead decides."""
        projects = [p for p in (self.docs.get("plane") or {}).get("projects") or [] if isinstance(p, dict) and isinstance(p.get("identifier"), str)]
        found = [(row.get("group"), str(row.get("ref") or "")) for p in projects for row in p.get("refiles") or [] if isinstance(row, dict) and row.get("key") == key]
        found += [("open", f"{p['identifier']}-{row['sequence_id']}") for p in projects for row in p.get("backlog") or []
                  if isinstance(row, dict) and row.get("key") == key and isinstance(row.get("sequence_id"), int)]
        for group in ("open", "completed", "cancelled"):
            ref = next((ref for how, ref in found if how == group and ref), "")
            item = self.item_of(ref) if ref else ""
            if ref and self.tries_unread(item):
                return ref, "unread"
            if ref:
                # That one may have been dropped in its turn.
                move = self.dropped(self.newest_line(item))
                if move is not None and move["refile"] and move["refile"] not in (key, *seen) and not left_for_later(move["why"]):
                    return self.refiled_as(move["refile"], (*seen, key))
                if move is not None and (group == "open" or group == "completed" and left_for_later(move["why"])):
                    return ref, "stopped"
                return ref, group
        return "", "none" if self.plane_listed_whole() and all(isinstance(p.get("refiles"), list) for p in projects) else "unread"

    def ending(self, ref: str) -> bool:
        """Does an update of this very tick move the open item with this
        reference on (a merge, a card)? The lead's decline is none: it cannot
        cancel what VECTOR filed in a ticket's place (`lead_never_cancels`)."""
        rows = [row for project in (self.docs.get("plane") or {}).get("projects") or [] if isinstance(project, dict)
                for row in [*(project.get("backlog") or []), *(project.get("items") or []), *(project.get("refiles") or [])]
                if isinstance(row, dict) and ref in (row.get("ref"), f"{project.get('identifier')}-{row.get('sequence_id')}")]
        # An update names its item by its id, its creation key or its reference (broker `parse_plane_updates`).
        names = {f"ref:{ref}", self.item_of(ref), *(row.get("id") for row in rows), *(f"key:{row['key']}" for row in rows if row.get("key"))} - {"", None}
        return any(u["item"] in names and str(u.get("state") or "") not in ("", trackerclose.BACKLOG, "group:unstarted") for u in self.ticket_updates["plane"])

    def uncross_idle(self) -> None:
        """Last of all: steps after `free_idle` may have moved on what an
        item was to be closed as replaced by (a card, a queued item that
        never starts). That item is left for the next tick, or both close."""
        for row, idle in getattr(self, "idle_found", None) or []:
            if idle.get("way") != "close" or not self.ending(idle["by"]["ref"]):
                continue
            kept = [u for u in self.ticket_updates["plane"] if u["item"] != row["id"] or not u["key"].startswith("replaced/")]
            if len(kept) < len(self.ticket_updates["plane"]):
                self.groom_report.append(f"{row['ref']} is not closed as replaced now: {idle['by']['ref']} is moved on in this same tick.")
            self.ticket_updates["plane"][:], idle["way"] = kept, "unread"

    def item_of(self, ref: str) -> str:
        """The id of the item with this reference, from the ledger of its GitHub copies, or '' when it never had one."""
        return next((line["item"] for line in reversed(self.ticket_lines["plane"]) if line["ref"] == ref), "")

    @staticmethod
    def item_text(row: dict) -> str | None:
        """What the item says now, to see who asked for it, or None: the
        broker reads it for a system item a ghost holds (`held_html`). Never
        its GitHub copy's: someone may have written on the item since."""
        text = next((row[k] for k in ("description_html", "held_html") if isinstance(row.get(k), str)), None)
        return None if text is None or row.get("truncated") or row.get("held_cut") else f"{row.get('name') or ''}\n{text}"

    def someones(self, row: dict, text: str) -> str:
        """Why code may not close it, in words, or '': the rule the lead's
        own decline is held to. A ticket VECTOR filed again (`unstick/`) is a
        machine's too; its text still names the owner when it came from him."""
        key = str(row.get("key") or "") if row.get("system") else ""
        return self.lead_never_cancels(f"finding/{key}" if key.startswith("unstick/") else key, text, {**row, "project_ref": row["project"]})

    def free_idle(self, source, found: list, updates: list, lead: str) -> dict:
        """What becomes of each item a ghost is idle on, the most wanted
        first: {what: how many}, and at most one update each. `found`: [(row,
        `idle_ghost`'s answer)]. All of them each tick, no number of our own:
        the step that writes to the tracker sends them after everything else,
        for as long as it has, and the rest go the next tick
        (scripts/tickets_tick.py `_turn`). The lead's list takes only what
        the lead can read there (LEAD_READS): past that they would bury what
        else waits, and the list is read oldest first, not best first. What
        VECTOR gave up comes after everything else, whatever its priority: a
        decision on it was made once, and on 2026-12-23 those were 154 of the
        335 for the lead. A key
        holds the day where the same thing may have to be said again: one
        whose comment landed without its change. With the switch off they are
        sorted and counted, and nothing is written."""
        account, done = self.shared_account(source), {}
        day = self.now.strftime("%Y%m%d")
        room = LEAD_READS - len(self.lead_lane_items(text=False)) - sum(triage.label(triage.LEAD) in row["labels"] for row in self.aside_rows())
        told = {update["item"] for update in updates if update.get("assignee") or update.get("lane") or update.get("state")}      # another step moves it on this tick
        given: list = []
        # (`given` fills while the first list is gone through, and comes after it.)
        for row, idle in itertools.chain(sorted(found, key=lambda f: (_ORDER.get(str(f[0].get("priority")), 4), f[0]["sequence_id"])), given):
            if idle["started"] or row["id"] in told:
                continue
            if not idle["sure"]:
                done["unread"], idle["way"] = done.get("unread", 0) + 1, "unread"
                continue
            way, move, words = self.idle_way(row, idle)
            if way == "lead-given" and not idle.get("last"):
                idle["last"] = True
                given.append((row, idle))
                continue
            if way.startswith("lead") and account:
                way, room = (way, room - 1) if room > 0 else ("later", room)
            done[way] = done.get(way, 0) + 1
            idle["way"] = way
            if way == "close":
                idle["by"] = {"ref": words, "title": self.title_of(words)}
                if (self.docs.get("plane") or {}).get("if_wanted") is not True:
                    continue            # a broker that can't look at the replacement once more: someone may cancel it before the update lands
            if not account or way not in ("free", "close", "done", "part", "look") and not way.startswith("lead"):
                continue
            copy, seen = idle["copy"], self.as_read(row)          # someone may change it before the update lands
            if copy is None:
                updates.append(self.stray_update(row, idle, way, account, lead, seen, day))
                continue
            where = f"{copy['repo']}#{copy['issue']}"
            link = self.links.of(copy["repo"], copy["issue"])
            had = (f"{self.ghosts_named(idle['ghosts'])} had this and no longer works on it: its GitHub copy {where} was closed without a merge, no run "
                   f"works on it and no pull request is open for it. Last worked on: {idle['since'].strftime('%Y-%m-%d')}.")
            if way == "close":
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"replaced/{copy['repo']}/{copy['issue']}/{day}",
                    f"Closed as replaced by {words}: {self.dropped_words(copy)} The work goes on there. {had} If something here is still missing there, open "
                    "this again: it then waits in the backlog like any other item.",
                    [{"title": words, "url": self.cfg.plane.item_url(words, self.web[source.kind])}, *link], "group:cancelled", account, lead, if_unchanged=seen,
                    if_wanted=words))
            elif way == "done":
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"idledone/{copy['repo']}/{copy['issue']}/{day}",
                    f"Done already. {words} "
                    f"{self.ghosts_named(idle['ghosts'])} had this. If something is still missing, open this again.",
                    link, "group:completed", account, lead, if_unchanged=seen))
            elif way == "part" and idle["behind"]:
                # Said once. Nothing else changes: the ghost stays on until what is left has ended, and then this looks again.
                # One that `open_again` put back has its comment.
                if not any((entry["item"], entry["behind"]) == (row["id"], idle["behind"]) for entry in too_early()):
                    updates.append(trackers.update(row["id"], row["project_id"], f"idlepart/{copy['repo']}/{copy['issue']}/{idle['behind'][0]}", words, link, "", "", lead,
                                                   blocked_by=self.behind_own(row, idle["behind"]), if_unchanged=seen))
            elif way == "part":
                updates.append(trackers.update(row["id"], row["project_id"], f"idlepart/{copy['repo']}/{copy['issue']}/{day}", f"{words} {had}", link, "", account, lead, if_unchanged=seen))
            elif way == "look":
                # Said once. A tracker with no such state: it stays where it is, with its ghost, so nothing starts it again.
                state = self.review_state(row)
                updates.append(trackers.update(row["id"], row["project_id"], f"idlelook/{copy['repo']}/{copy['issue']}", words, link, state, account if state else "", lead, if_unchanged=seen))
            elif way.startswith("lead"):
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"idlelead/{copy['repo']}/{copy['issue']}/{day}",
                    f"On the lead's list: {''.join(part + ' ' for part in (self.dropped_words(copy), words) if part)}The lead decides whether anything here is still wanted. {had}",
                    link, "", "", lead, triage.label(triage.LEAD), if_unchanged=seen))
            else:
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"idle/{copy['repo']}/{copy['issue']}/{day}",
                    f"{had} The ghost comes off" + (", so the lead reads this item again like any other in the backlog." if move is None else "; the list it is on stays."),
                    link, "", account, lead, if_unchanged=seen))
        return done

    def stray_update(self, row: dict, idle: dict, way: str, account: str, lead: str, seen: str, day: str) -> dict:
        """The update for an item only accounts the register does not know
        have, that never had a GitHub copy (`stray`): to the lead's list
        first, and once there the account comes off, to the shared one."""
        names = self.ghosts_named(idle["ghosts"])
        had = (f"{names} has this, an account the ghost register does not know (business.yml `tickets.plane.ghosts`), so no ghost works on it. "
               "It never had a GitHub copy, and no person gave it to that account.")
        if way.startswith("lead"):
            return trackers.update(row["id"], row["project_id"], f"idlelead/plane/{row['id']}/{day}",
                                   f"On the lead's list: {had} The lead decides whether anything here is still wanted.",
                                   [], "", "", lead, triage.label(triage.LEAD), if_unchanged=seen)
        return trackers.update(row["id"], row["project_id"], f"idle/plane/{row['id']}/{day}",
                               f"{had} The account comes off; the list it is on stays.", [], "", account, lead, if_unchanged=seen)

    def title_of(self, ref: str) -> str:
        """The title the tracker has for this item, or the one VECTOR filed it with; '' when neither is read."""
        projects = [p for p in (self.docs.get("plane") or {}).get("projects") or [] if isinstance(p, dict)]
        named = [row.get("name") for p in projects for row in p.get("backlog") or [] if isinstance(row, dict) and f"{p.get('identifier')}-{row.get('sequence_id')}" == ref]
        keys = {row.get("key") for p in projects for row in p.get("refiles") or [] if isinstance(row, dict) and row.get("ref") == ref}
        named += [line["item"]["title"] for line in reversed(self.tracker_lines) if line["key"] in keys]
        return prompts.one_line(str(next(filter(None, named), "")), 200)

    # ------------------------------------------------- VECTOR's own drop

    def newest_line(self, item: str) -> dict | None:
        """The ledger line of the item's newest GitHub copy, open or closed."""
        return next((line for line in reversed(self.ticket_lines["plane"]) if line["item"] == item), None)

    def newest_copy(self, item: str) -> dict | None:
        """The item's newest GitHub copy, when it is closed and a tick of ours wrote its line."""
        copy = self.newest_line(item)
        return copy if copy is not None and self.copy_closed(copy) and self.lead_line_ok(copy) else None

    def dropped(self, copy: dict | None) -> dict | None:
        """VECTOR's drop that closed this copy, when it left the item itself
        as it was, its filing anew from the pile (`piled`), or its close from
        a card (`carded`); None for any other
        ending, and for a drop that put its narrower words on the item (`home`)."""
        move = next((l for l in reversed(self.unstick_ok()) if (l["repo"], l["issue"]) == (copy["repo"], copy["issue"])), None) if copy else None
        if move is not None and move["move"] == "drop":
            return None if move["home"] else move
        return self.piled(copy) or self.carded(copy)

    def piled(self, copy: dict | None) -> dict | None:
        """The lead's filing of this copy as a tracker item of its own, in the
        shape of a drop: a copy that waited a day with nobody on it was filed
        again under `pile/<repository>/<issue>` and closed, and the item it
        came from was left as it was (12 of the 129 found on 2026-12-23)."""
        line = self.pile_lines().get(f"pile/{copy['repo']}/{copy['issue']}") if copy else None
        return {"at": line["at"], "why": "it had waited a day with nobody on it", "refile": line["key"], "title": line["item"]["title"],
                "move": "drop", "home": False} if line is not None and self.lead_line_ok(line) else None

    def pile_lines(self) -> dict:
        """{key: its newest ledger line} of what the lead filed from the pile."""
        if "_pile_lines" not in self.__dict__:
            self._pile_lines = {line["key"]: line for line in self.tracker_lines if line["key"].startswith("pile/")}
        return self._pile_lines

    def last_said(self, copy: dict) -> str | None:
        """The last word on this copy by the system or someone of the
        organization, for the lead: '' when there is none, None when it was
        not read (past SAID_READS a tick, or no answer). Only with the switch on."""
        if not self.frees():
            return ""
        key = (copy["repo"], copy["issue"])
        kept = self.__dict__.setdefault("_last_said", {})
        if key not in kept:
            if len(kept) >= SAID_READS:
                return None
            try:
                said = [c for c in self.gh.comments(self.org, *key) if (c.get("user") or {}).get("login") in (self.cfg.bot_login, ACTIONS_BOT) or self.cfg.opened_by_ours(c)]
                text = prompts.one_line(re.sub(r"<!--.*?-->", " ", str(said[-1].get("body") or ""), flags=re.S), 500) if said else ""
                kept[key] = f"No ledger says how {copy['repo']}#{copy['issue']} ended; its last comment: \"{text}\"" if text else f"No ledger says how {copy['repo']}#{copy['issue']} ended."
            except GitHubError:
                kept[key] = None
        return kept[key]

    def written_again_at(self, item):
        """When the item's newest GitHub copy was closed to be written again by one family (unstickplan `write_again`), or None."""
        copy = self.newest_copy(item) if item else None
        move = next((l for l in reversed(self.unstick_ok()) if (l["repo"], l["issue"]) == (copy["repo"], copy["issue"])), None) if copy else None
        return move["at"] if move is not None and move["class"] == "one_writer" else None

    def carded(self, copy: dict | None) -> dict | None:
        """The newest close of this copy from a card (the Choices ledger), in
        the shape of a drop that filed nothing: someone ended this try, with a
        reason (docs/sessions.md, "Closing a card"). None without one."""
        line = next((l for l in reversed(self.card_closes(copy)) if self.lead_line_ok(l)), None) if copy and self.copy_closed(copy) else None
        return None if line is None else {"at": line["at"], "why": line["brief"] or "", "refile": "", "title": "", "move": "drop", "home": False,
                                          "from_card": prompts.one_line(choices_mod.close_words(line["kind"], line["brief"], line["by"]), 500)}

    def card_closes(self, copy: dict) -> list:
        """The Choices lines that closed this copy, oldest first. Looked up, not searched: a tick asks this of every item's every copy."""
        if "_card_closes" not in self.__dict__:
            self._card_closes: dict = {}
            for line in self.choice_lines:
                if line["kind"] in choices_mod.CLOSE_KINDS:
                    self._card_closes.setdefault((line["repo"], line["issue"]), []).append(line)
        return self._card_closes.get((copy["repo"], copy["issue"]), [])

    def done_already(self, copy: dict) -> bool | None:
        """Was this copy closed by the system as completed (trackerclose `landed`)? One the lead only moved to the tracker never
        comes here (`piled`). None when it was not read:
        past DONE_READS new ones a tick, or GitHub did not answer. Read only
        with the switch on, when something comes of it."""
        key = (copy["repo"], copy["issue"])
        if not self.frees():
            return False
        if key not in self.copy_done:
            if self.done_reads >= DONE_READS:
                return None
            self.done_reads += 1
            try:
                issue = self.gh.issue(self.org, *key)
                self.copy_done[key], self.copy_said[key] = trackerclose.landed(issue, self.cfg.bot_login), issue
            except GitHubError:
                self.copy_done[key] = None
        return self.copy_done[key]

    # ------------------------------------------------- done, but the whole of it?

    def left_of(self, copy: dict) -> dict:
        """{key: (title, not handed over yet)} of what VECTOR's moves on this copy left for a ticket of its own (`unstickplan`),
        each rest once. What a drop filed again is not here: the copy was given up then."""
        card, out, titled = (copy["repo"], copy["issue"]), {}, []
        filed = {line["key"] for line in self.tracker_lines} | set(self.open_keys())
        for line in self.unstick_ok():
            if (line["repo"], line["issue"]) != card or line["move"] == "drop" or not line["title"]:
                continue
            key = self.key_filed(line.get("rest") or unstick.rest_of(titled, line["title"]) or unstick.refile_key(*card, follow=len(titled) + 1))
            titled.append(line)
            out.setdefault(key, (line["title"], line.get("left") is not None and key not in filed))
        return out

    def not_done_of(self, copy: dict, seen: tuple = ()) -> tuple | None:
        """([what of the copy's ticket is not known to be done, by title], [the open tickets that hold it], [the tickets that did
        some of it]), or None when this tick can't tell. A rest that was done was maybe narrowed in its turn: that one's rest counts too."""
        still = {row["key"]: str(row.get("ref") or "") for project in (self.docs.get("plane") or {}).get("projects") or [] if isinstance(project, dict)
                 for row in project.get("refiles") or [] if isinstance(row, dict) and row.get("group") == "open"}
        still.update({row["key"]: ref for ref, row in self.open_refs_of()})
        missing, held, did = [], [], []
        for key, (title, waits) in self.left_of(copy).items():
            if key in seen:
                continue
            if key in still:
                missing.append(title)
                held.append(still[key])
                continue
            if waits or not self.plane_listed_whole():
                return None                     # it gets its own ticket in a moment, or may be open past the list's end
            how = self.rest_ended(key)
            if how is None:
                return None                     # the tracker's answer doesn't say: until 2026-12-26 that counted as decided, and closed ticket 1968 twice
            item, group, ref = how
            if group != "completed":
                missing.append(title)
                continue
            newest = self.newest_line(item)
            more = self.not_done_of(newest, (*seen, key)) if newest is not None else ([], [], [])
            if more is None:
                return None
            missing, held, did = missing + more[0], held + more[1], [*did, ref, *more[2]]
        return missing, list(dict.fromkeys(held)), list(dict.fromkeys(filter(None, did)))

    def rest_ended(self, key: str) -> tuple | None:
        """(its item's id or '', `completed`, `cancelled` or `gone`, its reference or '') of a rest that is not open, or None when the
        tracker's answer doesn't tell: the list of what closed holds the newest 200 alone, and a broker from before `refiles_left` leaves the rests
        out of `refiles`."""
        doc = self.docs.get("plane") or {}
        found = next(((item, row["group"], row["ref"]) for item, row in (trackerclose.closed_items(doc) or {}).items() if row["key"] == key), None)
        if found is not None:
            return found
        projects = [project for project in doc.get("projects") or [] if isinstance(project, dict)]
        row = next((row for project in projects for row in project.get("refiles") or [] if isinstance(row, dict) and row.get("key") == key), None)
        if row is not None and row.get("group") in ("completed", "cancelled"):
            item = next((line["item"] for line in self.ticket_lines["plane"] if line.get("ref") == row.get("ref")), "")
            return item, row["group"], str(row.get("ref") or "")
        return ("", "gone", "") if row is None and doc.get("refiles_left") is True and all(isinstance(project.get("refiles"), list) for project in projects) else None

    def open_refs_of(self) -> list:
        """[(reference, row)] of the tracker's open items the system filed."""
        return [(f"{project.get('identifier')}-{row['sequence_id']}", row) for project in (self.docs.get("plane") or {}).get("projects") or [] if isinstance(project, dict)
                for row in [*(project.get("backlog") or []), *(project.get("items") or []), *(project.get("by_bot") or [])]
                if isinstance(row, dict) and row.get("key") and isinstance(row.get("sequence_id"), int)]

    def done_way(self, row: dict, copy: dict) -> tuple:
        """(`done`, `part`, `look`, `lead-rest`, `lead-proof` or `unread`, the comment's words, the open tickets it waits for) for
        an item whose copy was closed as done. `row`: its row in the backlog's list. The words of `done` name what did it."""
        found = self.not_done_of(copy)
        if found is None:
            return "unread", "", []
        missing, held, did = found
        issue = self.copy_said.get((copy["repo"], copy["issue"])) or {}
        text = self.item_text(row)
        if text is None and str(issue.get("body") or "").strip():
            text = f"{row.get('name') or ''}\n{issue['body']}"            # the broker reads no text of what a ghost holds: as its copy was filed
        narrow = next((line for line in reversed(self.unstick_ok()) if (line["repo"], line["issue"], line["move"]) == (copy["repo"], copy["issue"], "narrow")), None)
        where = f"{copy['repo']}#{copy['issue']}"
        if held or missing or narrow is not None and not self.left_of(copy):
            lead = not held and text is not None and not self.someones(row, text)
            what = "; ".join(f"\"{prompts.one_line(title, 160)}\"" for title in missing) or "all that this asks for beyond that"
            return "lead-rest" if lead else "part", (f"Only a part of this is done, so it stays open. {where} was closed as done"
                            + (f", and VECTOR had narrowed it to: {prompts.one_line(narrow['done_when'], 400)}" if narrow is not None and narrow["done_when"] else "")
                            + f" What is left: {what}." + (f" That is open as {', '.join(held)}, and this waits for it. When that has ended, this is looked at again." if held else "" if lead else " The lead reads this again like any other in the backlog.")), held
        if trackerclose.done_already(issue, self.cfg.bot_login) and self.asked_by_owner(text or "", row.get("key"), row.get("system") is True):
            return "look", (f"Done, as far as a ghost can tell: please look. {where} was closed because {trackerclose.FOUND_DONE}. You asked for this, so it isn't closed on that "
                            "word alone. If it's what you wanted, close it. If something is missing, write it here and move this to the backlog. Nobody asks you about it."), []
        proof = self.proof_of(copy)
        if proof is None:
            return "unread", "", []
        if not proof:
            return "lead-proof", self.no_proof(copy), []
        return "done", proof + (f" What VECTOR had left over of it is done too: {', '.join(did)}." if did else ""), []

    def proof_of(self, copy: dict) -> str | None:
        """What did a copy that was closed as done, in a sentence that names the merged change or the ticket: '' when nothing names
        one, None when this tick did not read it (past PROOF_READS, or no answer). A ghost that found it done names the changes in
        its evidence, which the reviewer read: only a merged pull request counts, never the copy's own number, a commit, a file or
        a ticket."""
        key, kept = (copy["repo"], copy["issue"]), self.__dict__.setdefault("_proofs", {})
        if key not in kept:
            if len(kept) >= PROOF_READS:
                return None
            try:
                kept[key] = self._proof(*key)
            except GitHubError:
                kept[key] = None
        return kept[key]

    def no_proof(self, copy: dict) -> str:
        """Why a copy closed as done closes nothing (`proof_of` said ''): it names another ticket that doesn't count, or nothing at all."""
        where, short = f"{copy['repo']}#{copy['issue']}", self.__dict__.get("_proof_short", {}).get((copy["repo"], copy["issue"]))
        return f"{where} was closed as done, and " + (short or "nothing names the change or the ticket that did it") + ", so this is not closed on that word."

    def _proof(self, repo: str, number: int) -> str | None:
        where, system = f"{repo}#{number}", (self.cfg.bot_login, ACTIONS_BOT)
        said = [str(c.get("body") or "") for c in self.gh.comments(self.org, repo, number) if ((c.get("user") or {}).get("login") or "") in system]
        twin = next((found.group(1) for body in reversed(said) for found in [heldcopies.LANDED_WITH.search(body)] if found), None)
        if twin:
            # Many were closed so before 2026-12-26 by a rule that let more count: held to today's (heldcopies.py `copy_verdict`).
            state = self.ticket_state(repo, int(twin))
            if state == heldcopies.UNREAD:
                return None
            landed, pull = self.landed_as(repo, int(twin)) if state == heldcopies.DONE else (False, None)
            if landed is None:
                return None
            if not landed or self.own_work(repo, number):
                short = (f"{repo}#{pull} was tests and docs alone" if pull and not landed else "that one did not land itself" if not landed
                         else "this one has work of its own that an earlier run left")
                self.__dict__.setdefault("_proof_short", {})[(repo, number)] = f"it names {repo}#{twin} as the one that did it, but {short}"
                return ""
            return f"{where} asked for the same as {repo}#{twin}, and " + (f"{repo}#{pull}, merged, did that one." if pull else "that one was closed as done.")
        if trackerclose.done_already(self.copy_said.get((repo, number)), self.cfg.bot_login):
            evidence = next((body for body in reversed(said) if body.startswith("Already done:")), "")
            named = dict.fromkeys((found.group(1) or repo, int(found.group(2))) for found in _NAMED.finditer(evidence))
            known, merged = {name.casefold(): name for name in (repo, self.control, *(one["name"] for one in self.included))}, []
            for name, pull in [one for one in named if (one[0].casefold(), one[1]) != (repo.casefold(), number)][:PROOF_NAMED]:
                name = known.get(name.casefold(), "")
                try:
                    if name and self.gh.pull(self.org, name, pull).get("merged_at"):
                        merged.append(f"{name}#{pull}")
                except GitHubError as error:
                    if error.status != 404:         # a ticket's number, or nobody's
                        raise
            return (f"A ghost found nothing left to change for {where}, the reviewer agreed, and the evidence names what did it: {', '.join(merged)}, merged."
                    if merged else "")
        line = next((line for line in reversed(self.merged_lines) if (line["repo"], line["issue"]) == (repo, number)), None)
        if line is not None:
            return f"{repo}#{line['pr']} did {where} and is merged."
        merged = [f"{pull['repo'].rpartition('/')[2]}#{pull['number']}" for pull in self.gh.closing_pulls(self.org, repo, number) if pull.get("merged_at")]
        return f"{' and '.join(merged)} did {where} and {'are' if len(merged) > 1 else 'is'} merged." if merged else ""

    def behind_own(self, row: dict, refs: list) -> list:
        """Of these tickets, the ones of the item's own project: the tracker knows a relation only there."""
        return [ref for ref in refs if ref.startswith(f"{row['project']}-") and ref != row.get("ref")]

    # ------------------------------------------------- closed too early, once

    def open_again(self, source, updates: list, lead: str) -> None:
        """The tickets this closed too early on 2026-12-26 (`TOO_EARLY`, taken from the plans of those rounds) go back to where they
        were, once, with one comment. Only one that is still closed and was last changed by the round that closed it: what a person or
        VECTOR touched since stays as they left it."""
        closed = trackerclose.closed_items(self.docs.get(source.kind)) if source.kind == "plane" and self.shared_account(source) else None
        opened, left = [], []
        for entry in too_early() if closed is not None else []:
            row, copy = closed.get(entry["item"]), entry["copy"]
            if row is None:
                continue                            # open again, or not in the tracker's list
            at = _time(row["updated_at"])
            if row["group"] != "completed" or at is None or not _time(entry["at"]) <= at <= _time(entry["until"]):
                left.append(entry["ref"])
                continue
            opened.append(entry["ref"])
            held = entry["behind"]
            updates.append(trackers.update(
                entry["item"], entry["project"], f"tooearly/{copy.replace('#', '/')}" + (f"/{entry['time']}" if entry.get("time") else ""),
                f"Closed too early on Dec 26: only a part was done. What is left: {entry['left']}."
                + (f" That is open as {', '.join(held)}, and this waits for it." if held else " The lead reads this again like any other in the backlog."),
                (), entry["state"], (self.tracker_account(source, {"id": entry["ghost"]}) if held else "") or self.shared_account(source), lead,
                blocked_by=self.behind_own({"project": entry["ref"].rpartition("-")[0]}, held), if_unchanged=row["updated_at"]))
        if opened:
            self.groom_report.append(f"Opened again, as only a part of them was done when they closed on 2026-12-26: {', '.join(opened)}.")
        if left:
            self.groom_report.append(f"Closed on a part on 2026-12-26 and changed by someone since, so left as they are: {', '.join(left)}.")

    def review_state(self, row: dict) -> str:
        project = self.cfg.plane.project(row["project"]) if self.cfg.plane is not None else None
        return (project.states.get("review") or "") if project is not None else ""

    def drop_unread(self, copy: dict) -> bool:
        """Is a move on this copy, or its close from a card, in the ledger whose run could not be checked? Then how it ended is not known."""
        return any((l["repo"], l["issue"]) == (copy["repo"], copy["issue"]) and not self.lead_line_ok(l) for l in self.unstick_lines) \
            or any(not self.lead_line_ok(l) for l in self.card_closes(copy)) \
            or any(not self.lead_line_ok(l) for l in [self.pile_lines().get(f"pile/{copy['repo']}/{copy['issue']}")] if l is not None)

    def dropped_words(self, copy: dict) -> str:
        """What VECTOR did with it, in two sentences, from its own ledger line."""
        move = self.dropped(copy)
        if move is None:
            return ""
        if move.get("from_card"):
            return f"{copy['repo']}#{copy['issue']} was ended on {move['at']:%Y-%m-%d}. {move['from_card']}" + ("" if move['from_card'].endswith(".") else ".")
        said = f"VECTOR closed {copy['repo']}#{copy['issue']} on {move['at']:%Y-%m-%d}: {prompts.one_line(move['why'], 500)}"
        if not move["refile"]:
            return said + " It filed nothing in its place."
        ref, group = self.refiled_as(move["refile"])
        after = self.dropped(self.newest_line(self.item_of(ref))) if group in ("stopped", "cancelled") else None
        return said + f" It filed \"{prompts.one_line(move['title'], 200)}\" in its place" + {
            "open": f": {ref}, still open.", "completed": f": {ref}, which is done.", "cancelled": f": {ref}, which was cancelled.", "stopped": f": {ref}, which it stopped too.",
            "none": ", which the tracker no longer has."}.get(group, ".") + (
                f" Its reason for stopping that one: {prompts.one_line(after['why'], 500)}" if after is not None else "")

    def last_drop(self, item: str) -> dict | None:
        """VECTOR's newest drop of any of this item's copies: the lead's
        decisions from before it hold no longer, whatever was tried after."""
        return next(reversed(self.drops(item)), None)

    def asked_from(self, item: str, freed: bool = False) -> datetime | None:
        """The moment before which no yes counts, though given after its last try ended: when the lead was first told of such ends
        (`told_from`), for an item whose newest copy VECTOR dropped or whose end no ledger knows. None for any other."""
        told = self.told_from() if self.frees() or freed else None
        copy = self.newest_copy(item) if told is not None else None
        return told if copy is not None and (self.dropped(copy) is not None or self.left_cast(copy)) else None

    def ended(self, item: str) -> dict | None:
        """{"at"}: from when on the lead's answers on this item count, or None when all do."""
        moments = [(self.last_drop(item) or {}).get("at"), self.asked_from(item)] if self.frees() else []
        moments = [found for found in (*moments, self.part_off_at(item)) if found is not None]
        return {"at": max(moments)} if moments else None

    def drops(self, item: str) -> list:
        """Each of VECTOR's drops of this item's copies, oldest first."""
        return sorted((move for line in self.ticket_lines["plane"] if line["item"] == item and self.lead_line_ok(line) for move in [self.dropped(line)] if move),
                      key=lambda move: move["at"])

    def last_try_unread(self, item: str) -> bool:
        """Could this tick not tell how each of the item's tries ended (its ledger line's run, or VECTOR's, could not be checked)? Then
        no decision on it is taken, told or asked for. Never with the switch off."""
        return self.frees() and self.tries_unread(item)

    def tries_unread(self, item: str) -> bool:
        return any(not self.lead_line_ok(line) or self.drop_unread(line) for line in self.ticket_lines["plane"] if line["item"] == item)

    def since_drop(self, item, lines: list, freed: bool = False) -> list:
        """The lead's decisions that still hold for this tracker item: the
        first on each key since VECTOR last dropped its copy. A yes from
        before that try does not answer whether to try again. None while that
        cannot be told. With the switch off an earlier one holds as it always
        did, unless a later one was made while it was on: the latest counts.
        Where policy.yml names the moment it was switched on, an answer from
        before it was given without knowing of that try: the lead said yes to
        56 of the old cast's items on 2026-12-23, ticket 359 among them, which
        had been split into three tickets. A no stands. None from before a
        part of it was cancelled does (agentlib/cancelledparts.py)."""
        if not lines or not isinstance(item, str):
            return lines
        off = self.part_off_at(item)
        lines = [line for line in lines if off is None or line["at"] > off]
        if self.last_try_unread(item):
            return []
        drops = [move["at"] for move in self.drops(item)]
        kept = [line for line in lines if not drops or line["at"] > drops[-1]]
        told = self.asked_from(item, freed)
        if told is not None:
            kept = [line for line in kept if line["at"] >= told or line["decision"] == "decline"]
        while drops and not kept and not self.frees() and not freed:
            drops.pop()
            kept = [line for line in lines if not drops or line["at"] > drops[-1]]
        return [line for n, line in enumerate(kept) if line.get("key") not in [other.get("key") for other in kept[:n]]]

    def dropped_said(self, row: dict) -> str:
        """In front of the text the lead decides from, on an item whose newest copy VECTOR dropped, or closed with no ledger saying why."""
        copy = self.newest_copy(row.get("id")) if self.frees() else None
        move = self.dropped(copy)
        if move is None:
            merged = copy is None or any((line["repo"], line["issue"]) == (copy["repo"], copy["issue"]) for line in self.merged_lines)
            said = "" if merged else self.last_said(copy)
            return (f"THIS WAS TRIED BEFORE. {said} Decline it when that says it is done, or split or filed again elsewhere. What it asked: ") if said else ""
        later = left_for_later(move["why"]) if move["refile"] else ""
        return (f"THIS WAS TRIED AND STOPPED. {self.dropped_words(self.newest_copy(row['id']))} "
                + (f"Left for later: \"{prompts.one_line(later, 400)}\" " if later else "")
                + "Decline it when that covers it or the reason still holds; accept it only when it asks for something that is still wanted and is in "
                  "neither. What it asked: ")

    def triage_standing(self, key: str, freed: bool = False) -> dict | None:
        """The lead's decision on this key that still holds: the first one, as
        ever; for a tracker item on its list (`plane/<item id>`), the first
        since its last try was dropped. `freed`: as it is with the switch on,
        so what is counted before is what happens after."""
        lines = [line for line in self.triage_lines if line["key"] == key and self.lead_line_ok(line)]
        lines = [line for line in lines if not self.proof_fell(line)] if key.startswith("plane/") else lines
        lines = self.since_drop(key[len("plane/"):], lines, freed) if key.startswith("plane/") else lines
        return lines[0] if lines else None

    def triage_told(self, line: dict, said: str = "") -> str:
        """The key the tracker hears a decision under: another for a second one, or the broker takes it for the first."""
        first = next(l for l in self.triage_lines if l["key"] == line["key"])
        return f"triage/{said or line['decision']}" + ("" if first is line else f"/{line['at']:%Y%m%d%H%M}")

    def ghosts_named(self, ids: list) -> str:
        return " and ".join(dict.fromkeys(self.ghost_name({"id": ghost}) or ghost for ghost in ids))

    def unknown_accounts(self) -> dict:
        """{account: how many open items it holds that nobody works on}, the most first: bots' accounts the register does not know."""
        held: dict = {}
        for _row, idle in getattr(self, "idle_found", None) or []:
            for name in dict.fromkeys(idle["unknown"]):
                held[name] = held.get(name, 0) + 1
        return dict(sorted(held.items(), key=lambda one: (-one[1], one[0])))

    def say_unknown(self) -> None:
        """One line a tick on the accounts the register does not know."""
        held = self.unknown_accounts()
        if held:
            count = len([1 for _row, idle in self.idle_found if idle["unknown"]])
            self.groom_report.append(
                f"{count} open item{'s are' if count != 1 else ' is'} on accounts the ghost register (business.yml `tickets.plane.ghosts`) does not know: "
                + ", ".join(f"{name} ({n})" for name, n in held.items())
                + ". Such an account counts as nobody's: " + ("each goes the way of an item a ghost let go." if self.frees_idle else "with `groom.free_idle` on, each goes the way of an item a ghost let go."))

    def idle_ways(self) -> dict:
        """{what becomes of it: the items}, all of them, by number."""
        out: dict = {}
        for row, idle in sorted(getattr(self, "idle_found", None) or [], key=lambda f: f[0]["sequence_id"]):
            out.setdefault(idle.get("way") or "moved", []).append(row["ref"])
        return out

    def idle_ghosts_feed(self) -> dict:
        """For the shift doctor's `idle_ghost` check: how many, whether the
        ghost is taken off here, and the longest idle ones."""
        found = getattr(self, "idle_found", None)
        if found is None:
            return {}
        rows = sorted(found, key=lambda f: (f[1]["since"], f[0]["ref"]))
        return {"count": len(rows), "long": len([1 for _row, idle in rows if self.now - idle["since"] > LONG and idle.get("way") not in _WAIT]),
                "waits": len([1 for _row, idle in rows if idle.get("way") in _WAIT]), "frees": self.frees_idle,
                "unknown": {"count": len([1 for _row, idle in rows if idle["unknown"]]), "accounts": list(self.unknown_accounts().items())[:NAMED]},
                "items": [{"ref": row["ref"], "ghost": ", ".join(idle["ghosts"]), "since": markers.iso(idle["since"]),
                           "copy": f"{idle['copy']['repo']}#{idle['copy']['issue']}" if idle["copy"] else ""} for row, idle in rows if idle.get("way") not in _WAIT][:NAMED],
                "replaced": [{"ref": row["ref"], "title": prompts.one_line(str(row.get("name") or ""), 200), "by": idle["by"]["ref"], "by_title": idle["by"]["title"]}
                             for row, idle in rows if idle.get("way") == "close"][:NAMED]}


def _time(text) -> datetime | None:
    """A tracker's time (it may carry fractions of a second), or None."""
    try:
        found = datetime.fromisoformat(str(text or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)
