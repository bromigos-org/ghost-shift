"""The size check in the planner (agentlib/sizecheck.py; docs/how-it-works.md,
"The size check").

A mixin of the planner's `_Planner`, kept apart so the planner's own file
stays readable: everything here reads what the planner already loaded (the
ledgers, the open issues, the lead's requests) and decides by code. It
changes nothing; what it decides is an action for act.py, like any other.

    size_gate      before a ticket's first start: started as it is, or held
                   for the check, or split, or not started as a duplicate
    narrow_gate    when the reviewer turned a ticket down for the last time:
                   narrowed into smaller tickets, or a person's, with a card
                   that says so
    lead_size      the lead's answers (requests of kind `size`), answered
                   once what they asked is decided
    split_follow   whatever a tick that died left of a decision, from its
                   line in the Split ledger
    split_close    a ticket that was split closes when every part is done
"""

from __future__ import annotations

import re
from datetime import timedelta

from . import ghosttickets, markers, policy as policies, preflight, prompts, publicguard, sanitizer, sizecheck, triage
from .github import ACTIONS_BOT, GitHubError

FOLLOW = timedelta(hours=48)      # how long a decision's line is followed up
MAX_CLOSE_LOOKS = 5               # split tickets whose parts are looked up per tick
SIZE_TRIES = 3                    # windows the size check is given before a narrowing stops (rule 1: retried twice)
MAX_QUEUE = 10                    # tickets the feed asks the lead to check at once (4 until 2 Dec 2026, when 15 waited for their first start; the feed file is near its byte budget)
LEAD_AWAY_MINUTES = 15             # a lead not heard from this long cannot answer the size check (`split.no-lead`)
_SPLIT_KEY = re.compile(r"^ghost/([0-9]{1,15})/split/([1-9])$")


def _labels(item: dict) -> set:
    return {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}


def _login(item: dict, key: str = "user") -> str:
    return ((item or {}).get(key) or {}).get("login") or ""


