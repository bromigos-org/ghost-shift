"""Tickets the size check held as the same as another one, and what ends that
hold (docs/how-it-works.md, "A ticket held as a copy").

Until 2026-12-23 nothing ended it: the start label came off, and only a
person putting it back started the ticket again. 31 tickets stood so that
day. The other ticket of 10 had been closed undone, of 3 it had landed, and
13 were hand-off cards' tickets held as a copy of the very ticket their card
stands for.

Only an open ticket holds another one (`copy_candidate`). A look-alike that
is closed already holds nothing: the ticket starts, and its run is told of the
closed one (`closed_alike`; work.py `closed_alike_words`). Until 2026-12-26 it
held too: of 17 tickets held so by one closed as completed, 8 still had real
work, and 6 of the "originals" had only been moved into the tracker.

So every tick asks what became of the other ticket:

    it landed (closed as done)            the held one closes as done by it;
                                          one a person asked for starts again
                                          instead, and a ghost checks it, and
                                          so does one with kept work of its
                                          own (`own_work`), or whose original's
                                          change was tests and docs only
    something has it: a run, a queue,     held on
      a pull request, a builder, a
      person, its own parts
    closed undone, gone, or open with     the held one starts again: the
      nothing to start it                 oldest of those held for the same
                                          outcome, the rest behind it
    it is this ticket's own first         this one starts again
      ticket, earlier copy or part

Tickets held on each other, or on one that ended, are one group (`_group`):
one of them works at a time, so two that wait for each other cannot both
stay held, nor both start. At most as many go back a tick as the tick had
places to give. Nothing here is a list of tickets, and nothing a model writes
is read: only labels, ledger lines and how a ticket closed.

A mixin of the planner, with agentlib/sizeplan.py. It changes nothing; what
it decides is an action for act.py (`size_again`, `size_landed`).
"""

from __future__ import annotations

import re
from datetime import timedelta

from . import ghosttickets, markers, mergequeue, protected, reopened, sizecheck, splitparts, trackers, triage
from .github import GitHubError

__all__ = ["GOING", "DONE", "GONE", "RESTING", "HELD", "UNREAD", "HeldCopies", "landed_comment", "LANDED_WITH", "only_words", "MARKER"]

# What became of a ticket: something has it; it landed; it closed undone or
# is not there; open, and nothing will start it; itself held as a copy; not
# known this tick (nothing is decided on it).
GOING, DONE, GONE, RESTING, HELD, UNREAD = "going", "done", "gone", "resting", "held", "unread"
UNDONE_REASONS = ("not_planned", "duplicate")
MARKER = "<!-- agent-copy-landed of={of} -->"
LANDED_WITH = re.compile(r"<!-- agent-copy-landed of=([1-9][0-9]{0,8}) -->")
# The key of an item that carries on another ticket: a builder's hand-off
# card (planner `for_builder`) and VECTOR's re-files (agentlib/unstick.py).
_FIRST_KEY = re.compile(r"(?:builder|unstick)/([A-Za-z0-9._-]{1,45})/([1-9][0-9]{0,8})(?:/.*)?")
# The same, in the words the card adds to the ticket (for an item the tracker did not list).
_FIRST_WORDS = re.compile(r"^([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8}) needs \S+ changed, and (?:a|no) ghost ", re.M)

# A ticket of these kinds asks for tests or for words: a change of those alone is all of it.
_WORDS_KINDS = ("docs", "test", "research")
_KIND = re.compile(r"\bKind:\**[ \t]*([a-z-]+)", re.I)


def only_words(paths) -> bool:
    """Are these files tests and docs alone: a test, a file under `docs/`, or a page at the top of the repository?"""
    return bool(paths) and all(protected.is_test_path(p) or protected.is_test_config(p) or "docs" in p.split("/")[:-1]
                               or "/" not in p and p.lower().endswith((".md", ".rst", ".txt")) for p in paths)


def _labels(item: dict) -> set:
    return {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}


def landed_comment(of: int, pr: int | None, ready_label: str) -> str:
    """What a held ticket is told when it closes with the one it copies."""
    return (f"Closed as done: #{int(of)}, which asks for the same outcome, " + (f"landed with #{int(pr)}." if pr else "was closed as done.")
            + f" If something of this one is still missing, reopen it and put `{ready_label}` back on: it then starts as it is.\n\n" + MARKER.format(of=int(of)))


