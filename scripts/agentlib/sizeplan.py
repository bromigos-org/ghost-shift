"""The size check in the planner (agentlib/sizecheck.py; docs/how-it-works.md,
"The size check").

A mixin of the planner's `_Planner`, kept apart so the planner's own file
stays readable: everything here reads what the planner already loaded (the
ledgers, the open issues, the lead's requests) and decides by code. It
changes nothing; what it decides is an action for act.py, like any other.

    whole_reading  a ticket whose first reading asked a question is read once
                   more, and so is one held by a reading that had only the
                   start of its text
    size_gate      before a ticket's first start: started as it is, or held
                   for the check, or split, or not started as a duplicate,
                   or (big) held for its plan
    plan_gate      a big ticket's first start waits for its plan
    narrow_gate    when the reviewer turned a ticket down for the last time:
                   narrowed into smaller tickets, or a person's, with a card
                   that says so
    lead_size      the lead's answers (requests of kind `size`, and `plan`), answered
                   once what they asked is decided
    elsewhere      work a run found belongs in another repository, or in
                   this one and another: split by repository, by code
                   (agentlib/otherrepo.py)
    split_follow   whatever a tick that died left of a decision, from its
                   line in the Split ledger
    split_close    a ticket that was split closes when every part is done
    settle_copies  what ends the hold of a ticket stopped as another's copy
                   (agentlib/heldcopies.py)

A split of a ticket that is a tracker item's copy (its line in the Plane
ledger) files no GitHub issue for its parts: each is a sub-item of that
item (agentlib/splitparts.py `size_items`, GS-909), in order, each held on
the one before it; the item closes once every part is done (the planner's
`close_split_parents`), and its copy with it (`close_mirrors`).
"""

from __future__ import annotations

import json
import re
from datetime import timedelta

from . import decisionnote, ghosttickets, heldcopies, markers, otherrepo, policy as policies, preflight, prompts, publicguard, sanitizer, sizecheck, splitparts, stillfound, ticketshape, trackers, triage
from .github import ACTIONS_BOT, GitHubError

FOLLOW = timedelta(hours=48)      # how long a decision's line is followed up
MAX_CLOSE_LOOKS = 5               # split tickets whose parts are looked up per tick
SIZE_TRIES = 3                    # windows the size check is given before a narrowing stops (rule 1: retried twice)
# Tickets the feed asks the lead to check at once: about 2.4 KB each, in a feed of 0.7 MB that may hold 1 MB. 10 until 2026-12-23: in a
# day 126 tickets waited an hour for no answer, and of 37 looked at, 31 had never been on the list. The lead reads one in about 20 seconds.
MAX_QUEUE = 40
# Tickets held by a reading that had only the start of their text (`whole_reading`), asked for once more at one time: after every
# ticket that waits for its first reading, and few, so that the lab's model (about 20 seconds each) has room for the reviews.
AGAIN_AT_ONCE = 4
# A question holds a ticket only when a second reading asks too: on 2026-12-26 the same model read 37 held tickets twice, word for word
# the same, and 9 came out the other way; of 45 that had passed none did. Those of now go before the ones a cut reading held.
SECOND_WAIT = timedelta(hours=1)  # the second reading's time to answer; after it the question stands and VECTOR is asked
AGAIN_TURN = 1800                 # seconds until the next four have their turn when these get no answer; an answered one makes room at once
KEYED_CLOSED = 300                # of a repository's closed tickets, the newest whose bodies are read for the system's key
LEAD_AWAY_MINUTES = 15             # a lead not heard from this long cannot answer the size check (`split.no-lead`)
_SPLIT_KEY = re.compile(r"^ghost/([0-9]{1,15})/split/([1-9])$")


def _labels(item: dict) -> set:
    return {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}


def _login(item: dict, key: str = "user") -> str:
    return ((item or {}).get(key) or {}).get("login") or ""