class SizeChecks:
    """Mixed into the planner: `self` is a `_Planner`."""

    def size_init(self) -> None:
        self.split_lines: list[dict] = []
        # The tickets the lead is asked to check (the status feed's `size_check`).
        self.size_queue: list[dict] = []
        # The lead's answers this tick, by key, as parsed (policy.parse_request).
        self.size_requests: dict[str, dict] = {}
        # What this tick decided, by key: the `size` action.
        self.size_decided: dict[str, dict] = {}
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
            if not isinstance(raw, dict) or raw.get("kind") != policies.SIZE_KIND:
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

    def split_depth(self, name: str, number: int) -> int:
        """How many splits deep a ticket is: 0 for one nobody cut, else one
        more than the ticket it was cut from."""
        found = self.split_parent(name, number)
        if found is None:
            return 0
        line = self.split_line_of(found)
        return (line["depth"] + 1) if line else 1

    def split_waits_for(self, name: str, number: int) -> str:
        """For a part that must land after the one before it: what it waits
        for ('' for nothing). It waits while that part has no issue yet or
        it is still open."""
        found = self.split_parent(name, number)
        if found is None or found[2] < 2:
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
        """Issues of a repository closed in the last CANDIDATE_DAYS, once a
        tick; [] when they cannot be listed (said)."""
        if name not in self._closed_recent:
            since = markers.iso(self.now - timedelta(days=sizecheck.CANDIDATE_DAYS))
            try:
                found = [i for i in self.gh.closed_items(self.org, name, since) if "pull_request" not in i and (i.get("closed_at") or since) >= since]
            except GitHubError as error:
                self.warnings.append(f"{name}: closed issues could not be listed for the size check ({error.status})")
                found = []
            self._closed_recent[name] = found
        return self._closed_recent[name]

    def related(self, name: str, number: int) -> set:
        """A ticket's own family: the ticket it was cut from, the parts cut
        from it or from that one. Never a duplicate of each other."""
        out = {number}
        found = self.split_parent(name, number)
        if found is not None and found[0] == name:
            out.add(found[1])
        roots = {number} | ({found[1]} if found is not None and found[0] == name else set())
        for line in self.ghost_lines:
            if "/split/" in line["key"] and line["repo"] == name and line["origin"][0] == name and line["origin"][1] in roots and line["issue"]:
                out.add(line["issue"])
        return out

    def size_candidates(self, name: str, number: int, item: dict) -> tuple[int, list]:
        """(a ticket with the same key as this one, by the engine's own key;
        the tickets whose titles agree with this one's, open or closed in
        the last CANDIDATE_DAYS) for the check's duplicate question."""
        family = self.related(name, number)
        mine = sizecheck.engine_key(item.get("body"))
        others = [(n, i, "open") for n, i in sorted(self.open_issues.get(name, {}).items()) if n not in family]
        others += [(int(i["number"]), i, "closed") for i in self.closed_recent(name) if int(i.get("number") or 0) not in family]
        if mine:
            same = next((n for n, i, _state in others if sizecheck.engine_key(i.get("body")) == mine), 0)
            if same:
                return same, []
        title = item.get("title") or ""
        found = [{"issue": n, "title": prompts.one_line(i.get("title") or "", 120), "state": state} for n, i, state in others
                 if ghosttickets.titles_agree(i.get("title") or "", title)]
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
                                                                       "duplicate": "the same as another", "person": "went to a person"}[line["outcome"]]})
        for item in self.closed_recent(name):
            theirs = set(re.findall(r"[a-z0-9]+", str(item.get("title") or "").casefold()))
            if words and theirs and len(words & theirs) / len(words | theirs) >= 0.3:
                stuck = self.cfg.label("stuck") in _labels(item)
                out.append({"title": prompts.one_line(item.get("title") or "", 120),
                            "ended": "stuck, then closed" if stuck else ("done" if item.get("state_reason") != "not_planned" else "closed, not done")})
        return out[:sizecheck.MAX_SIMILAR]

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
        tick = len([a for a in self.size_decided.values() if a["outcome"] in ("split", "narrow")])
        day = len([line for line in self.split_lines if line["outcome"] in ("split", "narrow") and line["at"] >= self.now - timedelta(hours=24)])
        return tick, day + tick

    def public_words(self, repo: dict, words: str, outcome: str, parts=()) -> str:
        """The comment as it may be written on a public repository's ticket:
        the model's words only when none of the business's private terms is
        in them (agentlib/publicguard.py), else fixed words."""
        if not words or not policies.repo_public(repo) or not publicguard.find(self.cfg, words, private_repos=self.private_names()):
            return words
        return {"split": f"Not started: the size check split this into {len(parts)} smaller tickets, filed under it. It closes when they are all done. "
                         f"To start it whole after all, put `{self.cfg.label('ready')}` back on.",
                "narrow": f"The reviewer sent this back, so it was narrowed into {len(parts)} smaller ticket(s) instead of marked stuck. This one is closed.",
                "duplicate": f"Not started: the size check found the same outcome in another ticket. Put `{self.cfg.label('ready')}` back on to start it."
                }.get(outcome, "")

    def size_record(self, made: str, name: str, number: int, outcome: str, rule: str, depth: int, reason: str, *, request_id: str = "",
                    parts=(), of: int = 0, dont=(), count: int = 0, title: str = "", words: str = "", ready: bool = False, close: bool = False,
                    narrow: bool = False) -> dict:
        """A decision, as the `size` action: its Split line first (act.py),
        then what follows from it. Recorded once per key per tick."""
        data = sizecheck.block(reason, [dict(p) for p in parts], of, dont, count, title, self.size_trials.get(made))
        note = {"whole": "started as it is", "split": f"split into {len(parts)}", "duplicate": f"the same as #{of}",
                "narrow": f"narrowed into {len(parts)}", "person": "for a person"}[outcome]
        action = {"type": "size", "why": f"the size check: {note} ({rule})", "repo": name, "issue": number, "key": made, "outcome": outcome,
                  "rule": rule, "depth": depth, "request_id": request_id or sizecheck.NO_REQUEST, "block": data,
                  "note": f"{name}#{number}: {note} ({rule})", "comment": words, "unready": ready, "close": close, "narrow": narrow,
                  "recorded": False, "request_line": outcome in ("split", "narrow")}
        self.size_decided[made] = action
        self.actions.append(action)
        return action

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
        if outcome == "whole":
            waits = self.split_waits_for(name, number)
            if waits:
                self.wait(name, number, "split", f"a part of a split ticket: it starts after {waits} has landed")
                return False
            return True
        if outcome == "split":
            self.wait(name, number, "split", "split into smaller tickets by the size check; it closes when they are done")
        elif outcome == "person" and line is not None:
            # Decided by an earlier tick that died before marking it.
            self.size_stuck(name, number, line["depth"], line["block"]["reason"])
        elif outcome == "duplicate":
            self.wait(name, number, "split", "not started: the size check found the same outcome in another ticket")
        return False

    def size_decide(self, repo: dict, item: dict, number: int, epoch: str, labeled_at, made: str, split) -> str:
        """The size check for a ticket nobody decided yet: '' while it waits
        (asked, or held by the tick's cap), else the outcome recorded."""
        name = repo["name"]
        # A person put the start label back on after the check split it, found
        # it a duplicate or stopped it for a person: that is a person's
        # decision to start it whole.
        if any(l["repo"] == name and l["issue"] == number and l["kind"] == sizecheck.CHECK and l["outcome"] in ("split", "duplicate", "person")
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
            state = "open" if same in self.open_issues.get(name, {}) else "closed"
            self.size_record(made, name, number, "duplicate", "duplicate.key", depth, f"it carries the same system key as #{same}", of=same,
                             title=title, words=sizecheck.parent_words("duplicate", "it carries the same system key", of=same, of_state=state,
                                                                       ready_label=self.cfg.label("ready")), ready=True)
            return "duplicate"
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
            max_lines=self.cfg.limit("max_changed_lines"), on_default=lambda path, _repo=name: self.on_default(_repo, path), policy=policy, candidates={c["issue"] for c in candidates})
        if request["decision"] == "unknown":
            reason = triage.reason_line(request["body"]) or reason
        if outcome == "split":
            tick, day = self.size_today()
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
        words = ""
        if outcome == "split":
            words = sizecheck.parent_words("split", reason, parts, ready_label=self.cfg.label("ready"))
        elif outcome == "duplicate":
            words = sizecheck.parent_words("duplicate", reason, of=of, of_state="open" if of in self.open_issues.get(name, {}) else "closed",
                                           ready_label=self.cfg.label("ready"))
        words = self.public_words(repo, words, outcome, parts)
        self.size_record(made, name, number, outcome, rule, depth, reason, request_id=request["request_id"], parts=parts, of=of,
                         count=(answer or {}).get("count", 0), title=title, words=words, ready=outcome in ("split", "duplicate"))
        return outcome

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
            max_lines=self.cfg.limit("max_changed_lines"), on_default=lambda path, _repo=name: self.on_default(_repo, path), policy=policy, candidates=set(), dont=dont)
        if outcome == "narrow":
            tick, day = self.size_today()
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

    def large_gate(self, repo: dict, item: dict, number: int, epoch: str, record: str) -> bool:
        """A ticket whose last run was refused as too large for one change
        (its record says how many lines each file took; docs/lead.md,
        "Moving stopped work on"): the size check is asked to cut it by file
        area, in the order the parts must land. Split, the parts are filed
        and the parent waits on them, no longer stuck. True while that is
        under way or done; False when it could not be cut (or the check is
        off): then the lead moves it on another way (agentlib/unstick.py,
        `too_large`)."""
        split = self.split_policy()
        if split is None or epoch == "0":
            return False
        name = repo["name"]
        made = sizecheck.key(sizecheck.LARGE, name, number, epoch)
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
        request = self.size_requests.get(made)
        if request is None:
            if self.lead_away():
                return False
            if len(self.size_queue) < MAX_QUEUE:
                self.size_queue.append({**self.size_facts(made, name, number, item, depth, [], findings=findings), "kind": sizecheck.LARGE})
            self.wait(name, number, "size", "too large for one change: the size check is cutting it into parts")
            return True
        answer = sizecheck.parse_answer(request["body"]) if request["decision"] != "unknown" else None
        if answer is not None and answer.get("trial"):
            self.size_trials[made] = answer["trial"]
        policy = self.ghost_policy.get("policy")
        outcome, rule, parts, reason, _of = sizecheck.judge(
            answer, check=sizecheck.LARGE, repo=name, issue=number, title=title, kind=kind, paths=paths, depth=depth, split=split,
            max_lines=self.cfg.limit("max_changed_lines"), on_default=lambda path, _repo=name: self.on_default(_repo, path), policy=policy, candidates=set())
        if outcome == "split":
            tick, day = self.size_today()
            if tick >= split.per_tick or day >= split.per_day:
                self.size_held.add(made)
                self.wait(name, number, "size", f"the size check would split it; the split caps are reached (split.per_tick, split.per_day)")
                return True
            words = self.public_words(repo, sizecheck.parent_words("split", reason, parts, ready_label=self.cfg.label("ready")), "split", parts)
            action = self.size_record(made, name, number, "split", rule, depth, reason, request_id=request["request_id"], parts=parts,
                                      count=(answer or {}).get("count", 0), title=title, words=words, ready=True)
            action["unstuck"] = True
            self.wait(name, number, "split", "too large for one change: split into parts by the size check; it waits on them")
            return True
        self.size_record(made, name, number, "person", rule, depth, reason, request_id=request["request_id"], count=(answer or {}).get("count", 0),
                         title=title)
        return False

    def lead_size(self, request: dict, answer) -> None:
        """A size request of the lead's (its answer to one check), answered
        once what it asked about is decided: `never`, with the outcome as
        the rule (nothing is filed for the lead). Held by this tick's cap,
        or for a repository that could not be listed: no answer, so it
        comes again."""
        made = request["key"]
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
            unready = close = False
            if item is not None and line["outcome"] in ("split", "duplicate") and self.cfg.label("ready") in _labels(item):
                try:
                    found = self.started_at(name, number, self.gh.issue_events(self.org, name, number))
                except GitHubError:
                    found = None
                unready = found is not None and markers.epoch_of(found[1]) == line["epoch"]
            if item is not None and line["outcome"] == "narrow":
                close = True
            if not (missing or unready or close):
                continue
            parts = line["block"]["children"]
            words = sizecheck.parent_words(line["outcome"], line["block"]["reason"], parts, of=line["block"]["of"],
                                           ready_label=self.cfg.label("ready"), rounds=self.cfg.limit("max_review_rounds"))
            words = self.public_words(next((r for r in self.included if r["name"] == name), None), words, line["outcome"], parts)
            self.actions.append({"type": "size", "why": f"the size check's decision ({line['outcome']}) is in the Split ledger; finishing it",
                                 "repo": name, "issue": number, "key": line["key"], "outcome": line["outcome"], "rule": line["rule"],
                                 "depth": line["depth"], "request_id": line["request"], "block": line["block"], "note": "",
                                 "comment": words if (unready or close) else "", "unready": unready, "close": close,
                                 "narrow": line["outcome"] == "narrow", "recorded": True, "request_line": missing})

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
                     comment=f"Done: every part it was split into is done ({refs}). Closing this one.")