class HeldCopies(reopened.Reopened):
    """Mixed into the planner: `self` is a `_Planner`."""

    def copies_init(self) -> None:
        self.reopened_init()
        self.copies_back: set[tuple[str, int]] = set()      # started again this tick
        self._hold_lines: dict | None = None
        self._copy_states: dict[tuple[str, int], str] = {}
        self._copy_events: dict[tuple[str, int], list] = {}
        self._copy_landed: dict[tuple[str, int], tuple] = {}

    # ------------------------------------------------------- what is known

    def hold_lines(self) -> dict:
        """{(repository, issue): its Split line} of each ticket whose newest
        decision of the check before its start says it is the same as another.
        Whether a line counts (`lead_line_ok`, which may read its run from
        GitHub) is asked of the ones that are used, not of two months of them."""
        if self._hold_lines is None:
            if not self.split_lines:
                return {}                      # not read yet
            newest = {(line["repo"], line["issue"]): line for line in self.split_lines if line["kind"] == sizecheck.CHECK}
            self._hold_lines = {at: line for at, line in newest.items() if line["outcome"] == "duplicate" and line["block"]["of"]}
        return self._hold_lines

    def check_held(self, name: str, number: int) -> bool:
        """Did the check, by a line that counts, call this ticket a copy last?"""
        line = self.hold_lines().get((name, number))
        return line is not None and self.lead_line_ok(line)

    def first_tickets(self, name: str, number: int) -> set:
        """The tickets of this repository that this one carries on, as its
        tracker item's key names them: a hand-off card's first ticket."""
        items, out = self.items_of(name, number), set()
        if not items:
            return out
        for kind, doc in self.docs.items():
            for project in (doc.get("projects") or []) if isinstance(doc, dict) else []:
                for row in [*(project.get("backlog") or []), *(project.get("by_bot") or [])] if isinstance(project, dict) else []:
                    if isinstance(row, dict) and (kind, row.get("id")) in items:
                        found = _FIRST_KEY.fullmatch(str(row.get("key") or ""))
                        if found and found[1] == name:
                            out.add(int(found[2]))
        issue = self.open_issues.get(name, {}).get(number) or {}
        if ((issue.get("user") or {}).get("login") or "") == self.cfg.bot_login:
            text = str(issue.get("body") or "").replace("\r\n", "\n")
            out |= {int(n) for repo, n in _FIRST_WORDS.findall(text) if repo == name}
        return out - {number}

    def start_label_since(self, name: str, number: int, since=None) -> list:
        """[(put on?, who)] of the start label's changes since then, oldest first."""
        if (name, number) not in self._copy_events:
            ready = self.cfg.label("ready")
            found = [(markers.parse_time(e["created_at"]), e["event"] == "labeled", ((e.get("actor") or {}).get("login") or ""))
                     for e in self.gh.issue_events(self.org, name, number)
                     if e.get("event") in ("labeled", "unlabeled") and (e.get("label") or {}).get("name") == ready and e.get("created_at")]
            self._copy_events[(name, number)] = sorted(found, key=lambda e: e[0])
        return [(on, who) for at, on, who in self._copy_events[(name, number)] if since is None or at >= since]

    def held_as_copy(self, name: str, number: int) -> bool:
        """Is the size check's word what holds this open ticket? Its start
        label came off with that word and nobody put it on since, and no
        other stop, nobody's question and nobody's reopening is on it."""
        line, item = self.hold_lines().get((name, number)), self.open_issues.get(name, {}).get(number)
        if line is None or item is None or self._stops() & _labels(item) or not self.lead_line_ok(line) or self.opened_since(name, number, item, line["at"]):
            return False
        since = self.start_label_since(name, number, line["at"])
        return bool(since) and all(not on and who == self.cfg.bot_login for on, who in since)

    def _stops(self) -> set:
        """The labels that say something has a ticket, or a person is asked about it."""
        return {*(self.cfg.label(key) for key in ("ready", "working", "stuck", "blocked", "builder")), mergequeue.LAB_LABEL, triage.LABELS[triage.OWNER],
                *(lane.label for lane in self.cfg.writers_outside if lane.label)}

    def ticket_state(self, name: str, number: int, closed: dict | None = None) -> str:
        """What became of a ticket (the words at the top), read once a tick.
        `closed`: the ticket as a list of closed ones already gave it."""
        at = (name, number)
        if at in self.copies_back or at in self.reopened_tickets():
            return GOING
        if at not in self._copy_states:
            try:
                item = self.open_issues.get(name, {}).get(number)
                self._copy_states[at] = (UNREAD if name in self.unlisted or name not in self.open_issues else
                                         self._open_state(name, number, item) if item is not None else self._closed_state(name, number, closed))
            except GitHubError as error:
                self.warnings.append(f"{name}#{number}: what became of it could not be read ({error.status}); the tickets held as its copy wait")
                self._copy_states[at] = UNREAD
        return self._copy_states[at]

    def something_has(self, name: str, number: int, item: dict, parts: bool = True) -> bool:
        """Has something this open ticket: a label that says so, a pull request
        of the system's, a person, or (`parts`) its own parts?"""
        if self._stops() & _labels(item) or (name, number) in self.plane_pulls or (name, number) in self.shipped_open:
            return True
        if any(((a or {}).get("login") or "") not in ("", self.cfg.bot_login) for a in item.get("assignees") or []):
            return True                        # a person has it
        if not parts:
            return False
        cut = [line for line in self.split_lines if (line["repo"], line["issue"]) == (name, number) and line["outcome"] in ("split", "narrow") and self.lead_line_ok(line)]
        # Its parts do it, and it closes with them.
        return bool(cut) or any(splitparts.split_before(item_id, self.tracker_lines) for _kind, item_id in self.items_of(name, number))

    def _open_state(self, name: str, number: int, item: dict) -> str:
        if self.something_has(name, number, item):
            return GOING
        if self.held_as_copy(name, number):
            return HELD
        since = self.start_label_since(name, number)
        if since and not since[-1][0] and since[-1][1] != self.cfg.bot_login:
            return GOING                       # a person took its start label off: theirs to say
        # A pull request nobody of the fleet wrote, or one that merged and left it open.
        return GOING if any(pull["state"] in ("open", "merged") for pull in self.gh.closing_pulls(self.org, name, number)) else RESTING

    def moved(self, name: str, number: int) -> bool:
        """Was this ticket only moved into the tracker by the lead, which closes it as completed with nothing done?"""
        line = self.pile_lines().get(f"pile/{name}/{number}")
        return line is not None and self.lead_line_ok(line)

    def _closed_state(self, name: str, number: int, item: dict | None) -> str:
        if self.landed_with(name, number):
            return DONE
        if self.moved(name, number):
            return GONE
        if item is None:
            try:
                item = self.gh.issue(self.org, name, number)
            except GitHubError as error:
                if error.status in (404, 410):
                    return GONE
                raise
        if item.get("state", "closed") != "closed":
            return GOING                       # an open pull request, or a ticket opened after this tick's list
        if item.get("pull_request"):
            return DONE if item["pull_request"].get("merged_at") else GONE
        return GONE if str(item.get("state_reason") or "").lower() in UNDONE_REASONS else DONE

    def landed_with(self, name: str, number: int) -> int | None:
        """The pull request that landed a ticket, by the run ledger."""
        return next((line["pr"] for line in reversed(self.merged_lines) if (line["repo"], line["issue"]) == (name, number)), None)

    def landed_as(self, name: str, number: int) -> tuple:
        """(did the work of this finished ticket land, the pull request that
        landed it), read once a tick. Not when its change was tests and docs
        only, unless it asked for no more: one closed with a test file alone, and
        the ticket for the missing code closed with it (2026-12-26). A
        ticket closed as done with no change counts: someone looked. None for
        the first: it could not be read, and nothing is decided on it."""
        at = (name, number)
        if at not in self._copy_landed:
            pr = self.landed_with(name, number)
            try:
                item = self.gh.issue(self.org, name, number)
                pr = pr or (number if item.get("pull_request") else next((p["number"] for p in self.gh.closing_pulls(self.org, name, number) if p["state"] == "merged"
                                                                          and p["repo"].lower() in ("", f"{self.org}/{name}".lower())), None))
                said = self.ticket_scope(name, number)[0] or next(iter(_KIND.findall(str(item.get("body") or ""))), "")
                asked = item.get("pull_request") or said.lower() in _WORDS_KINDS
                files = [] if pr is None or asked else [f["filename"] for f in self.gh.pull_files(self.org, name, pr)]
                self._copy_landed[at] = (not only_words(files), pr)
            except GitHubError as error:
                self.warnings.append(f"{name}#{number}: what landed for it could not be read ({error.status}); the tickets held as its copy wait")
                self._copy_landed[at] = (None, pr)
        return self._copy_landed[at]

    def own_work(self, name: str, number: int) -> bool:
        """Has this ticket work of its own that an earlier run left: commits
        kept or parked, or handed on (its branch on the lab's forge or its own
        ref)? The next run carries on from it."""
        since = self.now - timedelta(days=markers.KEPT_DAYS)
        return (any(line["repo"] == name and line["issue"] == number and line["at"] is not None and line["at"] >= since for line in (*self.kept_lines, *self.parked_lines))
                or any(entry["note"].get("ref") or entry["note"].get("forge") for entry in self.handoffs_of(name, number)))

    def closed_alike(self, name: str, number: int, item: dict) -> int:
        """The ticket closed as done lately that looks like this one: the
        same key of the system, else a title that agrees; the last closed
        first; 0 for none. It holds nothing. The run is told its number."""
        family, mine = self.related(name, number), sizecheck.engine_key(item.get("body"))
        found = sorted((i for i in self.closed_recent(name) if int(i.get("number") or 0) not in family), key=lambda i: str(i.get("closed_at") or ""), reverse=True)
        for alike in (lambda i: mine and sizecheck.engine_key(i.get("body")) == mine, lambda i: ghosttickets.titles_agree(i.get("title") or "", item.get("title") or "")):
            done = next((int(i["number"]) for i in found if alike(i) and self.ticket_state(name, int(i["number"]), i) == DONE), 0)
            if done:
                return done
        return 0

    def copy_group(self, name: str, number: int) -> list:
        """The other tickets held for the same outcome as this one, whether
        as its copy, as copies of the same ticket, or one behind another. One
        that a person started after all is not of them: they said it is
        different. Nor is a ticket's own earlier one."""
        held = {issue: line for (repo, issue), line in self.hold_lines().items() if repo == name}
        found, todo = [], [number]
        while todo:
            at = todo.pop()
            for issue, line in sorted(held.items()):
                of = line["block"]["of"]
                other = of if issue == at else issue if of == at else number
                if (other != number and other not in found and self.lead_line_ok(line) and of not in self.related(name, issue)
                        and not self.called_different(name, issue, line)):
                    found.append(other)
                    todo.append(other)
        return found

    def called_different(self, name: str, number: int, line: dict) -> bool:
        """Did someone other than this rule put its start label back?"""
        item = self.open_issues.get(name, {}).get(number)
        if item is not None and self.cfg.label("ready") not in _labels(item):
            return False                       # not started since, as far as its labels say
        return any(on and who != self.cfg.bot_login for on, who in self.start_label_since(name, number, line["at"]))

    def copy_verdict(self, name: str, number: int) -> tuple[str, int, str]:
        """(`again`, `landed` or '', the ticket it is about, why) for a held
        ticket; '' keeps it held."""
        of = self.hold_lines()[(name, number)]["block"]["of"]
        if of in self.related(name, number):
            return "again", of, f"#{of} is the ticket this one carries on, not another one"
        state = self.ticket_state(name, of)
        if state == DONE:
            return self._landed_verdict(name, of, f"#{of} has landed")
        if state in (GOING, UNREAD):
            return "", of, ""
        others = [other for other in self.copy_group(name, number) if other != of]
        states = {other: self.ticket_state(name, other) for other in others}
        if {GOING, UNREAD} & set(states.values()):
            return "", of, ""
        done = next((other for other in others if states[other] == DONE), 0)
        if done:
            return self._landed_verdict(name, done, f"#{done}, held for the same outcome, has landed")
        return "again", of, {HELD: f"#{of} was held as a copy too, with nothing working on either", RESTING: f"nothing is working on #{of}, and nothing will start it"}.get(
            state, f"#{of} was only moved into the tracker" if self.moved(name, of) else f"#{of} was closed without being done")

    def _landed_verdict(self, name: str, done: int, why: str) -> tuple[str, int, str]:
        landed, pr = self.landed_as(name, done)
        if landed is None:
            return "", done, ""
        return ("landed", done, why) if landed else ("again", done, f"#{done} landed with #{pr}, which changed tests and docs only, so a ghost checks what is still missing")

    def copy_candidate(self, name: str, number: int, other: int) -> bool:
        """May the open ticket `other` be offered as what this one is a copy
        of? Not one that nothing will start, or that itself waits for this
        one, by a line of the ledger or a word of this very tick."""
        if any((a["repo"], a["issue"], a["outcome"]) == (name, other, "duplicate") and a["block"]["of"] == number for a in self.size_decided.values()):
            return False
        state = self.ticket_state(name, other)
        return state in (GOING, UNREAD) or (state == HELD and number not in self.copy_group(name, other))

    def item_still_out(self, name: str, number: int) -> bool:
        """Is the tracker item this ticket is the copy of still a ghost's:
        handed over, or In Progress? A ticket that is no item's copy is."""
        items = self.items_of(name, number)
        if not items or items & self.handed_items():
            return True
        for source in trackers.SOURCES:
            states = self.tracker_listed_states(source) or {}
            if any(kind == source.kind and states.get(item) == "started" for kind, item in items):
                return True
        return False

    # ------------------------------------------------------------ deciding

    def settle_copies(self) -> None:
        """Each ticket held as a copy, the longest held first: started again,
        closed with the one that landed, or held on."""
        held, waits, landed = [], 0, 0
        for (name, number), line in sorted(self.hold_lines().items(), key=lambda entry: (entry[1]["at"], entry[0])):
            if name in self.unlisted or name not in self.included_names():
                continue
            try:
                if self.held_as_copy(name, number):
                    held.append((name, number))
            except GitHubError as error:
                self.warnings.append(f"{name}#{number}: held as a copy, and its events could not be read ({error.status}); next tick")
        # What this tick had to give: its starts, and the places they left. They go back into the queue, where no run
        # loses its place to them. Until 2026-12-23 only the places left over counted: with a queue there are none, and
        # 27 of 30 waited (19 starts that tick, 40 of 40 places taken after them).
        free = max(0, self.slots) + sum(1 for a in self.actions if a["type"] == "work")
        self.start_reopened(free)
        for name, number in held:
            item = self.open_issues[name][number]
            move, of, why = self.copy_verdict(name, number)
            if move == "landed" and self.origin_asked(name, number, item=item):
                # One reading called it a copy, and no such word closes what a person asked for (stillfound.py
                # `never_dropped`): a ghost looks, and "already done" takes a reviewer of another family.
                move, why = "again", f"{why}, but the owner or another person asked for this one, so a ghost checks that nothing of it is missing"
            elif move == "landed" and self.own_work(name, number):
                move, why = "again", f"{why}, but this one has work of its own, kept from an earlier run, so a ghost goes on from it or finds that nothing is left"
            elif move == "landed" and self.last_turn(name, number, item) is not None:
                move, why = "again", f"{why}, but this one was closed once and opened again, so a ghost checks that nothing of it is missing"
            if move == "landed":
                landed += 1
                self.act("size_landed", f"held as a copy: {why}", repo=name, number=number, of=of,
                         comment=landed_comment(of, self.landed_as(name, of)[1], self.cfg.label("ready")))
            elif move == "again" and self.item_still_out(name, number):
                if len(self.copies_back) >= free:
                    waits += 1
                    continue
                self.copies_back.add((name, number))
                self.act("size_again", f"held as a copy: {why}", repo=name, number=number, of=of, says=why,
                         lanes=sorted(_labels(item) & set(triage.LANE_OF_LABEL)))
        if held:
            back = len(self.copies_back & set(held))
            self.groom_report.append(f"Tickets held as a copy of another: {len(held)}; {back} started again, {landed} closed as done, {waits} wait for the next round's places, "
                                     f"{len(held) - back - landed - waits} held on.")
