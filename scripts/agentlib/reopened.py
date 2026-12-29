"""A ticket the system closed or held, and somebody opened again
(docs/how-it-works.md, "A ticket opened again").

Until 2026-12-26 nothing took such a ticket on. Its start label was off, no
label said that it had stopped, and the rule for held copies left a reopened
one alone: PC-Principal#96, closed as a copy of a ticket that had landed a
test file alone, was opened again four minutes later with finished work of its
own and stood in no list.

It goes back to where it stood before the close, and no further:

    ready then (its start label was on, or only   the start label back on,
      the check's word had taken it off)          with the held copies' pace
    anything else: stopped, narrowed without a    VECTOR's list, with what its
      run since, never started                    last run said

Opening an issue again starts nothing by itself. The start label only goes
back where the bot's own start label counts for this ticket already (planner
`label_counts`), so this rule vouches for nothing new; and in a repository
anyone can read, only when who opened it again could have put that label on.
Every other one is VECTOR's to move, whose moves are written down first.

Left alone: a ticket an owner closed, from a card too, unless an owner opened
it again; one an owner stopped or paused; one a person took the start label
off; one that something has; one whose label anybody changed since it was
opened again; and one a person closed, unless the check held it.

A mixin of agentlib/heldcopies.py. It changes nothing: what goes back is an
action for act.py (`size_again`), the rest a card (unstickplan.py
`unstick_cards`). Nothing a model or a person wrote is read here.
"""

from __future__ import annotations

from . import choices as choices_mod, homes, markers, policy as policies, prompts, trackerclose, triage, unstick
from .github import GitHubError

__all__ = ["Reopened", "turn_of", "by_owner", "READS", "back_words", "STARTED", "BY_OWNER", "BY_UNREAD"]

READS = 20                         # reopened tickets whose whole history is read a tick, in a turning order: each is a call
ORDERS = ("stop", "pause", "drop", *choices_mod.CLOSE_KINDS)      # from a card: it stood stopped, or was closed on purpose
UNTRIED_CHARS = 170                # of VECTOR's last words on it that no run has tried
# Why no machine closes a ticket (`owner_opened`; stillfound.py `never_dropped`).
BY_OWNER = "an owner opened it again after it was closed"
BY_UNREAD = "who opened it again could not be read this round"
STARTED = "Starting again: the system closed this, {who} opened it again, and it was ready before that."


def _names(item: dict) -> set:
    return {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}


def back_words(who: str, untried: dict | None) -> str:
    """What VECTOR is told before the last run's own reason. `untried`: its
    last move, when no run has started since."""
    said = f"The system closed this ticket and {who or 'someone'} opened it again."
    words = " ".join(str((untried or {}).get("done_when") or "").replace('"', "'").split())
    if words:
        words = words if len(words) <= UNTRIED_CHARS else "..." + words[-(UNTRIED_CHARS - 3):]
        said += f' No run has tried your last words on it: "{words}" Where they contradict what the run says, change them.'
    return said


def turn_of(gh, org: str, name: str, number: int) -> dict | None:
    """The last close of this open ticket and who undid it (`Reopened.last_turn`), from its whole history."""
    events = sorted((e for e in gh.issue_history(org, name, number) if e.get("created_at")), key=lambda e: markers.parse_time(e["created_at"]))
    turns = [(markers.parse_time(e["created_at"]), e["event"], ((e.get("actor") or {}).get("login") or "")) for e in events if e.get("event") in ("closed", "reopened")]
    closed = next((t for t in reversed(turns) if t[1] == "closed"), None)
    opened = turns[-1] if turns and turns[-1][1] == "reopened" else None
    return None if closed is None or opened is None else {
        "closed": closed[0], "by": closed[2], "opened": opened[0], "who": opened[2],
        "labels": [(markers.parse_time(e["created_at"]), (e.get("label") or {}).get("name"), e["event"] == "labeled", ((e.get("actor") or {}).get("login") or ""))
                   for e in events if e.get("event") in ("labeled", "unlabeled")]}