class SizeChecks(heldcopies.HeldCopies):
    """Mixed into the planner: `self` is a `_Planner`."""

    def size_init(self) -> None:
        self.split_lines: list[dict] = []
        self.copies_init()
        # The tickets the lead is asked to check (the status feed's `size_check`).
        self.size_queue: list[dict] = []
        # The held ones it is asked to read once more, with the whole text (`whole_reading`).
        self.size_again: list[tuple] = []
        # And the ones a first reading asked a question about, for the second (`sizecheck.ASKED_ONCE`).
        self.size_asked: list[tuple] = []
        # The lead's answers this tick, by key, as parsed (policy.parse_request).
        self.size_requests: dict[str, dict] = {}
        # What this tick decided, by key: the `size` action.
        self.size_decided: dict[str, dict] = {}
        self._part_copies: dict | None = None    # `part_copies`, read once a tick
        # Keys whose answer waits for the next tick (`split.per_tick`).
        self.size_held: set[str] = set()
        # The plan-review trial's verdict on each answer read this tick, by key: kept on its Split line.
        self.size_trials: dict[str, dict] = {}
        self._closed_recent: dict[str, list] = {}

    def split_policy(self):
        """policy.yml's `split:` while it is on, else None (the size check is
        off: everything starts and stops as it always did)."""
        policy = (self.ghost_policy or {}).get("policy")
        return policy.split if policy is not None else None

    def index_size_requests(self) -> None:
        """The lead's answers among its pending requests, by key, before the
        issues are looked at (they decide whether one starts this tick)."""
        for raw in (self.lead.get("requests") or [])[:30]:
            if not isinstance(raw, dict) or raw.get("kind") not in (policies.SIZE_KIND, policies.PLAN_KIND):
                continue
            try:
                request = policies.parse_request(raw)
            except policies.RequestError:
                continue
            self.size_requests.setdefault(request["key"], request)

    # ------------------------------------------------------- what is known

    def ticket_scope(self, name: str, number: int) -> tuple[str, tuple]:
        """(kind, declared paths) a ticket was filed with: the lead's (its
        Lead line) or a ghost's (its Ghost tickets line); ('', ()) for a
        person's own ticket."""
        for line in self.lead_lines:
            if line["repo"] == name and line["issue"] == number and line["outcome"] == "start" and self.lead_line_ok(line):
                scope = line.get("scope") or {}
                return str(scope.get("kind") or ""), tuple(scope.get("paths") or ())
        for line in self.ghost_lines:
            if line["repo"] == name and line["issue"] == number and line["outcome"] != "never" and self.lead_line_ok(line):
                return str(line["block"].get("kind") or ""), tuple(line["block"].get("paths") or ())
        return "", ()

    def split_parent(self, name: str, number: int) -> tuple | None:
        """(parent repo, parent issue, part number, request run) when this
        ticket is a part the size check cut, from its Ghost tickets line."""
        for line in self.ghost_lines:
            match = _SPLIT_KEY.match(line["key"])
            if match and line["repo"] == name and line["issue"] == number and line["outcome"] != "never" and self.lead_line_ok(line):
                return line["origin"][0], line["origin"][1], int(match.group(2)), int(match.group(1))
        return None

    def split_line_of(self, parent: tuple) -> dict | None:
        """The decision that cut a ticket (its Split line, split or narrow)."""
        mine = [line for line in self.split_lines if (line["repo"], line["issue"]) == parent[:2] and line["outcome"] in ("split", "narrow")
                and self.lead_line_ok(line)]
        return mine[-1] if mine else None

    def split_tracker_line(self, name: str, number: int) -> dict | None:
        """The Plane ledger's line of the tracker item this ticket is the
        copy of (the newest that counts), while the business has that
        item's project; None for any other ticket."""
        plane = getattr(self.cfg, "plane", None)
        if plane is None:
            return None
        found = [line for line in self.ticket_lines.get("plane") or [] if line["repo"] == name and line["issue"] == number and self.lead_line_ok(line)]
        if not found or plane.project(found[-1]["ref"].rsplit("-", 1)[0]) is None:
            return None
        return found[-1]

    def tracker_split_parent(self, name: str, number: int) -> tuple | None:
        """(parent repo, parent issue, part number, 0) when this ticket is the
        copy of a part the size check filed as a tracker sub-item: its item
        is listed with that part's key, and the item it is a part of has a
        copy. None otherwise (or when the tracker did not list it)."""
        line = self.split_tracker_line(name, number)
        if line is None:
            return None
        part = self.part_copies().get((name, number))
        if part:
            copies = [l for l in self.ticket_lines.get("plane") or [] if l["item"] == part[0] and self.lead_line_ok(l)]
            return (copies[-1]["repo"], copies[-1]["issue"], part[1], 0) if copies else None
        keys = splitparts.size_keys(self.tracker_lines)
        for project in (self.docs.get("plane") or {}).get("projects") or []:
            for row in (project.get("backlog") or []) if isinstance(project, dict) else []:
                if isinstance(row, dict) and row.get("id") == line["item"] and row.get("key") in keys:
                    item, n, _repo = keys[row["key"]]
                    copies = [l for l in self.ticket_lines.get("plane") or [] if l["item"] == item and self.lead_line_ok(l)]
                    return (copies[-1]["repo"], copies[-1]["issue"], n, 0) if copies else None
        return None

    def part_copies(self) -> dict:
        """{(repository, issue): (the item it is a part of, the part's
        number)} for the open copies of the parts the size check filed as
        tracker sub-items, read from the key each copy carries in its last
        line. A copy counts only when the Plane ledger says it is one and the
        Tracker ledger says the size check filed that key: the text alone
        proves nothing. The backlog does not list a part once a ghost has
        it, so the copy is the only place its place in the order is seen."""
        if self._part_copies is None:
            keys, self._part_copies = splitparts.size_keys(self.tracker_lines), {}
            for name, issues in self.open_issues.items() if keys else ():
                for number, item in issues.items():
                    part = keys.get(sizecheck.engine_key(item.get("body")))
                    if part and self.split_tracker_line(name, number) is not None:
                        self._part_copies[(name, number)] = part[:2]
        return self._part_copies

    def part_copies_working(self) -> dict:
        """{(the item, the part's number): the part's tracker ref} for the
        same copies: the parts that left the backlog and are not done."""
        return {part: self.split_tracker_line(*copy)["ref"] for copy, part in self.part_copies().items()}

    def narrowed_by_lead(self, name: str, number: int) -> bool:
        """Did VECTOR narrow this ticket (the Unstick ledger)? Its work is
        then what VECTOR wrote, not the part the size check cut."""
        return any(line["card"] == f"{name}#{number}" and line["move"] == "narrow" and self.lead_line_ok(line) for line in self.unstick_lines)

    def tracker_waits_for(self, name: str, number: int) -> str:
        """`split_waits_for` for a part filed as a tracker sub-item: what it
        waits for while the part before it is not done, in the backlog or
        with a ghost (2026-12-17: parts 2 and 3 of ticket 2361 started while
        part 1 was with a ghost; both asked where part 1's work was, and
        stopped). A part VECTOR narrowed waits for nothing."""
        part = self.part_copies().get((name, number))
        if part is None or part[1] < 2 or self.narrowed_by_lead(name, number):
            return ""
        item, before = part[0], part[1] - 1
        for copy, found in self.part_copies().items():
            if found == (item, before):
                return f"part {before}, {copy[0]}#{copy[1]}"
        keys = [splitparts.size_key(item, before, owners) for owners in (False, True)]
        for project in (self.docs.get("plane") or {}).get("projects") or []:
            for row in (project.get("backlog") or []) if isinstance(project, dict) else []:
                if isinstance(row, dict) and row.get("key") in keys and (row.get("state") or {}).get("group") not in ("completed", "cancelled"):
                    return f"part {before}, {project.get('identifier')}-{row.get('sequence_id')}"
        filed = splitparts.size_keys(self.tracker_lines)
        if any(filed[key][2] in self.unlisted for key in keys if key in filed):
            return f"part {before}, whose repository could not be read this tick"
        return ""

    def split_depth(self, name: str, number: int) -> int:
        """How many splits deep a ticket is: 0 for one nobody cut, else one
        more than the ticket it was cut from."""
        found = self.split_parent(name, number) or self.tracker_split_parent(name, number)
        if found is None:
            return 0
        line = self.split_line_of(found)
        return (line["depth"] + 1) if line else 1

    def split_waits_for(self, name: str, number: int) -> str:
        """For a part that must land after the one before it: what it waits
        for ('' for nothing). It waits while that part has no issue yet or
        it is still open."""
        found = self.split_parent(name, number)
        if found is None:
            return self.tracker_waits_for(name, number)
        if found[2] < 2:
            return ""
        line = self.split_line_of(found)
        parts = (line or {}).get("block", {}).get("children") or []
        if len(parts) < found[2] or not parts[found[2] - 1].get("after"):
            return ""
        before = ghosttickets.key(found[3], sizecheck.SOURCE, found[2] - 1)
        earlier = next((g for g in self.ghost_lines if g["key"] == before), None)
        if earlier is None or not earlier["issue"]:
            return f"part {found[2] - 1} of {found[0]}#{found[1]}, which has no issue yet"
        if earlier["repo"] in self.unlisted or earlier["issue"] in self.open_issues.get(earlier["repo"], {}):
            return f"part {found[2] - 1}, {earlier['repo']}#{earlier['issue']}"
        return ""

    def closed_recent(self, name: str) -> list:
        """Issues of a repository closed in the last CANDIDATE_DAYS, every
        one, once a tick; [] when they cannot be listed (said). The newest
        KEYED_CLOSED with their bodies, where the system's key stands; an
        older copy is known by its title."""
        if name not in self._closed_recent:
            since = markers.iso(self.now - timedelta(days=sizecheck.CANDIDATE_DAYS))
            try:
                found = [i for i in self.gh.closed_items(self.org, name, since, pulls=False, issue_bodies=KEYED_CLOSED) if (i.get("closed_at") or since) >= since]
            except GitHubError as error:
                self.warnings.append(f"{name}: closed issues could not be listed for the size check ({error.status})")
                found = []
            self._closed_recent[name] = found
        return self._closed_recent[name]

    def related(self, name: str, number: int) -> set:
        """A ticket's own family: the ticket it was cut from, the parts cut
        from it or from that one, the earlier copies of the tracker item it is
        a copy of, and the ticket its hand-off card stands for. Never a
        duplicate of each other."""
        out = {number} | self.own_copies(name, number) | self.first_tickets(name, number)
        found = self.split_parent(name, number) or self.tracker_split_parent(name, number)
        if found is not None and found[0] == name:
            out.add(found[1])
        roots = {number} | ({found[1]} if found is not None and found[0] == name else set())
        for line in self.ghost_lines:
            if "/split/" in line["key"] and line["repo"] == name and line["origin"][0] == name and line["origin"][1] in roots and line["issue"]:
                out.add(line["issue"])
        return out

    def own_copies(self, name: str, number: int) -> set:
        """The other issues of this repository filed for the same tracker
        item, by the sources' ledgers. An item handed over again after its
        copy closed gets a new one: the same work, not a second ticket for it
        (2026-12-22: 4 of a company's tickets were stopped so for 11 days)."""
        # `lead_line_ok` may read the line's run from GitHub: asked of this item's lines only.
        items = self.items_of(name, number)
        return {line["issue"] for kind, lines in self.ticket_lines.items() for line in lines
                if line["repo"] == name and line["issue"] != number and (kind, line["item"]) in items and self.lead_line_ok(line)}

    def items_of(self, name: str, number: int) -> set:
        """(source, item) of the tracker item this ticket is the copy of; none for any other ticket."""
        return {(kind, line["item"]) for kind, lines in self.ticket_lines.items() for line in lines
                if line["repo"] == name and line["issue"] == number and self.lead_line_ok(line)}

    def handed_items(self) -> set:
        """(source, item) of every tracker item this tick lists as handed to a ghost."""
        return {(kind, row.get("id")) for kind, doc in self.docs.items() if isinstance(doc, dict)
                for project in doc.get("projects") or [] if isinstance(project, dict)
                for row in project.get("items") or [] if isinstance(row, dict)}

    def size_candidates(self, name: str, number: int, item: dict) -> tuple[int, list]:
        """(a ticket with the same key as this one, by the engine's own key;
        the tickets whose titles agree with this one's) for the check's
        duplicate question. Only open tickets that have the work (heldcopies
        `copy_candidate`)."""
        family = self.related(name, number)
        mine = sizecheck.engine_key(item.get("body"))
        others = [(n, i) for n, i in sorted(self.open_issues.get(name, {}).items()) if n not in family]
        if mine:
            same = next((n for n, i in others if sizecheck.engine_key(i.get("body")) == mine and self.copy_candidate(name, number, n)), 0)
            if same:
                return same, []
        title = item.get("title") or ""
        found = [{"issue": n, "title": prompts.one_line(i.get("title") or "", 120), "state": "open"} for n, i in others
                 if ghosttickets.titles_agree(i.get("title") or "", title) and self.copy_candidate(name, number, n)]
        return 0, found[:sizecheck.MAX_CANDIDATES]

    def size_similar(self, name: str, title: str) -> list:
        """How tickets like this one ended in the same repository: the size
        check's earlier decisions there, and recently closed tickets with
        some of its words (done, or closed without being done)."""
        words = set(re.findall(r"[a-z0-9]+", title.casefold()))
        out = []
        for line in reversed(self.split_lines):
            if line["repo"] == name and line["outcome"] != "whole" and line["block"].get("title"):
                out.append({"title": line["block"]["title"], "ended": {"split": "split before it started", "narrow": "narrowed after its reviews",
                                                                       "duplicate": "the same as another", "person": "went to a person",
                                                                       "big": "planned before it started", "question": "held for a question",
                                                                       "not_needed": "held as maybe not needed"}[line["outcome"]]})
        for item in self.closed_recent(name):
            theirs = set(re.findall(r"[a-z0-9]+", str(item.get("title") or "").casefold()))
            if words and theirs and len(words & theirs) / len(words | theirs) >= 0.3:
                stuck = self.cfg.label("stuck") in _labels(item)
                out.append({"title": prompts.one_line(item.get("title") or "", 120),
                            "ended": "stuck, then closed" if stuck else ("done" if item.get("state_reason") != "not_planned" else "closed, not done")})
        return out[:sizecheck.MAX_SIMILAR]

    def size_list(self) -> list[dict]:
        """The feed's `size_check`: every ticket that waits for its first
        reading or its plan, then, while the list has room, AGAIN_AT_ONCE to
        read again: first those a first reading asked about, the oldest
        first (each leaves within SECOND_WAIT), then the ones a cut reading
        held. These take turns by the clock, so one the lead never answers
        holds up no other."""
        room = max(0, min(AGAIN_AT_ONCE, MAX_QUEUE - len(self.size_queue)))
        chosen = sorted(self.size_asked, key=lambda asked: asked[0].rsplit("/", 1)[-1])[:room]
        pool = sorted(self.size_again, key=lambda asked: asked[0])
        turn = int(self.now.timestamp() // AGAIN_TURN) * AGAIN_AT_ONCE % len(pool) if pool else 0
        chosen += (pool[turn:] + pool[:turn])[:room - len(chosen)]
        return self.size_queue + [self.size_facts(*asked) for asked in chosen]

    def size_facts(self, made: str, name: str, number: int, item: dict, depth: int, candidates: list, findings=()) -> dict:
        policy = (self.ghost_policy or {}).get("policy")
        kind, paths = self.ticket_scope(name, number)
        body = sanitizer.reveal_hidden(str(item.get("body") or ""), "the ticket")
        return sizecheck.entry(made, name, number, item.get("title") or "", body, depth=depth, max_children=self.split_policy().max_children,
                               limits={"max_changed_lines": self.cfg.limit("max_changed_lines"),
                                       "starts_alone_up_to": policy.max_changed_lines if policy is not None else 0},
                               declared={"kind": kind, "paths": list(paths)}, similar=self.size_similar(name, item.get("title") or ""),
                               candidates=candidates, findings=findings, high_risk=self.size_high_risk(paths, body))

    def size_high_risk(self, paths, body: str) -> bool:
        """Does the ticket touch a high-risk path (business.yml
        `review.high_risk_paths`), by the paths it was filed with or the
        ones its text names? The plan-review trial reads such a ticket's
        plan whatever the check answers."""
        from . import groom
        return any(self.cfg.high_risk(path) for path in list(paths) + groom.paths_named(body or ""))

    # ---------------------------------------------------------- deciding

    def size_today(self) -> tuple[int, int]:
        """(splits and narrowings this tick, in the last 24 hours with this
        tick's)."""
        # Work handed to the repository it belongs in is moved, not cut: it takes none of the size check's allowance.
        tick = len([a for a in self.size_decided.values() if a["outcome"] in ("split", "narrow") and a["rule"] != otherrepo.RULE])
        day = len([line for line in self.split_lines if line["outcome"] in ("split", "narrow") and line["rule"] != otherrepo.RULE
                   and line["at"] >= self.now - timedelta(hours=24)])
        return tick, day + tick

    def parts_asked(self) -> bool:
        """Does this tick file a ticket's parts as a ghost tickets request
        line already? One ticket's a tick: a part's key is the tick's run and
        its number, so a second ticket's parts got the keys of the first's,
        counted as decided and were never filed (eight pairs of tickets, 1 to
        10 December 2026; ticket 383 heard of the other one's start)."""
        return any(a["type"] == "size" and a.get("request_line") for a in self.actions)

    def public_words(self, repo: dict, words: str, outcome: str, parts=()) -> str:
        """The comment as it may be written on a public repository's ticket:
        the model's words only when none of the business's private terms is
        in them (agentlib/publicguard.py), else fixed words. A move to another
        repository always gets the fixed ones: its words name repositories, and
        a bare name (`server`) is not something the guard can tell from a word."""
        if not words or not policies.repo_public(repo) \
                or outcome != "elsewhere" and not publicguard.find(self.cfg, words, private_repos=self.private_names()):
            return words
        return {"split": f"Not started: the size check split this into {len(parts)} smaller tickets, filed under it. It closes when they are all done. "
                         f"To start it whole after all, put `{self.cfg.label('ready')}` back on.",
                "elsewhere": f"The run found that this work belongs in another repository, so it was moved there. This one closes when it is done. "
                             f"To start it here after all, put `{self.cfg.label('ready')}` back on.",
                "closed": "Done: every part it was split into is done. Closing this one.",
                "narrow": f"The reviewer sent this back, so it was narrowed into {len(parts)} smaller ticket(s) instead of marked stuck. This one is closed.",
                "duplicate": f"Not started: the size check found the same outcome in another ticket. Put `{self.cfg.label('ready')}` back on to start it.",
                "question": "Not started: the readiness check found a question to answer first. VECTOR answers it by narrowing this ticket, or closes it.",
                "not_needed": "Not started: the readiness check found it may not be needed. VECTOR closes it or narrows it to what is still needed.",
                }.get(outcome, "")

    def size_record(self, made: str, name: str, number: int, outcome: str, rule: str, depth: int, reason: str, *, request_id: str = "",
                    parts=(), of: int = 0, dont=(), count: int = 0, title: str = "", words: str = "", ready: bool = False, close: bool = False,
                    narrow: bool = False, read=None) -> dict:
        """A decision, as the `size` action: its Split line first (act.py),
        then what follows from it. Recorded once per key per tick. The first
        check of a ticket that is not held as a copy names the closed ticket
        that looks like it as `of`, for its run (work.py `closed_alike_words`)."""
        item = self.open_issues.get(name, {}).get(number)
        if outcome in ("whole", "big", *sizecheck.READINESS_HOLDS) and made.startswith(f"{sizecheck.CHECK}/") and item is not None:
            of = self.closed_alike(name, number, item)
        data = sizecheck.block(reason, [dict(p) for p in parts], of, dont, count, title, self.size_trials.get(made))
        note = {"whole": "started as it is", "split": f"split into {len(parts)}", "duplicate": f"the same as #{of}",
                "narrow": f"narrowed into {len(parts)}", "person": "for a person", "big": "held for its plan",
                "question": "held for a question", "not_needed": "held as maybe not needed"}[outcome]
        action = {"type": "size", "why": f"the size check: {note} ({rule})", "repo": name, "issue": number, "key": made, "outcome": outcome,
                  "rule": rule, "depth": depth, "request_id": request_id or sizecheck.NO_REQUEST, "block": data,
                  "note": f"{name}#{number}: {note} ({rule})", "comment": words, "unready": ready, "close": close, "narrow": narrow,
                  "recorded": False, "request_line": outcome in ("split", "narrow"), **({"read": list(read)} if read else {})}
        self.size_decided[made] = action
        self.actions.append(action)
        if outcome == "split" and self.split_to_tracker(name, number, parts):
            action["request_line"] = False
        return action

    def tracker_parts(self, name: str, number: int, parts) -> tuple:
        """(the Plane ledger line of the item this ticket is the copy of,
        its parts as that item's sub-items) when the parts go to the
        tracker; (None, []) when they go to the ghost tickets' intake."""
        line = self.split_tracker_line(name, number)
        if line is None or not parts:
            return None, []
        row = {"id": line["item"], "ref": line["ref"], "project": line["ref"].rsplit("-", 1)[0],
               "name": (self.open_issues.get(name, {}).get(number) or {}).get("title") or ""}
        marks, marked = self.carried(name, number)         # its parts go as early as it would have
        row.update(marks, labels=marked)
        held = {n: (otherrepo.whose_yes(rule), why) for n, (rule, why) in enumerate(self.handed_waits(name, number, parts), 1) if why}
        made = splitparts.size_items(row, [{k: v for k, v in part.items() if k != "after"} for part in parts], name, number, held)
        if len(made) != len(parts):
            said = f"{name}#{number}: its parts would not be of the tracker's shape; they go to the ghost tickets' intake"
            if said not in self.warnings:
                self.warnings.append(said)
            return None, []
        return line, made

    def handed_waits(self, name: str, number: int, parts) -> list:
        """(rule, why) for each part of work a run handed over that waits for a yes on its own item (otherrepo.waits_for);
        [] for the size check's own parts, which are all in the ticket's repository."""
        if not any((part.get("repo") or name) != name for part in parts):
            return []
        split, depth, paths = self.split_policy(), self.split_depth(name, number), self.ticket_scope(name, number)[1]
        deep = depth if split is not None and depth >= split.max_depth else 0
        return [otherrepo.waits_for(part, name, paths, policies.reserved_glob, deep) for part in parts]

    def tracker_ref(self, name: str, number: int, parts) -> str:
        """The item whose sub-items a split's parts become, for the words on
        the ticket; '' when they go to the ghost tickets' intake."""
        line = self.split_tracker_line(name, number)
        return line["ref"] if line is not None and parts and len(self.tracker_parts(name, number, parts)[1]) == len(parts) else ""

    def split_to_tracker(self, name: str, number: int, parts) -> bool:
        """A split of a tracker item's copy (GS-909): each part filed as a
        sub-item of that item (`file_tracker_item`, after the Split line),
        in order, and the item told once. True when that is how its parts
        go; False for a ticket that is no item's copy, or parts that would
        not be of the tracker's shape: then they go to the ghost tickets'
        intake as before."""
        line, made = self.tracker_parts(name, number, parts)
        if line is None:
            return False
        lead = (self.ghosts.lead if self.ghosts is not None else "") or ""
        for n, item in enumerate(made, 1):
            self.act("file_tracker_item", f"the size check split {name}#{number}, the copy of {line['ref']}: its part {n} of {len(made)}", kind="plane",
                     source=splitparts.SIZE_SOURCE, item=item, repo=self.control, number=0)
        self.ticket_updates["plane"].append(trackers.update(line["item"], line["project"], f"split/{line['item']}",
                                                            splitparts.size_comment(parts, name, number), (), "group:unstarted", ghost=lead))
        self.parts_filed.add(line["item"])
        return True

    def lead_away(self) -> str:
        """Why no lead can answer the size check now, or '': the broker says
        the business's lead has not read its feed for LEAD_AWAY_MINUTES (or
        not at all since the broker started that long ago). '' when the
        broker did not say (then the check waits, as before)."""
        seen = getattr(self, "lead_seen", None)
        if not seen:
            return ""
        away = timedelta(minutes=LEAD_AWAY_MINUTES)
        heard = seen.get("heard_at")
        if heard is not None:
            return f"no lead has read this business's feed since {markers.iso(heard)}, over {LEAD_AWAY_MINUTES} minutes ago" if self.now - heard > away else ""
        since = seen.get("since")
        if since is not None and self.now - since > away:
            return f"no lead has read this business's feed since the broker started at {markers.iso(since)}, over {LEAD_AWAY_MINUTES} minutes ago"
        return ""

    def size_gate(self, repo: dict, item: dict, number: int, epoch: str, labeled_at) -> bool:
        """Before a ticket's first start: True to start it as it is (and this
        tick's caps decide when). False: held for the check, split, or not
        started as a duplicate; what happened is in the plan."""
        split = self.split_policy()
        if split is None or epoch == "0":
            return True
        name = repo["name"]
        made = sizecheck.key(sizecheck.CHECK, name, number, epoch)
        line = next((l for l in self.split_lines if l["key"] == made and self.lead_line_ok(l)), None)
        decided = self.size_decided.get(made)
        outcome = line["outcome"] if line else decided["outcome"] if decided else ""
        if not outcome:
            outcome = self.size_decide(repo, item, number, epoch, labeled_at, made, split)
        if outcome in ("big", *sizecheck.READINESS_HOLDS) and (self.repairs_main(name, number) or self.repairs_alarm(name, number)):
            return True               # read before its branch turned red, or its alarm fired: the repair waits for no question and no plan
        if outcome in sizecheck.READINESS_HOLDS and line is not None:
            second = self.whole_reading(repo, item, number, epoch, labeled_at, line, split)
            if second is not None:
                outcome, made = second["outcome"], second["key"]
                line = second if "at" in second else None
        if outcome == "big":
            decided = self.size_decided.get(made)
            return self.plan_gate(repo, item, number, epoch, line["at"] if line else self.now, line["depth"] if line else decided["depth"])
        if outcome == "whole":
            waits = self.split_waits_for(name, number)
            if waits:
                self.wait(name, number, "split", f"a part of a split ticket: it starts after {waits} has landed")
                return False
            return True
        if outcome in sizecheck.READINESS_HOLDS:
            held = line or self.size_decided.get(made)
            if held["rule"] == sizecheck.ASKED_ONCE and not self.narrowed_since(name, number, held.get("at") or self.now):
                self.wait(name, number, "size", f"the size check asked first: {held['block']['reason']} It is read once more, and waits only if that asks too")
                return False
            return not self.readiness_hold(name, number, outcome, held)
        if outcome == "split":
            self.wait(name, number, "split", "split into smaller tickets by the size check; it closes when they are done")
        elif outcome == "person" and line is not None:
            # Decided by an earlier tick that died before marking it.
            self.size_stuck(name, number, line["depth"], line["block"]["reason"])
        elif outcome == "duplicate":
            self.wait(name, number, "split", "not started: the size check found the same outcome in another ticket")
        return False

    def whole_reading(self, repo: dict, item: dict, number: int, epoch: str, labeled_at, held: dict, split) -> dict | None:
        """The second reading of a ticket whose first one asked a question
        (`sizecheck.ASKED_ONCE`), or that a reading from before 2026-12-26
        held when it had only the first OLD_TEXT characters of its text: its
        line (or this tick's decision), or None while there is none, and the
        hold stands. A first question nobody read again within SECOND_WAIT
        stands as asked. Once per hold, under a key of its own (the lead
        reads a key once): the epoch in it is the hold's time. Never once
        VECTOR answered the hold. A person's answer is the start label put
        back on, which starts it whole (`size_decide`)."""
        name = repo["name"]
        once = held["rule"] == sizecheck.ASKED_ONCE
        text = sanitizer.reveal_hidden(str(item.get("body") or ""), "the ticket")
        if not once and (held["read"] is not None or held["request"] == sizecheck.NO_REQUEST or len(" ".join(text.split())) <= sizecheck.OLD_TEXT):
            return None
        made = sizecheck.key(sizecheck.CHECK, name, number, markers.epoch_of(held["at"]))
        line = next((l for l in self.split_lines if l["key"] == made and self.lead_line_ok(l)), None)
        if line is not None or made in self.size_decided:
            return line or self.size_decided[made]
        if self.narrowed_since(name, number, held["at"]) if once else any(
                l["repo"] == name and l["issue"] == number and l["at"] >= held["at"] for l in self.unstick_ok()):
            return None
        if made not in self.size_requests:
            if once and self.now - held["at"] >= SECOND_WAIT:
                reason = held["block"]["reason"]
                words = sizecheck.parent_words(held["outcome"], reason, ready_label=self.cfg.label("ready"))
                return self.size_record(made, name, number, held["outcome"], "again.no-answer", held["depth"], reason, title=item.get("title") or "",
                                        words=self.public_words(repo, words, held["outcome"], []))
            if not self.lead_away():
                (self.size_asked if once else self.size_again).append(
                    (made, name, number, item, self.split_depth(name, number), self.size_candidates(name, number, item)[1]))
            return None
        self.size_decide(repo, item, number, epoch, labeled_at, made, split, held=held)
        return self.size_decided.get(made)

    def narrowed_since(self, name: str, number: int, at) -> bool:
        """Did VECTOR narrow this ticket's text at `at` or later, as its last move on it?"""
        moves = [l for l in self.unstick_ok() if l["repo"] == name and l["issue"] == number and l["where"] == "issue" and l["at"] >= at]
        return bool(moves and moves[-1]["move"] == "narrow" and moves[-1]["done_when"])

    def readiness_hold(self, name: str, number: int, outcome: str, line: dict | None) -> bool:
        """The readiness check found a question to answer first, or that the
        ticket may not be needed (2026-12-12): held before its first start as
        `cannot-pass`, and offered to the lead (VECTOR's unstick class
        `cannot_pass`: `narrow` puts the answer in its text, `drop` closes
        it), never to a writer. VECTOR's narrowing after the check's line is
        the answer: the ticket then starts as narrowed. True when held."""
        if self.narrowed_since(name, number, (line or {}).get("at") or self.now):
            return False
        reason = ((line or {}).get("block") or {}).get("reason") or (line or {}).get("reason") or "no reason given"
        why = (f"the readiness check asks first: {reason}" if outcome == "question"
               else f"the readiness check found it may not be needed: {reason}")
        if self.unstick_policy is not None:
            self.cannot_pass_holds[(name, number)] = {"why": why, "epoch": "", "words": f"Held before a start: {why}"}
        self.wait(name, number, "cannot-pass", why)
        return True

    def size_decide(self, repo: dict, item: dict, number: int, epoch: str, labeled_at, made: str, split, held: dict | None = None) -> str:
        """The size check for a ticket nobody decided yet: '' while it waits
        (asked, or held by the tick's cap), else the outcome recorded.
        `held`: the line of the hold this is the second reading of
        (`whole_reading`); an answer nobody can read leaves it held."""
        name = repo["name"]
        # A person put the start label back on after the check split it, found
        # it a duplicate or stopped it for a person: that is a person's
        # decision to start it whole.
        if held is None and any(l["repo"] == name and l["issue"] == number and l["kind"] == sizecheck.CHECK and l["outcome"] in ("split", "duplicate", "person", *sizecheck.READINESS_HOLDS)
               and self.lead_line_ok(l) for l in self.split_lines):
            return "whole"
        policy = self.ghost_policy.get("policy")
        kind, paths = self.ticket_scope(name, number)
        if kind and (kind in policy.never_kinds or kind in policy.ask_kinds):
            return "whole"      # a person's kind of ticket: never cut by the system
        depth = self.split_depth(name, number)
        title = item.get("title") or ""
        same, candidates = self.size_candidates(name, number, item)
        if same:
            self.size_record(made, name, number, "duplicate", "duplicate.key", depth, f"it carries the same system key as #{same}", of=same,
                             title=title, words=sizecheck.parent_words("duplicate", "it carries the same system key", of=same, of_state="open",
                                                                       ready_label=self.cfg.label("ready")), ready=True)
            return "duplicate"
        if self.repairs_main(name, number):
            # The doctor finds this branch red now, and wrote the ticket: nobody is asked whether it is clear, or how big it is.
            self.size_record(made, name, number, "whole", "split.red-main", depth, "it repairs a default branch that is red now", title=title)
            return "whole"
        if self.repairs_alarm(name, number):
            self.size_record(made, name, number, "whole", "split.alarm", depth, "it repairs what a critical alarm says stands still now", title=title)
            return "whole"
        sized = self.groom_sized(name, number, item)
        if sized:
            # Promoted by the lead's grooming, already sized in the same
            # pass (docs/lead.md, "Grooming the backlog"): no wait for the
            # lead's model.
            self.size_record(made, name, number, "whole", "groom.sized", depth, sized, title=title)
            return "whole"
        request = self.size_requests.get(made)
        if request is None:
            away = self.lead_away()
            if away:
                # Nobody to answer: starting whole now beats waiting
                # `split.wait_minutes` for an answer that cannot come
                # (THROUGHPUT.md, 2026-12-01: a business with no lead had 14 of 14 checks unanswered).
                self.size_record(made, name, number, "whole", "split.no-lead", depth, away, title=title)
                return "whole"
            if self.now - labeled_at > timedelta(minutes=split.wait_minutes):
                self.size_record(made, name, number, "whole", "split.no-answer", depth, f"the size check did not answer within {split.wait_minutes} minutes",
                                 title=title)
                return "whole"
            if len(self.size_queue) < MAX_QUEUE:
                self.size_queue.append(self.size_facts(made, name, number, item, depth, candidates))
            self.wait(name, number, "size", "the size check is reading it before its first start")
            return ""
        answer = sizecheck.parse_answer(request["body"]) if request["decision"] != "unknown" else None
        if answer is not None and answer.get("trial"):
            self.size_trials[made] = answer["trial"]
        outcome, rule, parts, reason, of = sizecheck.judge(
            answer, check=sizecheck.CHECK, repo=name, issue=number, title=title, kind=kind, paths=paths, depth=depth, split=split,
            max_lines=self.cfg.max_lines(), on_default=lambda path, _repo=name: self.on_default(_repo, path), policy=policy, candidates={c["issue"] for c in candidates},
            tree=self.default_files(name), ticket=f"{title}\n{item.get('body') or ''}")
        if request["decision"] == "unknown":
            reason = triage.reason_line(request["body"]) or reason
        if held is not None and answer is None:
            outcome, rule, reason = held["outcome"], "again.unreadable", held["block"]["reason"]
        beside = decisionnote.find((answer or {}).get("reason"))        # it goes against a decision of the company's (lead/deciding.py)
        if beside and beside["both"] and (stays := self.decision_yields(name, number, item, beside)):
            outcome, rule, parts, of, reason = "whole", "ready.asked", [], 0, f"{stays}. {decisionnote.note(beside['id'], beside['date'])}"
        if outcome == "split":
            tick, day = self.size_today()
            if self.parts_asked() and not self.tracker_ref(name, number, parts):
                self.size_held.add(made)
                self.wait(name, number, "size", "the size check would split it; another ticket's parts are filed this tick, and one ticket's are filed a tick")
                return ""
            if tick >= split.per_tick:
                self.size_held.add(made)
                self.wait(name, number, "size", f"the size check would split it; this tick already split {split.per_tick} (split.per_tick)")
                return ""
            if day >= split.per_day:
                outcome, rule, parts, reason = "whole", "split.per_day", [], f"{split.per_day} tickets were split in the last 24 hours"
        if outcome == "person":
            # Still too wide, and cut `split.max_depth` times already: a
            # person decides the next cut before anything starts.
            self.size_record(made, name, number, "person", rule, depth, reason, request_id=request["request_id"], count=(answer or {}).get("count", 0),
                             title=title)
            self.size_stuck(name, number, depth, reason)
            return "person"
        once = held is not None and held["rule"] == sizecheck.ASKED_ONCE
        if outcome == "question" and held is None:
            rule = sizecheck.ASKED_ONCE    # said on the ticket only when the second reading asks too (`whole_reading`)
        words = ""
        if outcome == "split":
            words = sizecheck.parent_words("split", reason, parts, ready_label=self.cfg.label("ready"), tracker_ref=self.tracker_ref(name, number, parts))
        elif outcome == "duplicate":
            words = sizecheck.parent_words("duplicate", reason, of=of, of_state="open", ready_label=self.cfg.label("ready"))
        elif outcome == "big":
            words = sizecheck.parent_words("big", reason)
        elif outcome in sizecheck.READINESS_HOLDS:
            words = sizecheck.parent_words(outcome, reason, ready_label=self.cfg.label("ready"))
        elif outcome == "whole" and beside:
            words = f"Started as it is. {decisionnote.note(beside['id'], beside['date'])}"
        elif outcome == "whole" and held is not None and not once:
            words = "Started after all: the readiness check had read only the beginning of this ticket. It has read all of it now, and has no question."
        if rule == sizecheck.ASKED_ONCE or (rule == "again.unreadable" and not once):
            words = ""                     # not final yet, or said when it was held
        words = self.public_words(repo, words, outcome, parts)
        text = sanitizer.reveal_hidden(str(item.get("body") or ""), "the ticket")
        self.size_record(made, name, number, outcome, rule, depth, reason, request_id=request["request_id"], parts=parts, of=of,
                         read=(len(text) - sizecheck.shown(text)[1], len(text)),
                         count=(answer or {}).get("count", 0), title=title, words=words, ready=outcome in ("split", "duplicate"))
        return outcome

    def decision_dropped(self, card: str, number: str) -> bool:
        """Was this ticket closed because of that decision before? It is open, so somebody took that back: never a second time."""
        return any(line["card"] == card and line["move"] == "drop" and (decisionnote.find(line["why"]) or {}).get("id") == number for line in self.unstick_ok())

    def decision_yields(self, name: str, number: int, item: dict, beside: dict) -> str:
        """Why this ticket goes on though it goes against a decision, or ''. One a person asked for does, and the decision gets a
        ticket to be brought up to date: a newer word of the owner's stands above an older entry."""
        if self.decision_dropped(f"{name}#{number}", beside["id"]):
            return "It was closed for this once and opened again"
        kept = self.never_dropped(name, number, item)
        if stillfound.ASKED in kept:
            self.decision_outdated(beside, f"{name}#{number}")
        return kept[:1].upper() + kept[1:]

    def decision_outdated(self, beside: dict, card: str) -> None:
        """The ticket for a decision that something asked for since goes against, once while one of its title is open."""
        title = decisionnote.update_title(beside)
        if self.control in self.unlisted or any(i.get("title") == title for i in (self.open_issues.get(self.control) or {}).values()) or any(
                a["type"] == "event_tickets_line" and any(t["title"] == title for t in a["items"]) for a in self.actions):
            return
        ticket, problems = ghosttickets.parse_file(json.dumps([decisionnote.update_ticket(self.control, beside, card)]), ticketshape.goal_ids())
        if ticket:
            self.act("event_tickets_line", f"{card} goes against decision {beside['id']}, and a person asked for it", repo=self.control, issue=0, items=ticket, keys=[])
        else:
            self.warnings.append(f"decision {beside['id']}: its ticket is not of the ticket shape ({'; '.join(problems)[:160]})")

    def plan_gate(self, repo: dict, item: dict, number: int, epoch: str, since, depth: int) -> bool:
        """A ticket the size check found big: its first start
        waits for its plan, the lead's request of kind `plan` (key
        `plan/<repo>/<issue>/<epoch>`). The plan, its definition of done and
        its review go on the ticket (`sizecheck.plan_words`) and on the plan's
        own Split line (the review as `trial`), written before the start.

        Since ticket 2370 it starts only with all three: a plan,
        a definition of done and a recorded review. No plan yet (past
        PLAN_WAIT_MINUTES too), no lead to write one, a plan out of shape or
        one without a review: it keeps waiting, and the waiting line says why
        and since when. The lead is asked through the size queue while no
        plan came; a plan it cannot use is answered once (`never`, its rule)
        and the ticket waits for a person: putting the start label back is a
        new epoch, so a new plan is asked for. True: start it now."""
        name = repo["name"]
        made = sizecheck.key(sizecheck.PLAN, name, number, epoch)
        if made in self.size_decided or any(l["key"] == made and self.lead_line_ok(l) for l in self.split_lines):
            return True
        title = item.get("title") or ""
        held = f"held for its plan since {markers.iso(since)}" if since is not None else "held for its plan"
        request = self.size_requests.get(made)
        if request is not None:
            plan = sizecheck.parse_plan(request["body"]) if request["decision"] == "plan" else None
            if plan is None or plan["review"] is None:
                rule = "plan.unreadable" if plan is None else "plan.unreviewed"
                why = ((triage.reason_line(request["body"]) if request["decision"] == "unknown" else "") or "its plan was not of the shape asked for"
                       if plan is None else "its plan came without a recorded review")
                self.plan_answer(request, rule)
                self.wait(name, number, "size", f"the size check found it big and it is {held}: {why.rstrip('.')}. It starts only with a plan, "
                          f"a definition of done and a recorded review; put `{self.cfg.label('ready')}` back on to ask for a new plan")
                return False
            self.size_trials[made] = plan["review"]
            words = sizecheck.plan_words(plan)
            if policies.repo_public(repo) and publicguard.find(self.cfg, words, private_repos=self.private_names()):
                words = ("Plan receipt. The size check found this big enough to plan first; its plan and its review are kept in the "
                         "system's records, not here, because they name something private.")
            self.size_record(made, name, number, "whole", "plan.in", depth, plan["done_when"], request_id=request["request_id"], title=title,
                             words=words)
            return True
        if len(self.size_queue) < MAX_QUEUE:
            self.size_queue.append(self.size_facts(made, name, number, item, depth, []))
        away = self.lead_away()
        if away:
            self.wait(name, number, "size", f"the size check found it big and it is {held}: {away}, so no plan can be written until a lead reads it")
        elif since is not None and self.now - since > timedelta(minutes=sizecheck.PLAN_WAIT_MINUTES):
            self.wait(name, number, "size", f"the size check found it big and it is {held}: no plan came within {sizecheck.PLAN_WAIT_MINUTES} minutes, "
                      "and the lead is asked again each tick; it does not start without one")
        else:
            self.wait(name, number, "size", "the size check found it big: its first start waits for its plan")
        return False

    def plan_answer(self, request: dict, rule: str) -> None:
        """A plan request the gate cannot use, answered once: `never`, with
        the rule (nothing is filed for the lead)."""
        if any(r["request_id"] == request["request_id"] for r in self.lead_results):
            return
        self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": rule, "repo": request["repo"], "issue": 0})

    def size_stuck(self, name: str, number: int, depth: int, reason: str) -> None:
        """A ticket the size check would cut deeper than policy allows: for a
        person, with a card that says why. Taking the stuck label off starts
        it whole."""
        self.act("stuck", f"too wide to start: split {depth} times already and the size check would cut it again", repo=name, number=number,
                 comment=(f"Not started: the size check finds this still too wide for one attempt ({triage.reason_line(reason).rstrip('.')}), "
                          f"and it was split {depth} times already, so a person decides the next cut.\n\n"
                          f"Needs a person: split it by hand, or remove `{self.cfg.label('stuck')}` (leave `{self.cfg.label('ready')}` on) "
                          "to start it as it is."))

    def narrow_gate(self, repo: dict, item: dict, number: int, epoch: str, labeled_at, rounds: int) -> str | None:
        """When the reviewer turned a ticket down for the last time: None to
        mark it stuck as before (the check is off, or it is a person's kind
        of ticket); '' when it was handled (asked, held, or narrowed); else
        a sentence for the stuck comment: why it could not be narrowed."""
        split = self.split_policy()
        if split is None or epoch == "0":
            return None
        name = repo["name"]
        policy = self.ghost_policy.get("policy")
        kind, paths = self.ticket_scope(name, number)
        if kind and (kind in policy.never_kinds or kind in policy.ask_kinds):
            return None
        made = sizecheck.key(sizecheck.NARROW, name, number, epoch)
        line = next((l for l in self.split_lines if l["key"] == made and self.lead_line_ok(l)), None)
        if line is not None:
            if line["outcome"] == "narrow":
                self.wait(name, number, "split", "narrowed into smaller tickets after its reviews; it is closed as split")
                return ""
            return f"The size check found no narrower ticket that would pass: {line['block']['reason'].rstrip('.')}."
        if self.owner_opened(name, number, item):
            return None                        # its narrowing closes it, and an owner opened it again: a stop, and VECTOR's to move
        title = item.get("title") or ""
        rejected = [e for e in self.verdicts(name, number) if (e.at is None or e.at >= labeled_at)
                    and ((e.verdict == "request_changes" and e.error not in markers.PRE_GATE_ERRORS) or (e.verdict == "approve" and e.risk != "low"))]
        dont = [prompts.one_line(reason, sizecheck.MAX_FINDING) for e in rejected for reason in e.reasons[:2] if str(reason).strip()][-sizecheck.MAX_FINDINGS:]
        depth = self.split_depth(name, number)
        # Narrowed once only (rule 8 of the stopped tickets, 1 Dec 2026): a
        # part of a narrowing that the reviewer sends back for the last time
        # goes to the coordinator with what was tried, not narrowed again.
        parent = self.split_parent(name, number)
        cut = self.split_line_of(parent) if parent else None
        if cut is not None and cut["outcome"] == "narrow":
            tried = prompts.one_line(str((cut.get("block") or {}).get("reason") or ""), 200).rstrip(".")
            objected = "; ".join(dont[:3])
            reason = (f"it is part of a narrowing of {parent[0]}#{parent[1]} already ({tried or 'no reason recorded'}), and the reviewer sent this part "
                      f"back too" + (f": {objected}" if objected else ""))
            self.size_record(made, name, number, "person", "narrow.once", depth, reason, dont=dont, title=title)
            return f"Narrowed once already and sent back again, so it goes to the coordinator with what was tried: {reason}."
        request = self.size_requests.get(made)
        if request is None:
            away = self.lead_away()
            if away:
                # Nobody to narrow it: a person now, not after three windows.
                self.size_record(made, name, number, "person", "narrow.no-lead", depth, away, dont=dont, title=title)
                return f"No size check could narrow it: {away}."
            last = max((e.at for e in rejected if e.at is not None), default=labeled_at)
            # A check that did not answer in time is asked again, twice (rule 1
            # of the stopped tickets, 1 Dec 2026: a timed-out check is retried,
            # not a stop), each its own window; then it stops, saying so.
            window = timedelta(minutes=split.wait_minutes)
            tries = int((self.now - last) / window) + 1 if self.now > last else 1
            if tries > SIZE_TRIES:
                reason = f"the size check did not answer within {split.wait_minutes} minutes, {SIZE_TRIES} times"
                self.size_record(made, name, number, "person", "narrow.no-answer", depth, reason, dont=dont, title=title)
                return f"The size check did not answer in time, {SIZE_TRIES} times, so it was not narrowed."
            if len(self.size_queue) < MAX_QUEUE:
                self.size_queue.append(self.size_facts(made, name, number, item, depth, [], findings=dont))
            self.wait(name, number, "size", "the reviewer sent it back for the last time; the size check is looking for a narrower ticket"
                      + (f" (asked again: try {tries} of {SIZE_TRIES})" if tries > 1 else ""))
            return ""
        answer = sizecheck.parse_answer(request["body"]) if request["decision"] != "unknown" else None
        if answer is not None and answer.get("trial"):
            self.size_trials[made] = answer["trial"]
        outcome, rule, parts, reason, _of = sizecheck.judge(
            answer, check=sizecheck.NARROW, repo=name, issue=number, title=title, kind=kind, paths=paths, depth=depth, split=split,
            max_lines=self.cfg.max_lines(), on_default=lambda path, _repo=name: self.on_default(_repo, path), policy=policy, candidates=set(), dont=dont,
            tree=self.default_files(name), ticket=f"{title}\n{item.get('body') or ''}")
        if outcome == "narrow":
            tick, day = self.size_today()
            if self.parts_asked():
                self.size_held.add(made)
                self.wait(name, number, "size", "the size check would narrow it; another ticket's parts are filed this tick, and one ticket's are filed a tick")
                return ""
            if tick >= split.per_tick:
                self.size_held.add(made)
                self.wait(name, number, "size", f"the size check would narrow it; this tick already split {split.per_tick} (split.per_tick)")
                return ""
            if day >= split.per_day:
                outcome, rule, parts, reason = "person", "narrow.per_day", [], f"{split.per_day} tickets were split in the last 24 hours"
        if outcome == "narrow":
            words = self.public_words(repo, sizecheck.parent_words("narrow", reason, parts, rounds=self.cfg.limit("max_review_rounds")), "narrow", parts)
            self.size_record(made, name, number, "narrow", rule, depth, reason, request_id=request["request_id"], parts=parts, dont=dont,
                             count=(answer or {}).get("count", 0), title=title, words=words, close=True, narrow=True)
            self.wait(name, number, "split", "narrowed into smaller tickets after its reviews; it is closed as split")
            return ""
        self.size_record(made, name, number, "person", rule, depth, reason, request_id=request["request_id"], dont=dont,
                         count=(answer or {}).get("count", 0), title=title)
        return f"The size check found no narrower ticket that would pass: {triage.reason_line(reason).rstrip('.')}."

    def cut_again(self, line: dict) -> str:
        """The key under which a too large run's cut is asked for once more, or '': the first one was refused for a file it
        named. Until 2026-12-28 a file the part was to make was refused like a wrong one. A key of its own, as
        for `whole_reading`: the lead reads a key once."""
        if line["kind"] != sizecheck.LARGE or line["rule"] != f"{sizecheck.LARGE}.not-on-default" or any(
                l["kind"] == sizecheck.LARGE and l["repo"] == line["repo"] and l["issue"] == line["issue"] and markers.epoch_of(l["at"]) == line["epoch"]
                for l in self.split_lines):
            return ""
        return sizecheck.key(sizecheck.LARGE, line["repo"], line["issue"], markers.epoch_of(line["at"]))

    def large_gate(self, repo: dict, item: dict, number: int, epoch: str, record: str) -> bool:
        """A ticket whose last run was refused as too large for one change
        (its record says how many lines each file took; docs/lead.md,
        "Moving stopped work on"): the size check is asked to cut it by file
        area, in the order the parts must land. Split, the parts are filed
        and the parent waits on them, no longer stuck. True while that is
        under way or done; False when it could not be cut (or the check is
        off): then the lead moves it on another way (agentlib/unstick.py,
        `too_large`). When no model cuts it (the lead is away, or its answer
        is unreadable or does not split it), code cuts it by file area from
        the record's own lines per file (`sizecheck.after_run`),
        recorded as `split.after-run` and filed as any split."""
        split = self.split_policy()
        if split is None or epoch == "0":
            return False
        name = repo["name"]
        made = sizecheck.key(sizecheck.LARGE, name, number, epoch)
        line = next((l for l in self.split_lines if l["key"] == made and self.lead_line_ok(l)), None)
        if line is not None and self.cut_again(line):
            made = self.cut_again(line)
            line = next((l for l in self.split_lines if l["key"] == made and self.lead_line_ok(l)), None)
        if line is not None:
            if line["outcome"] == "split":
                self.wait(name, number, "split", "too large for one change: split into parts by the size check; it waits on them")
                return True
            return False
        if made in self.size_decided:
            return self.size_decided[made]["outcome"] == "split"
        title = item.get("title") or ""
        kind, paths = self.ticket_scope(name, number)
        depth = self.split_depth(name, number)
        table = [prompts.one_line(row, sizecheck.MAX_FINDING) for row in preflight.size_table(record).splitlines() if row.startswith("|")][2:]
        findings = ([prompts.one_line(preflight.size_line(record), sizecheck.MAX_FINDING)] + table)[:sizecheck.MAX_FINDINGS]
        policy = self.ghost_policy.get("policy")

        def on_default(path: str, _repo: str = name):
            return self.on_default(_repo, path)

        def by_code() -> tuple:
            return sizecheck.after_run(record, repo=name, issue=number, title=title, kind=kind, paths=paths, depth=depth, split=split,
                                       max_lines=self.cfg.max_lines(), policy=policy, on_default=on_default)

        request = self.size_requests.get(made)
        answer = None
        if request is None:
            if not self.lead_away():
                if len(self.size_queue) < MAX_QUEUE:
                    self.size_queue.append({**self.size_facts(made, name, number, item, depth, [], findings=findings), "kind": sizecheck.LARGE})
                self.wait(name, number, "size", "too large for one change: the size check is cutting it into parts")
                return True
            # Nobody to cut it: code cuts it by area, or it stays as before
            # (nothing recorded, so a lead that comes back is still asked).
            outcome, rule, parts, reason, _of = by_code()
            if outcome != "split":
                return False
        else:
            answer = sizecheck.parse_answer(request["body"]) if request["decision"] != "unknown" else None
            if answer is not None and answer.get("trial"):
                self.size_trials[made] = answer["trial"]
            outcome, rule, parts, reason, _of = sizecheck.judge(
                answer, check=sizecheck.LARGE, repo=name, issue=number, title=title, kind=kind, paths=paths, depth=depth, split=split,
                max_lines=self.cfg.max_lines(), on_default=on_default, policy=policy, candidates=set(),
                tree=self.default_files(name), ticket=f"{title}\n{item.get('body') or ''}",
                run_files={path for path, _lines in sizecheck.record_files(record) or ()})
            if outcome != "split":
                # The lead's answer was unreadable or did not cut it: code
                # cuts it by area when it can; otherwise the lead's own
                # outcome and rule stand.
                cut = by_code()
                if cut[0] == "split":
                    outcome, rule, parts, reason, _of = cut
                    answer = None
        request_id = request["request_id"] if request is not None else ""
        if outcome == "split":
            tick, day = self.size_today()
            if self.parts_asked() and not self.tracker_ref(name, number, parts):
                self.size_held.add(made)
                self.wait(name, number, "size", "the size check would split it; another ticket's parts are filed this tick, and one ticket's are filed a tick")
                return True
            if tick >= split.per_tick or day >= split.per_day:
                self.size_held.add(made)
                self.wait(name, number, "size", f"the size check would split it; the split caps are reached (split.per_tick, split.per_day)")
                return True
            words = self.public_words(repo, sizecheck.parent_words("split", reason, parts, ready_label=self.cfg.label("ready"),
                                                                   tracker_ref=self.tracker_ref(name, number, parts)), "split", parts)
            action = self.size_record(made, name, number, "split", rule, depth, reason, request_id=request_id, parts=parts,
                                      count=(answer or {}).get("count", len(parts)), title=title, words=words, ready=True)
            action["unstuck"] = True
            self.wait(name, number, "split", "too large for one change: split into parts by the size check; it waits on them")
            return True
        self.size_record(made, name, number, "person", rule, depth, reason, request_id=request_id, count=(answer or {}).get("count", 0),
                         title=title)
        return False

    def lead_size(self, request: dict, answer) -> None:
        """A size request of the lead's (its answer to one check), answered
        once what it asked about is decided: `never`, with the outcome as
        the rule (nothing is filed for the lead). Held by this tick's cap,
        or for a repository that could not be listed: no answer, so it
        comes again."""
        made = request["key"]
        if any(r["request_id"] == request["request_id"] for r in self.lead_results):
            return                         # answered already this tick (plan_gate: a plan it cannot use)
        decided = self.size_decided.get(made) or next((l for l in self.split_lines if l["key"] == made and self.lead_line_ok(l)), None)
        if decided is not None:
            answer(request["request_id"], "never", f"size.{decided['outcome']}", request["repo"], 0)
            return
        parsed = sizecheck.parse_key(made)
        if made in self.size_held or (parsed and parsed["repo"] in self.unlisted):
            return
        if self.split_policy() is None:
            answer(request["request_id"], "never", "size-off", request["repo"], 0)
            return
        if any(entry["key"] == made for entry in self.size_queue):
            return
        answer(request["request_id"], "never", "size-not-asked", request["repo"], 0)

    # ------------------------------------------------------------- after

    def split_request_ok(self, entry: dict) -> bool:
        """Does a request line of the parts count? Written by a tick.yml run
        that checks out, for a ticket whose Split line (split or narrow)
        counts."""
        return entry["repo"] in self.included_names() and self.run_ok(entry["run"], ("tick.yml",), at=entry["at"]) and any(
            line["repo"] == entry["repo"] and line["issue"] == entry["issue"] and line["outcome"] in ("split", "narrow") and line["at"] <= entry["at"]
            and self.lead_line_ok(line) for line in self.split_lines)

    def split_who(self, entry: dict) -> dict:
        """Who filed a part: the size check (display only)."""
        narrow = any(line["repo"] == entry["repo"] and line["issue"] == entry["issue"] and line["outcome"] == "narrow" for line in self.split_lines)
        return {"source": sizecheck.SOURCE, "ghost": "", "callsign": "", "role": "", "session": "", "narrow": narrow}

    def elsewhere(self) -> None:
        """Work its run found belongs in another repository, or in this one
        and another (agentlib/otherrepo.py): each hand-over line in the
        Reviews ledger that counts, decided once, by code. It counts when a
        work run for that ticket wrote it, the ticket is open and still
        stopped on that same start, and nobody has decided it. Split by
        repository, the parts are filed as any split's are, and the start and
        the blocked label come off: it waits on them. One that may not start
        unasked waits on the lead's lane (`handed_waits`), and for the owner's
        yes when only the owner decides it (planner.py `groom`); a ticket the
        tracker has no item of cannot say so, and stays whole with the lead.
        Otherwise the reason is recorded, the lead reads it with the ghost's
        (unstickplan.py `stop_words`), and the stop stays the lead's to move
        on. A `person` line speaks for the hand-over it was written about: a
        run that handed over again since is read anew, and so is one refused
        by a rule of `otherrepo.WAITS` before 2026-12-25, when no part could
        wait."""
        split, policy = self.split_policy(), (self.ghost_policy or {}).get("policy")
        if split is None or policy is None:
            return
        ready, blocked, newest = self.cfg.label("ready"), self.cfg.label("blocked"), set()
        for line in otherrepo.lines(self.review_comments, ACTIONS_BOT):
            name, number = line["repo"], line["issue"]
            if (name, number, line["epoch"]) in newest:
                continue                       # that start's run handed over again since
            newest.add((name, number, line["epoch"]))
            repo = next((r for r in self.included if r["name"] == name), None)
            if repo is None or name in self.unlisted:
                continue
            item, made = self.open_issues.get(name, {}).get(number), sizecheck.key(otherrepo.KIND, name, number, line["epoch"])
            if item is None or not {ready, blocked} <= _labels(item) or made in self.size_decided:
                continue
            stands = next((l for l in reversed(self.split_lines) if l["key"] == made and self.lead_line_ok(l)), None)
            fresh = stands is None or line["at"] > stands["at"]
            if stands is not None and (stands["outcome"] != "person" or not fresh and (
                    stands["rule"] not in otherrepo.WAITS or self.split_tracker_line(name, number) is None)):
                continue                       # nothing new to read it by: no item of the tracker, no lane for a part to wait on
            if not self.run_ok(line["run"], ("work.yml",), lambda p, _n=name, _i=number: p["kind"] == "work" and p["repo"] == _n and p["issue"] == _i
                               and p["mode"] == "new", at=line["at"]):
                continue
            began = (self._run_cache.get(line["run"]) or {}).get("created_at")
            if not began or markers.epoch_of(markers.parse_time(began)) < line["epoch"]:
                continue                       # a run from before this start cannot speak for it
            found = self.started_at(name, number, self.gh.issue_events(self.org, name, number))
            if found is None or markers.epoch_of(found[1]) != line["epoch"]:
                continue                       # started again since: another run's to say
            if not self.own_block(name, number, line["epoch"], markers.epoch_of(line["at"])):
                continue                       # someone took the block off, or put one on: the ticket is theirs to say
            kind, paths = self.ticket_scope(name, number)
            depth, title = self.split_depth(name, number), item.get("title") or ""
            outcome, rule, parts, reason = otherrepo.judge(line, title=title, kind=kind, paths=paths, depth=depth, split=split,
                                                           included=self.included_names(), max_lines=self.cfg.max_lines(), policy=policy, on_default=self.on_default,
                                                           asks=policies.reserved_glob)
            if outcome == "split" and not self.tracker_ref(name, number, parts):
                waits = next(((n, *found) for n, found in enumerate(self.handed_waits(name, number, parts), 1) if found[0]), None)
                if waits:
                    outcome, rule, parts, reason = "person", waits[1], [], f"Part {waits[0]}: {waits[2]}"
            if not fresh and outcome == "person" and rule == stands["rule"]:
                continue                       # read anew, and the same: its line stands
            words = ""
            if outcome == "split" and self.parts_asked():
                continue                       # parts filed as a request are keyed by this tick's run (a tracker ticket's too, when it can't hold
                #                                one): one ticket's a tick, the next one next tick
            if outcome == "split":
                words = self.public_words(repo, otherrepo.parent_words(reason, parts, self.tracker_ref(name, number, parts), ready,
                                                                          self.handed_waits(name, number, parts)), "elsewhere", parts)
            action = self.size_record(made, name, number, outcome, rule, depth, reason, parts=parts, count=len(line["parts"]), title=title,
                                      words=words, ready=outcome == "split")
            action["unblocked"] = outcome == "split"

    def split_follow(self) -> None:
        """What a tick that died left of a decision, done from its line, for
        FOLLOW: the parts' request line, the comment, the start label off
        (split, duplicate: only while the label is still the one the check
        decided on) or the ticket closed (narrow)."""
        if self.split_policy() is None and not self.split_lines:
            return
        entries = ghosttickets.request_entries(self.review_comments, ACTIONS_BOT)
        for line in self.split_lines:
            if line["outcome"] not in ("split", "narrow", "duplicate") or self.now - line["at"] > FOLLOW or line["key"] in self.size_decided:
                continue
            name, number = line["repo"], line["issue"]
            if name in self.unlisted or name not in self.included_names() or not self.lead_line_ok(line):
                continue
            item = self.open_issues.get(name, {}).get(number)
            missing = line["outcome"] != "duplicate" and not any(
                e["source"] == sizecheck.SOURCE and e["repo"] == name and e["issue"] == number and e["at"] >= line["at"] for e in entries)
            # A split of a tracker item's copy files its parts as the item's
            # sub-items (GS-909), never a request line: again when the Tracker
            # ledger lacks any of them (the tick died after the Split line).
            tracked, to_tracker = None, False
            if missing and line["outcome"] == "split":
                tracked, made = self.tracker_parts(name, number, line["block"]["children"])
                if tracked is not None:
                    known = {l["key"] for l in self.tracker_lines}
                    missing, to_tracker = False, not {m["key"] for m in made} <= known
            unready = close = False
            # Work moved to another repository: a tick that died between taking the two labels off left it blocked with no start.
            lift = item is not None and line["rule"] == otherrepo.RULE and self.cfg.label("blocked") in _labels(item) \
                and self.own_block(name, number, sizecheck.parse_key(line["key"])["epoch"], self.handed_at(line))
            half = lift and self.cfg.label("ready") not in _labels(item)
            if item is not None and line["outcome"] in ("split", "duplicate") and self.cfg.label("ready") in _labels(item):
                try:
                    found = self.started_at(name, number, self.gh.issue_events(self.org, name, number))
                except GitHubError:
                    found = None
                # A second reading's line (`whole_reading`) has the hold's time in its key, which is after the label's.
                unready = found is not None and markers.epoch_of(found[1]) <= line["epoch"]
            if item is not None and line["outcome"] == "narrow":
                close = True
            if not (missing or unready or close or to_tracker or half):
                continue
            if missing and self.parts_asked():
                continue                       # one request a tick, as for a first decision: its parts' keys are this tick's run
            parts = line["block"]["children"]
            if to_tracker:
                self.split_to_tracker(name, number, parts)
            in_tracker, moved = tracked["ref"] if tracked is not None else "", line["rule"] == otherrepo.RULE
            words = (otherrepo.parent_words(line["block"]["reason"], parts, in_tracker, self.cfg.label("ready"), self.handed_waits(name, number, parts)) if moved else
                     sizecheck.parent_words(line["outcome"], line["block"]["reason"], parts, of=line["block"]["of"],
                                            ready_label=self.cfg.label("ready"), rounds=self.cfg.limit("max_review_rounds"),
                                            tracker_ref=in_tracker))
            words = self.public_words(next((r for r in self.included if r["name"] == name), None), words, "elsewhere" if moved else line["outcome"], parts)
            self.actions.append({"type": "size", "why": f"the size check's decision ({line['outcome']}) is in the Split ledger; finishing it",
                                 "repo": name, "issue": number, "key": line["key"], "outcome": line["outcome"], "rule": line["rule"],
                                 "depth": line["depth"], "request_id": line["request"], "block": line["block"], "note": "",
                                 "comment": words if (unready or close) else "", "unready": unready, "close": close, "unblocked": lift and (unready or half),
                                 "narrow": line["outcome"] == "narrow", "recorded": True, "request_line": missing})

    def handed_at(self, made: dict) -> str:
        """When the hand-over a `split.elsewhere` line decided was recorded: the newest one of that start from before the line, or ''."""
        return max((markers.epoch_of(l["at"]) for l in otherrepo.lines(self.review_comments, ACTIONS_BOT)
                    if (l["repo"], l["issue"], l["epoch"]) == (made["repo"], made["issue"], made["epoch"]) and l["at"] <= made["at"]), default="")

    def own_block(self, repo: str, number: int, epoch: str, told: str = "") -> bool:
        """Whether the blocked label on a ticket is the one its run left:
        since the start `epoch` names, or since `told`, the bot put it on
        once, and nothing else happened to either label but the bot taking the
        start off. A block someone put on, or one put on again, is not this
        move's to lift. `told`: when the run recorded its hand-over, which it
        does before it blocks the ticket. A block from before that has another
        reason, and what was put on and taken off before it is over: a ticket
        whose question was answered handed over twice on one start (2026-12-25,
        lab-infra#2371), and its second block was held to be somebody else's."""
        ready, blocked = self.cfg.label("ready"), self.cfg.label("blocked")
        try:
            events = self.gh.issue_events(self.org, repo, number)
        except GitHubError:
            return False
        since = sorted((e for e in events if e.get("created_at") and (e.get("label") or {}).get("name") in (ready, blocked)
                        and markers.epoch_of(markers.parse_time(e["created_at"])) > epoch
                        and markers.epoch_of(markers.parse_time(e["created_at"])) >= told), key=lambda e: e["created_at"])
        on = ready in _labels(self.open_issues.get(repo, {}).get(number) or {})
        return [(e["event"], e["label"]["name"], _login(e, "actor")) for e in since] == \
            [("labeled", blocked, self.cfg.bot_login)] + ([] if on else [("unlabeled", ready, self.cfg.bot_login)])

    def split_close(self) -> None:
        """A ticket the size check split closes when every part is done: each
        part has its issue, and each was closed as completed. A part still a
        proposal in the tracker, or closed without being done, keeps it open
        for a person. Not while the start label is back on it (a person
        started it whole)."""
        looked = 0
        entries = None
        for line in self.split_lines:
            if line["outcome"] != "split" or looked >= MAX_CLOSE_LOOKS:
                continue
            name, number = line["repo"], line["issue"]
            item = self.open_issues.get(name, {}).get(number)
            if item is None or name in self.unlisted or self.cfg.label("ready") in _labels(item) or not self.lead_line_ok(line):
                continue
            if entries is None:
                entries = ghosttickets.request_entries(self.review_comments, ACTIONS_BOT)
            mine = [e for e in entries if e["source"] == sizecheck.SOURCE and e["repo"] == name and e["issue"] == number and e["at"] >= line["at"]]
            if not mine:
                continue
            keys = [ghosttickets.key(mine[0]["run"], sizecheck.SOURCE, n) for n in range(1, len(mine[0]["items"]) + 1)]
            parts = [next((g for g in self.ghost_lines if g["key"] == made), None) for made in keys]
            if not parts or any(p is None or not p["issue"] or p["repo"] in self.unlisted or p["issue"] in self.open_issues.get(p["repo"], {})
                                for p in parts):
                continue
            if self.owner_opened(name, number, item):
                continue                       # closed so once, and an owner opened it again: VECTOR's (agentlib/reopened.py)
            looked += 1
            try:
                done = all((self.gh.issue(self.org, p["repo"], p["issue"]).get("state_reason") or "completed") == "completed" for p in parts)
            except GitHubError as error:
                self.warnings.append(f"{name}#{number}: its parts could not be read ({error.status}); it is not closed this tick")
                continue
            if not done:
                continue
            refs = ", ".join(f"{p['repo']}#{p['issue']}" if p["repo"] != name else f"#{p['issue']}" for p in parts)
            self.act("split_close", f"every part the size check cut it into is done ({refs})", repo=name, number=number,
                     comment=self.public_words(next((r for r in self.included if r["name"] == name), None),
                                               f"Done: every part it was split into is done ({refs}). Closing this one.", "closed"))