def by_owner(turn: dict | None, item: dict, owners) -> str:
    """Why no machine closes this ticket, or '': its last close was undone by an owner, or can't be told."""
    if turn is None:
        return BY_UNREAD if item.get("state_reason") == "reopened" else ""
    return BY_OWNER if turn["who"] in owners else ""


class Reopened:
    """Mixed into the planner: `self` is a `_Planner`."""

    def reopened_init(self) -> None:
        self._turns: dict[tuple[str, int], dict | None] = {}
        self._back: dict | None = None

    def last_turn(self, name: str, number: int, item: dict, ask: bool = False) -> dict | None:
        """The last close of this open ticket and who undid it: {"closed",
        "by", "opened", "who", "labels": every label change}, or None when it
        never was closed. GitHub says `reopened` of one; the lab's forge
        doesn't, so there the label the system closes with is the sign; that
        goes when it starts again, so with `ask` the forge is asked anyway."""
        if item.get("state_reason") != "reopened" and trackerclose.ALREADY_DONE not in _names(item) and not (ask and homes.on_forge(self.gh, name)):
            return None
        if (name, number) not in self._turns:
            self._turns[(name, number)] = turn_of(self.gh, self.org, name, number)
        return self._turns[(name, number)]

    def opened_since(self, name: str, number: int, item: dict, at) -> bool:
        """Did somebody open this ticket again after `at`? Yes, when it was opened again and its history doesn't say when."""
        turn = self.last_turn(name, number, item)
        return turn["opened"] >= at if turn is not None else item.get("state_reason") == "reopened"

    def owner_opened(self, name: str, number: int, item: dict) -> str:
        """Why no machine closes this ticket, or '': its last close was undone
        by an owner. That is asking for it (the rule of 17 December, docs/lead.md
        "What the lead never cancels"), also once it started again and stopped,
        until it is closed again. What can't be read closes nothing this round."""
        try:
            turn = self.last_turn(name, number, item, ask=True)
        except GitHubError as error:
            self.warnings.append(f"{name}#{number}: who opened it again could not be read ({error.status}); nothing closes it this round")
            return BY_UNREAD
        return by_owner(turn, item, self.cfg.allowed_actors)

    def reopened_tickets(self) -> dict:
        """{(name, number): {"ready", "who"}} of the reopened tickets that
        nothing has, read once a tick."""
        if self._back is None:
            self._back = {}
            due = [(name, number) for name in sorted(self.open_issues) if name in self.included_names() and name not in self.unlisted and not self.cfg.is_trial(name)
                   for number, item in sorted(self.open_issues[name].items())
                   if (item.get("state_reason") == "reopened" or trackerclose.ALREADY_DONE in _names(item)) and not self._stops() & _names(item)
                   and (name, number) not in self.active_work]
            for name, number in self.in_turn(due)[:READS]:
                try:
                    found = self._went_back(name, number, self.open_issues[name][number])
                except GitHubError as error:
                    self.warnings.append(f"{name}#{number}: it was opened again, and its history could not be read ({error.status}); next tick")
                    continue
                if found is not None:
                    self._back[(name, number)] = found
        return self._back

    def _went_back(self, name: str, number: int, item: dict) -> dict | None:
        turn, start = self.last_turn(name, number, item), self.cfg.label("ready")
        # An owner who opens one again whose parts are done says that they were not all of it.
        if turn is None or self.moved(name, number) or self.something_has(name, number, item, parts=turn["who"] not in self.cfg.allowed_actors):
            return None
        starts = [(at, on, who) for at, label, on, who in turn["labels"] if label == start]
        if not starts and not self.items_of(name, number):
            return None                        # no ghost's ticket, and never was
        if any(at >= turn["opened"] for at, _on, _who in starts) or starts and not starts[-1][1] and starts[-1][2] != self.cfg.bot_login:
            return None                        # taken on or taken off since, or a person's hand took it off
        if any(pull["state"] == "open" for pull in self.gh.closing_pulls(self.org, name, number)):
            return None
        held = self.hold_lines().get((name, number)) if self.check_held(name, number) else None
        if held is not None and not (held["at"] <= turn["closed"] and all(not on and who == self.cfg.bot_login for at, on, who in starts if at >= held["at"])):
            held = None                        # a later word on it: that one counts
        owners, last_on = self.cfg.allowed_actors, max((at for at, on, _who in starts if on), default=None)
        orders = sorted((line for line in self.choice_lines if (line["repo"], line["issue"]) == (name, number) and line["kind"] in (*ORDERS, "resume")
                         and (last_on is None or line["at"] >= last_on) and self.lead_line_ok(line)), key=lambda line: line["at"])
        orders = [] if orders and orders[-1]["kind"] == "resume" else [line for line in orders if line["kind"] != "resume"]
        by_owner = [line["at"] for line in orders if not line["by"]]                  # `by`: who chose, when it was not an owner
        theirs = turn["by"] in owners or bool(by_owner)
        if theirs and turn["who"] not in owners or any(at > turn["opened"] for at in by_owner) or held is None and not theirs and not trackerclose.by_system(turn["by"], self.cfg.bot_login):
            return None
        counts = self.label_counts(name, number)
        public = policies.repo_public(next((repo for repo in self.included if repo["name"] == name), None))
        return {"who": turn["who"], "ready": bool(not theirs and not orders and self._was_ready(turn, starts, held) and counts(self.cfg.bot_login) and (not public or counts(turn["who"])))}

    def _was_ready(self, turn: dict, starts: list, held: dict | None) -> bool:
        """Did it stand ready when it was closed? With no stop on it, its
        start label on, or taken off by the check's word alone, or in the
        very step that closed it as done (scripts/work.py puts the label for
        that on first)."""
        stops = {self.cfg.label(key) for key in ("stuck", "blocked", "builder")} | {triage.LABELS[triage.OWNER]}
        on = {}
        for at, label, put, _who in turn["labels"]:
            if at <= turn["closed"]:
                on[label] = put
        if any(on.get(label) for label in stops):
            return False
        before = [entry for entry in starts if entry[0] <= turn["closed"]]
        if not before:
            return False
        done = max((at for at, label, put, who in turn["labels"] if label == trackerclose.ALREADY_DONE and put and who == self.cfg.bot_login and at <= turn["closed"]), default=None)
        return before[-1][1] or held is not None or done is not None and before[-1][0] >= done and before[-1][2] == self.cfg.bot_login

    def untried(self, repo: str, number: int, lines: list) -> list:
        """The lead's restarts among these that no run followed: the ticket
        was closed before one started, so they are no try it has had."""
        ran = max((line["at"] for line in self.run_lines or [] if line.get("repo") == repo and line.get("issue") == number and line.get("at")), default=None)
        return [line for line in lines if line["move"] in unstick.RESTARTS and line.get("at") and (ran is None or line["at"] > ran)]

    def start_reopened(self, free: int) -> None:
        """The ones that were ready, back in the queue, as many as there is room for."""
        back = self.reopened_tickets()
        ready = [key for key in sorted(back) if back[key]["ready"]]
        started = 0
        for name, number in self.in_turn(ready):
            if len(self.copies_back) >= free:
                break
            started += 1
            self.copies_back.add((name, number))
            self.act("size_again", "opened again after the system closed it", repo=name, number=number, of=0, says="it was opened again",
                     said=STARTED.format(who=prompts.one_line(back[(name, number)]["who"], 60) or "someone"), lanes=sorted(_names(self.open_issues[name][number]) & {*triage.LANE_OF_LABEL, trackerclose.ALREADY_DONE}))
        if back:
            self.groom_report.append(f"Tickets opened again after the system closed them: {len(back)}; {started} started again, {len(ready) - started} wait for the next round's places, "
                                     f"{len(back) - len(ready)} on VECTOR's list.")
