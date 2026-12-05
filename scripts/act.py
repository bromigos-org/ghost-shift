#!/usr/bin/env python3
"""Carry out a plan written by plan.py. Used by tick.yml only.

    WRITE_TOKEN=<App token for the repositories in the plan> \
    CONTROL_TOKEN=<this workflow's GITHUB_TOKEN, actions: write> \
    python3 scripts/act.py plan.json

Order: clear stale labels, mark stuck, merge, start fix runs, start new work,
start reviews, start schedules, file the tickets the lead asked for, file
the issues for the trackers' ready items (Plane's, then Linear's;
docs/tickets.md), write down the items for the tracker (the step after
this one sends them; agentlib/trackeritems.py). Each
step is re-checked just before it happens, and one failure never stops the
rest. Every outcome goes to the job summary.

Every run it starts (work.yml, review.yml, schedule.yml) is written into the
`Runs` ledger first, bound to that one dispatch: a nonce the run is also
given, and a digest of all the inputs it is given (agentlib/starts.py). The
started run refuses, in its first step, unless it finds that line. If the
dispatch fails, a cancel line takes the start back.
"""

from __future__ import annotations

import json
from datetime import timedelta
import os
import re
import sys
import secrets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import actrequests, adminrequests, choices, config, keeper, ghostmessages, ghosts as ghosts_mod, ghosttickets, githubcatalog, groom, leadtickets, markers, planner, prompts, publicguard, runtime, goalsdraft, scheduledraft, sizecheck, starts, thread, trackeritems, trackers, triage  # noqa: E402
from agentlib import controlpaths, grants as grants_mod, keptverdict, ledgerwrite, mergequeue, schedevents, schedules, unstick as unstick_mod, whenwords  # noqa: E402
from agentlib import stall as stall_mod  # noqa: E402
from agentlib import dispatchstatus
from agentlib import effectivescope, reviewguard, task as tasks
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, RateLimited  # noqa: E402

# What GitHub answers when a ticket can never be filed in that repository:
# not found (or not for this token), issues switched off, a request it will
# not take. Recorded as `never` (rule `cannot-file`) instead of failing every tick.
CANNOT_FILE = (404, 410, 422)
# How long an owner's change from the Schedules screen waits when GitHub
# refuses a step (opening its pull request, merging it) before it is refused
# with GitHub's reason: each tick tries again until then.
EDIT_GIVE_UP = timedelta(hours=6)
EDIT_GIVE_UP_WORDS = "six hours"
NO_APP_WORDS = "this company's GitHub App is not set up for its tick, and only the App may open the change's pull request"


class NoAppToken(Exception):
    """A schedule change needs the business's App token (WRITE_TOKEN), and
    this tick has none."""
# The size check's decision (`size`) comes first: its Split line is what
# every later step, here or in a later tick, follows from; a start or a
# stuck mark the planner decided with it comes after it.
ORDER = {"kept_verdict": 1.5, "merged_line": 2.5, "schedule_event_line": 4, "size": -1, "split_close": 6, "clear_working": 0, "stuck": 1, "merge": 2, "work": 3, "review": 4, "schedule": 5, "note": 6, "file_lead_ticket": 7, "draft_schedule": 7,
         "merge_schedule": 7, "edit_schedule": 7, **{source.action: 8 + n for n, source in enumerate(trackers.SOURCES)},
         "file_tracker_item": 8 + len(trackers.SOURCES), "file_ghost_ticket": 9 + len(trackers.SOURCES), "propose_admin": 10 + len(trackers.SOURCES), "make_act": 10 + len(trackers.SOURCES),
         "send_ghost_message": 11 + len(trackers.SOURCES), "choice": 4.5, "triage": 13 + len(trackers.SOURCES), "relane": 14 + len(trackers.SOURCES), "lane_moved": 14 + len(trackers.SOURCES),
         "groom_public": 8 + len(trackers.SOURCES), "desk_tickets_line": 9 + len(trackers.SOURCES), "event_tickets_line": 9 + len(trackers.SOURCES),
         "event_ticket_close": 9 + len(trackers.SOURCES), "keep": 15 + len(trackers.SOURCES), "grant": 2.5,
         "unpark": 0.5, "parked_ended": 0.5, "unstick": 4.6, "for_builder": 4.7,
         # A stalled pull request's or ticket's try is written down before its step (agentlib/stall.py).
         "stall": 0.7}


def label_time(value):
    """The start label's time from a plan (an ISO time), or None."""
    try:
        return markers.parse_time(value) if isinstance(value, str) and value else None
    except (TypeError, ValueError):
        return None


class Actor:
    def __init__(self, cfg, write: GitHub | None, control: GitHub, ref: str, ghosts: "ghosts_mod.Registry | None" = None):
        self.cfg, self.write, self.control, self.ref = cfg, write, control, ref
        # The identity index (agentlib/ghosts.py): a ghost the plan names is
        # written into a start line only if it is in it.
        self.ghosts = ghosts
        self.results: list[tuple[str, str, str]] = []
        self.failed = 0
        self._lead_issue = None
        # What became of the lead's requests this tick, for the broker.
        self.lead_results: list[dict] = []
        # Each ticket source's ledger issue this month, once found, and what
        # the tick tells each tracker about the items Act filed
        # (docs/tickets.md), by kind.
        self._ledger_issues: dict[str, dict] = {}
        self.ticket_updates: dict[str, list[dict]] = {source.kind: [] for source in trackers.SOURCES}
        # The items for the company's tracker whose Tracker ledger line this
        # tick wrote, for the step that sends them (scripts/tickets_tick.py
        # `create`; agentlib/trackeritems.py).
        self._tracker_issue = None
        self._choice_issue = None
        self._triage_issue = None
        self._lanes_issue = None
        self._split_issue = None
        # What the tick tells the session store of the choices it carried out
        # (scripts/tickets_tick.py `report`), beside the plan's refusals.
        self.choice_outcomes: list[dict] = []
        self.tracker_creates: list[dict] = []
        self._ghost_issue = None
        self._message_issue = None

    @property
    def plane_updates(self) -> list[dict]:
        return self.ticket_updates["plane"]


    def record(self, what: str, where: str, outcome: str, ok: bool = True):
        self.results.append((what, where, outcome))
        if not ok:
            self.failed += 1

    def need_write(self) -> GitHub:
        if self.write is None:
            raise GitHubError(0, "-", "-", "no write token was minted for this tick")
        return self.write

    # ------------------------------------------------------------- actions

    def ledger(self, marker: str, note: str):
        ledgerwrite.append(self.control, self.cfg, planner.RUNS_TITLE, f"{marker}\n{note}")

    def ledger_start(self, marker: str, workflow: str, nonce: str, inputs: dict | None, note: str, cancel: bool = False):
        """A start line (or the cancel line that takes it back), bound to the
        one dispatch it is for."""
        ledgerwrite.append(self.control, self.cfg, planner.RUNS_TITLE, starts.stamped(marker, workflow, nonce, inputs, note, cancel))

    def checked_ghost(self, ghost) -> dict | None:
        """A ghost from the plan, if it is one of the index's (display data:
        anything else is left out, never a reason not to start)."""
        if (self.ghosts is None or not isinstance(ghost, dict) or not self.ghosts.known(ghost.get("id")) or ghost.get("id") == self.ghosts.lead
                or ghost.get("assigned_by") not in ghosts_mod.ASSIGNED_BY):
            return None
        return ghost

    @staticmethod
    def writer_words(a: dict) -> str:
        """Who writes the run, in plain words: "account 2" for Claude; for
        GPT "written by GPT", since its account only proves the ticket job's
        identity to the broker and takes no Claude room."""
        return {"gpt": "written by GPT", "lab": "written by the lab's model"}.get(a.get("family") or "", "") or f"account {a['account']}"

    def on_shift(self, ghost: dict | None) -> str:
        """`; DEEPWIRE on the shift` for a ledger note, from the identity
        index (agentlib/ghosts.py); '' when the ghost is not known."""
        if not ghost or self.ghosts is None or not self.ghosts.known(ghost.get("id")):
            return ""
        return f"; {self.ghosts.callsign(ghost['id'])} on the shift"

    def clear_working(self, a: dict):
        gh = self.need_write()
        # Written down first: the second time this happens to the same work,
        # the planner stops instead of clearing again.
        self.ledger(markers.run_marker("stale", a["repo"], a["issue"], a["epoch"], run=runtime.run_id()), f"{a['repo']}#{a['number']}: stale working label cleared")
        gh.remove_label(self.cfg.org, a["repo"], a["number"], self.cfg.label("working"))
        gh.comment(self.cfg.org, a["repo"], a["number"], a["comment"])
        self.record("cleared stale label", f"{a['repo']}#{a['number']}", a["why"])

    def unpark(self, a: dict):
        """A parked run's question answered by a person (planner
        `parked_turn`; docs/how-it-works.md, "A parked run"): the parked
        attempt's start taken back first (its refund line, which says why),
        then `agent-blocked` off, and one comment. The next tick starts the
        attempt that carries on from the parked work."""
        gh = self.need_write()
        q, where = f"Q-{int(a['question'])}", f"{a['repo']}#{a['number']}"
        if a.get("refund"):
            self.ledger(markers.run_marker("refund", a["repo"], a["issue"], a["epoch"], run=runtime.run_id(), parked=int(a["run"])),
                        f"{where}: the parked attempt {int(a['attempt'])} is refunded: {q}, which it was parked on, was answered by {a.get('by') or 'a person'}")
        gh.remove_label(self.cfg.org, a["repo"], a["number"], self.cfg.label("blocked"))
        gh.comment(self.cfg.org, a["repo"], a["number"], f"{q} was answered" + (" by VECTOR" if a.get("by") == "VECTOR" else "")
                   + ", so this ticket is no longer blocked: the next attempt carries on from "
                   "where the parked run stopped, with the answer. The parked attempt does not count as one of this ticket's starts.")
        self.record("un-parked", where, a["why"])

    def parked_ended(self, a: dict):
        """A parked run's question expired or was withdrawn unanswered: the
        parked attempt's start taken back (its refund line says why), and the
        ticket to the coordinator's lane, still blocked."""
        gh = self.need_write()
        q, where = f"Q-{int(a['question'])}", f"{a['repo']}#{a['number']}"
        state = "expired" if a.get("state") == "expired" else "was withdrawn"
        self.ledger(markers.run_marker("refund", a["repo"], a["issue"], a["epoch"], run=runtime.run_id(), parked=int(a["run"])),
                    f"{where}: the parked attempt {int(a['attempt'])} is refunded: {q}, which it was parked on, {state} unanswered")
        if a.get("to_lead"):
            # The lead moves stopped work (agentlib/unstick.py): no one's lane label.
            gh.comment(self.cfg.org, a["repo"], a["number"], f"{q}, the question this run was parked on, {state} without an answer, so VECTOR decides "
                       "what it asked and moves the ticket on. Its work stays kept until the archive's retention ends.")
        else:
            gh.add_labels(self.cfg.org, a["repo"], a["number"], [triage.label(triage.COORDINATOR)])
            gh.comment(self.cfg.org, a["repo"], a["number"], f"{q}, the question this run was parked on, {state} without an answer, so the ticket goes "
                       f"to the coordinator. Its work stays kept until the archive's retention ends; removing `{self.cfg.label('blocked')}` carries "
                       "it on from there.")
        self.record("parked question ended", where, a["why"])

    def triage(self, a: dict):
        """The lead's decision on a routine proposal (docs/lead.md,
        "Triage"), as the planner checked it: its line in the `Triage
        <yyyy-mm>` ledger, and nothing else. The tracker is told from that
        line by the next plan (`announce_triage`), so a tick that dies here
        leaves the decision whole or not at all."""
        if self._triage_issue is None:
            self._triage_issue = runtime.state_issue(self.control, self.cfg, triage.TITLE, triage.BODY)
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._triage_issue["number"],
                             triage.comment(a["key"], a["decision"], a["request_id"], runtime.run_id(), a["reason"]))
        self.record("the lead's decision written down", a["key"], f"{a['decision']}: {a['reason']}")

    def relane(self, a: dict):
        """A proposal's lane decided again (docs/lead.md, "A lane checked
        again"): its line in the `Lanes <yyyy-mm>` ledger, and nothing else.
        The tracker is told from that line by the next plan
        (`announce_lanes`)."""
        if self._lanes_issue is None:
            self._lanes_issue = runtime.state_issue(self.control, self.cfg, triage.LANES_TITLE, triage.LANES_BODY)
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._lanes_issue["number"],
                             triage.lane_comment(a["key"], a["lane"], a.get("was") or "", runtime.run_id(), a["reason"], a.get("number") or ""))
        self.record("a proposal's lane decided again", a["key"], f"{a.get('was') or 'before triage'} -> {a['lane']}: {a['reason']}")

    def groom_public(self, a: dict):
        """A public issue the lead drafted for the coordinator, or is about
        to file (docs/lead.md, "Grooming the backlog"): its line in the
        Plane ledger, which `groom.public_per_day` counts. The draft's text
        and its lane go to the item as the plan's update."""
        source = trackers.by_kind("plane")
        if source.kind not in self._ledger_issues:
            self._ledger_issues[source.kind] = runtime.state_issue(self.control, self.cfg, source.title, source.body)
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._ledger_issues[source.kind]["number"],
                             groom.draft_comment(a["item"], a["ref"], a["repo"], a["mode"], runtime.run_id()))
        self.record("a public issue drafted" if a["mode"] == "propose" else "a public issue filed", a["ref"], f"for {a['repo']}")

    def grant(self, a: dict):
        """A path the tick opens for one ticket's next attempt (agentlib/grants.py,
        docs/security.md "Grants the tick makes"): its line in the `Grants
        <yyyy-mm>` ledger first, which is all the work run trusts, then a note
        on the issue saying why and how a person takes it back."""
        if getattr(self, "_grant_issue", None) is None:
            self._grant_issue = runtime.state_issue(self.control, self.cfg, grants_mod.TITLE, grants_mod.BODY)
        repo, number, path = a["repo"], int(a["issue"]), a["path"]
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._grant_issue["number"],
                             grants_mod.line(repo, number, a["epoch"], path, runtime.run_id(), a.get("reason") or "", a.get("by") or "tick"))
        self.need_write().comment(self.cfg.org, repo, number, grants_mod.note(path, a.get("by") or "tick", a.get("reason") or ""))
        self.record("a read-only path opened for the next attempt", f"{repo}#{number}", path)

    def keep(self, a: dict):
        """The card keeper's verdict on one of the owner's cards (docs/lead.md,
        "Keeping the cards true"), as the planner checked it: its line in
        the `Keeper <yyyy-mm>` ledger first, then the change, saying why.

          done     the issue closed as completed, with "Settled by ..."; a
                   tracker item finished the same way (accepted first if it
                   waited in the intake)
          agent    the issue labelled with the lane it went to (none for a
                   person who took it), with why; a tracker item relabelled
                   (accepted out of the intake first)
          owner,   nothing on the issue: the card's words change from the
          not_yet  line (the status feed); a tracker item gets the line as
                   one comment"""
        card, verdict, by = a["card"], a["verdict"], a["by"]
        if getattr(self, "_keep_issue", None) is None:
            self._keep_issue = runtime.state_issue(self.control, self.cfg, keeper.TITLE, keeper.BODY)
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._keep_issue["number"],
                             keeper.comment(card["card"], verdict, by, a.get("evidence") or "", a.get("lane") or "", a.get("request_id") or "",
                                            runtime.run_id(), a["line"]))
        where = card["card"]
        if card.get("source") == "github" and verdict in ("done", "agent"):
            gh = self.need_write()
            org, repo, number = self.cfg.org, card["repo"], int(card["issue"])
            if verdict == "done":
                gh.comment(org, repo, number, keeper.settled_words(a["evidence"], a["line"], by))
                gh.close_issue(org, repo, number, reason="completed")
            else:
                gh.comment(org, repo, number, keeper.agent_words(a["lane"], a["line"]))
                if a["lane"] in ("coordinator", "lead"):
                    gh.add_labels(org, repo, number, [triage.label(a["lane"])])
        elif card.get("source") == "plane":
            lead = a.get("lead") or ""
            text = (keeper.settled_words(a["evidence"], a["line"], by) if verdict == "done" else keeper.agent_words(a["lane"], a["line"]) if verdict == "agent"
                    else ("What it takes from you: " if verdict == "owner" else "") + keeper.card_line(verdict, a["line"]))
            intake = "accept" if card.get("intake") and verdict in ("done", "agent") else ""
            # `queue`: no one's lane; grooming reads it next as any item (docs/lead.md, "The owner's lane").
            lane = (triage.label(a["lane"]) if verdict == "agent" and a["lane"] in ("coordinator", "lead")
                    else "none" if (verdict == "agent" and a["lane"] == "queue") or (verdict == "done" and card.get("intake")) else "")
            self.ticket_updates["plane"].append(trackers.update(
                card["item"], card["project"], f"keep/{verdict}/{keeper.window(runtime.now(), 1)}",
                text, (), "group:completed" if verdict == "done" else "", ghost=lead, lane=lane, intake=intake))
        self.record(f"the keeper: {verdict}", where, a["line"])

    def unstick(self, a: dict):
        """The lead's move on a stopped ticket (agentlib/unstick.py; docs/lead.md,
        "Moving stopped work on"), as the planner checked it: its line in the
        `Unstick <yyyy-mm>` ledger first (what makes the bot's start label
        count, and the lead's one reset), then the change, with the same words.

          rule, narrow, writer  the words on the ticket, then started again:
                                on a stopped pull request its stuck label
                                comes off (its fix rounds go on); on an issue
                                the start label off and on as the bot, as an
                                owner's "try again" does; `writer` labels the
                                other writer's model first
          drop                  the words, the bot's open pull request and the
                                issue closed as not planned (its narrower
                                item goes to the tracker by its own action)"""
        if "reconcile" in a["fields"]:
            try:
                self.reconcile_unstick(a)
            except (effectivescope.ScopeError, ValueError) as error:
                self.record("review scope held", f"{a['repo']}#{a['issue']}", str(error), ok=False)
            return
        gh = self.need_write()
        org, repo, issue = self.cfg.org, a["repo"], int(a["issue"])
        pr = int(a.get("pr") or 0)
        if a["move"] == "narrow":
            from agentlib import task
            cutoff = unstick_mod.task_cutoff(a["fields"], f"{repo}#{issue}", runtime.now())
            if cutoff is None:
                raise ValueError("the narrowing's task snapshot is missing, stale or for another ticket")
            current = gh.issue(org, repo, issue)
            vouched = trackers.trusted_vouch(self.control, self.cfg, repo, issue, runtime.now()) if (current.get("user") or {}).get("login") == self.cfg.bot_login else ""
            if task.read(gh, self.cfg, repo, current, runtime.now(), vouched).fingerprint != a["fields"]["task_hash"]:
                raise ValueError("the task changed after the lead read it")
        if getattr(self, "_unstick_issue", None) is None:
            self._unstick_issue = runtime.state_issue(self.control, self.cfg, unstick_mod.TITLE, unstick_mod.BODY)
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._unstick_issue["number"],
                             unstick_mod.comment((repo, issue), a["klass"], a["move"], bool(a.get("reset")), a["where"], pr, a.get("request_id") or "",
                                                 runtime.run_id(), a["fields"], a.get("refile")))
        labels = set(a.get("labels") or [])
        stuck, ready, blocked = self.cfg.label("stuck"), self.cfg.label("ready"), self.cfg.label("blocked")
        words = a["line"] + ("" if not a.get("reset") else " The reviews count from here again (VECTOR's one reset for this ticket).")
        if a["move"] == "builder":
            # The ladder's last rung (agentlib/ladder.py): the line alone; the builder's hand-off goes by its own action.
            pass
        elif a["move"] == "open":
            # VECTOR opened one file for a held ticket (its grant line came first, by its own action): the
            # words on the ticket; the next tick starts it with that file open. A ticket a run stopped
            # for that file loses its stop label; its start label stays, so its labelling, and the
            # grant made for it, hold.
            gh.comment(org, repo, issue, words)
            for label in (stuck, blocked):
                if label in labels:
                    gh.remove_label(org, repo, issue, label)
        elif a["move"] == "drop":
            gh.comment(org, repo, issue, words)
            branch = markers.branch_for(issue)
            for pull in gh.pulls_for_branch(org, repo, branch, state="open"):
                if (pull.get("user") or {}).get("login") == self.cfg.bot_login:
                    gh.close_pull(org, repo, int(pull["number"]))
            gh.close_issue(org, repo, issue, reason="not_planned")
        else:
            if a["move"] == "writer" and a.get("writer") in ("gpt", "claude", "lab"):
                for other in ("model:claude", "model:gpt", "model:lab"):
                    if other in labels and other != f"model:{a['writer']}":
                        gh.remove_label(org, repo, issue, other)
                gh.add_labels(org, repo, issue, [f"model:{a['writer']}"])
            if a["where"] == "pr" and pr:
                gh.comment(org, repo, pr, words)
                gh.remove_label(org, repo, pr, stuck)
            else:
                gh.comment(org, repo, issue, words)
                for label in (ready, stuck, blocked):
                    if label in labels:
                        gh.remove_label(org, repo, issue, label)
                gh.add_labels(org, repo, issue, [ready])
        self.record(f"VECTOR: {a['move']}", f"{repo}#{issue}", a["line"])

    def reconcile_unstick(self, a: dict):
        """Commit one linked review authority; failed display cannot restart a writer."""
        from agentlib import scopereconcile
        gh = self.need_write()
        org, repo, issue, pr = self.cfg.org, a["repo"], int(a["issue"]), int(a.get("pr") or 0)
        receipt = scopereconcile.Receipt.parse(a["fields"]["reconcile"])
        if (a["move"] != "narrow" or a["where"] != "issue" or a.get("reset")
                or (repo, issue, pr, a.get("request_id")) != (receipt.target.repo, receipt.target.issue, receipt.target.pr, receipt.request)):
            raise effectivescope.ScopeError("the reconciliation action changed")
        scopereconcile.validate(gh, self.control, self.cfg, receipt, a["fields"])
        recorded = scopereconcile.matching(effectivescope._decisions(self.control, self.cfg, repo, issue), receipt)
        if not recorded:
            if unstick_mod.task_cutoff(a["fields"], f"{repo}#{issue}", runtime.now()) is None:
                raise effectivescope.ScopeError("the narrowing's task snapshot is missing, stale or for another ticket")
            if getattr(self, "_unstick_issue", None) is None:
                self._unstick_issue = runtime.state_issue(self.control, self.cfg, unstick_mod.TITLE, unstick_mod.BODY)
            text = unstick_mod.comment((repo, issue), a["klass"], "narrow", False, "issue", pr,
                                      receipt.request, runtime.run_id(), a["fields"], a.get("refile"))
            try:
                self.control.comment(org, self.cfg.control_repo, self._unstick_issue["number"], text)
            except GitHubError:
                if not scopereconcile.matching(effectivescope._decisions(self.control, self.cfg, repo, issue), receipt):
                    raise
            try:
                gh.comment(org, repo, pr, a["line"])
            except GitHubError as error:
                self.record("review scope recorded", f"{repo}#{issue}", f"display update unavailable ({error.status})")
        self.record("review scope recorded", f"{repo}#{issue}", receipt.id)

    def for_builder(self, a: dict):
        """A ticket that needs a file no line opens (decided 2026-12-02): the
        words on it, its start label off and `agent-builder` on, so it leaves
        the ghosts' queue; its tracker ticket for a builder goes by its own
        action."""
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], int(a["number"])
        gh.comment(org, repo, number, a["comment"])
        labels = set(a.get("labels") or [])
        for label in (self.cfg.label("ready"), self.cfg.label("stuck"), self.cfg.label("blocked")):
            if label in labels:
                gh.remove_label(org, repo, number, label)
        gh.add_labels(org, repo, number, [self.cfg.label("builder")])
        self.record("for a builder", f"{repo}#{number}", a["path"])

    def stall(self, a: dict):
        """A step the tick queued by itself for work with no progress for two
        hours (agentlib/stall.py; docs/how-it-works.md, "Work that stalls"):
        its line in the `Stalls <yyyy-mm>` ledger first (what counts its
        tries on this head), then, for `rerun`, its checks started again as
        the doctor's `no_checks` does (closed and reopened at once: GitHub's
        `reopened` event starts its workflows), with one note on it. Every
        other step goes by its own action (a fix run, a review, the tracker
        item and `for_builder` of the coordinator's lane) or is the planner's
        own read (`reread`)."""
        org, repo, issue, pr = self.cfg.org, a["repo"], int(a["issue"]), int(a.get("pr") or 0)
        if getattr(self, "_stall_issue", None) is None:
            self._stall_issue = runtime.state_issue(self.control, self.cfg, stall_mod.TITLE, stall_mod.BODY)
        self.control.comment(org, self.cfg.control_repo, self._stall_issue["number"],
                             stall_mod.comment((repo, issue), pr, a.get("sha") or "-", a["shape"], a["step"], int(a.get("try_") or 0), runtime.run_id(), a["why"]))
        if a["step"] == "rerun" and pr and a.get("sha"):
            from schedule import retrigger
            gh = self.need_write()
            done = retrigger(gh, org, {"repo": repo, "pull": pr, "sha": a["sha"]}).replace(" (once for this commit)", "")
            gh.comment(org, repo, pr, f"No checks ran on `{a['sha'][:12]}` for two hours, so they were started again: {done} "
                                      f"(try {int(a.get('try_') or 0)} of {int(a.get('tries') or 3)}; after that, the coordinator's lane.)")
        self.record(f"stalled: {a['step']}", f"{repo}#{pr or issue}", a["why"])

    def lane_moved(self, a: dict):
        """A proposal moved out of the intake, done: the Lanes ledger's line
        with the number it had and the one it has (the broker said so)."""
        if self._lanes_issue is None:
            self._lanes_issue = runtime.state_issue(self.control, self.cfg, triage.LANES_TITLE, triage.LANES_BODY)
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._lanes_issue["number"],
                             triage.moved_comment(a["key"], a["number"], a["new_number"], runtime.run_id()))
        self.record("a moved proposal's numbers written down", a["key"], f"{a['number']} is now {a['new_number']}")

    def size(self, a: dict):
        """The size check's decision (agentlib/sizecheck.py; docs/how-it-works.md,
        "The size check"), as the planner checked it, in this order, so that a
        tick that dies at any step is finished by the next one from the line
        (planner `split_follow`):

          1. its line in the `Split <yyyy-mm>` ledger (`recorded`: written by
             an earlier tick; not again);
          2. split or narrowed: the parts, as one request line of the ghost
             tickets (`source=split`) in the Reviews ledger, where the tick
             files each in its lane like any ghost's ticket;
          3. the comment on the ticket, once (its marker);
          4. split, or the same as another: the start label off; narrowed:
             the ticket closed as not planned.

        A whole outcome is the line alone: the start the planner decided
        with it follows."""
        org, repo, number = self.cfg.org, a["repo"], int(a["issue"])
        if not a.get("recorded"):
            if self._split_issue is None:
                self._split_issue = runtime.state_issue(self.control, self.cfg, sizecheck.TITLE, sizecheck.BODY)
            self.control.comment(org, self.cfg.control_repo, self._split_issue["number"],
                                 sizecheck.comment(a["key"], a["outcome"], a["rule"], a["depth"], a["request_id"], runtime.run_id(), a["block"],
                                                   a.get("note") or a["outcome"]))
        if a.get("request_line"):
            parts = [{k: v for k, v in part.items() if k != "after"} for part in a["block"]["children"]]
            self.control.comment(org, self.cfg.control_repo, self.reviews_issue()["number"],
                                 ghosttickets.request_comment(repo, number, 0, runtime.run_id(), sizecheck.SOURCE, parts))
        if a.get("comment") or a.get("unready") or a.get("close"):
            gh = self.need_write()
            if a.get("comment"):
                marker = f"<!-- agent-split-note key={a['key']} -->"
                said = any(marker in str(c.get("body") or "") and (c.get("user") or {}).get("login") == self.cfg.bot_login
                           for c in gh.comments(org, repo, number))
                if not said:
                    gh.comment(org, repo, number, f"{a['comment']}\n\n{marker}")
            if a.get("unready"):
                gh.remove_label(org, repo, number, self.cfg.label("ready"))
            if a.get("unstuck"):
                # A ticket too large for one change, split: it waits on its parts, no longer stopped.
                gh.remove_label(org, repo, number, self.cfg.label("stuck"))
            if a.get("close"):
                gh.remove_label(org, repo, number, self.cfg.label("ready"))
                gh.close_issue(org, repo, number, reason="not_planned")
        self.record(f"size check: {a['outcome']}", f"{repo}#{number}", a["why"])

    def reviews_issue(self) -> dict:
        if getattr(self, "_reviews_issue", None) is None:
            import review as reviewing  # scripts/review.py: the Reviews ledger's own words
            self._reviews_issue = runtime.state_issue(self.control, self.cfg, planner.REVIEWS_TITLE, reviewing.REVIEWS_BODY)
        return self._reviews_issue

    def split_close(self, a: dict):
        """A ticket the size check split, closed once every part is done."""
        gh = self.need_write()
        gh.comment(self.cfg.org, a["repo"], a["number"], a["comment"])
        gh.close_issue(self.cfg.org, a["repo"], a["number"], reason="completed")
        self.record("closed a split ticket", f"{a['repo']}#{a['number']}", a["why"])

    def choice(self, a: dict):
        """An owner's choice on a card (docs/sessions.md, "Choices"), carried
        out: its Choices ledger line first (what makes the bot's start label
        count, and the outcome the card shows), then the change. `drop`
        closes the issue and the bot's open pull request, and deletes the
        branch only when it has nothing the closed pull request did not;
        the line keeps the branch's last commit so it can be restored."""
        if a["kind"] not in choices.ISSUE_KINDS:
            return self.choice_elsewhere(a)
        gh = self.need_write()
        org, repo, number, kind = self.cfg.org, a["repo"], int(a["issue"]), a["kind"]
        branch = markers.branch_for(number)
        sha, line, delete = None, choices.LINES[kind], False
        pulls = []
        if kind == "drop":
            sha = gh.branch_sha(org, repo, branch)
            pulls = [p for p in gh.pulls_for_branch(org, repo, branch, state="open") if (p.get("user") or {}).get("login") == self.cfg.bot_login]
            delete = bool(sha) and all((p.get("head") or {}).get("sha") == sha for p in pulls) and bool(pulls)
            if sha and not delete:
                line = choices.LINES["drop_kept"]
        if self._choice_issue is None:
            self._choice_issue = runtime.state_issue(self.control, self.cfg, choices.TITLE, choices.BODY)
        self.control.comment(org, self.cfg.control_repo, self._choice_issue["number"],
                             choices.comment(a["choice_id"], kind, repo, number, runtime.run_id(), sha, a.get("brief"), line))
        if kind in choices.RETRIES:
            # The start label off and on again as the bot: a fresh count of
            # starts from a labelling that counts (the line above).
            for label in (self.cfg.label("ready"), self.cfg.label("stuck"), self.cfg.label("blocked")):
                if label in (a.get("labels") or []):
                    gh.remove_label(org, repo, number, label)
            if kind == "retry_narrow" and a.get("brief"):
                gh.comment(org, repo, number, "Started again by the owner, narrower. The next attempt is told: " + prompts.one_line(a["brief"], 300))
            else:
                gh.comment(org, repo, number, "Started again by the owner, with a fresh set of attempts.")
            gh.add_labels(org, repo, number, [self.cfg.label("ready")])
        elif kind == "handoff":
            gh.assign(org, repo, number, [a["coordinator"]])
            gh.comment(org, repo, number, f"Handed to the coordinator (@{a['coordinator']}) by the owner. Nothing restarts by itself.")
        elif kind == "stop":
            # The start label off: nothing starts it again. A run that is
            # working stops itself (its run carries out the order).
            if self.cfg.label("ready") in (a.get("labels") or []):
                gh.remove_label(org, repo, number, self.cfg.label("ready"))
            gh.comment(org, repo, number, f"Stopped by an owner. It will not start again until someone puts `{self.cfg.label('ready')}` back on.")
        elif kind in ("pause", "resume"):
            gh.comment(org, repo, number, "Paused by an owner: no ghost starts on it until they resume it." if kind == "pause"
                       else "Resumed by an owner: a ghost can pick it up again.")
        elif kind == "drop":
            for pull in pulls:
                gh.close_pull(org, repo, int(pull["number"]))
            gh.comment(org, repo, number, "Dropped by the owner: closed, and nothing more is tried."
                       + (f" Its branch `{branch}` was at {sha[:12]} and can be restored from there." if sha and delete
                          else f" Its branch `{branch}` is kept: it has commits the pull request did not." if sha else ""))
            gh.close_issue(org, repo, number, reason="not_planned")
            if delete:
                gh.delete_branch(org, repo, branch)
        self.choice_outcomes.append({"choice_id": a["choice_id"], "state": "done", "line": line})
        self.record(f"choice: {kind}", f"{repo}#{number}", line)

    def choice_elsewhere(self, a: dict):
        """A choice on a proposal's card or a job's (docs/sessions.md,
        "Choices"): its Choices ledger line first (for a job's pause or
        resume, the line is the pause itself: the planner reads it every
        tick), then, for an accept or a decline, the intake's decision, sent
        to the tracker with the tick's updates as the lead's account. A run
        now is dispatched by the schedule action that follows this one."""
        kind, target = a["kind"], a["target"]
        if self._choice_issue is None:
            self._choice_issue = runtime.state_issue(self.control, self.cfg, choices.TITLE, choices.BODY)
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._choice_issue["number"],
                             choices.comment(a["choice_id"], kind, target, 0, runtime.run_id(), None, a.get("brief"), a["line"]))
        if kind in choices.ITEM_KINDS:
            words = choices.tracker_words(kind, prompts.one_line(a["brief"], 300) if a.get("brief") else None)
            # Decided by the tracker, read back there: the outcome is said
            # only from the broker's answer (scripts/tickets_tick.py report).
            self.ticket_updates["plane"].append(trackers.update(f"ref:{target}", a["project"], f"choice/{a['choice_id']}", words, (),
                                                                "group:cancelled" if kind == "decline" else "", ghost=a.get("lead") or "",
                                                                lane="none", intake=kind))
            self.choice_outcomes.append({"choice_id": a["choice_id"], "state": "tracker", "line": a["line"]})
            self.record(f"choice: {kind}", target, "sent to the tracker; its outcome is said once the tracker took it")
            return
        self.choice_outcomes.append({"choice_id": a["choice_id"], "state": "done", "line": a["line"]})
        self.record(f"choice: {kind}", target, a["line"])

    def stuck(self, a: dict):
        gh = self.need_write()
        # The planner may name the blocked label instead (work it refused to
        # start); any other label is not its to choose.
        label = self.cfg.label("blocked") if a.get("label") == self.cfg.label("blocked") else self.cfg.label("stuck")
        gh.add_labels(self.cfg.org, a["repo"], a["number"], [label])
        if a.get("clear_working"):
            gh.remove_label(self.cfg.org, a["repo"], a["number"], self.cfg.label("working"))
        gh.comment(self.cfg.org, a["repo"], a["number"], a["comment"])
        self.record("marked blocked" if label == self.cfg.label("blocked") else "marked stuck", f"{a['repo']}#{a['number']}", a["why"])

    def merge(self, a: dict):
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], a["pr"]
        where = f"{repo}#{number}"
        pull = gh.pull(org, repo, number)
        if pull.get("state") != "open" or pull.get("draft") or (pull.get("head") or {}).get("sha") != a["sha"]:
            self.record("merge skipped", where, "the pull request changed since it was planned; the next tick looks again")
            return
        if (pull.get("user") or {}).get("login") != self.cfg.bot_login:
            # Only a pull request the bot opened is ever merged by the system.
            self.record("merge skipped", where, "the pull request was not opened by the bot", ok=False)
            return
        labels = {label.get("name") for label in pull.get("labels") or []}
        # A change labelled as touching a gated engine path, anywhere, never
        # merges on a model's approval; in the control repository, neither
        # does one whose files, read afresh here, touch a closed or gated
        # path, nor one whose files cannot be read: a person merges it
        # (docs/security.md; agentlib/controlpaths.py `merge_refused`). The
        # last line of defence: the plan's reading is not trusted for this.
        files, unread = None, ""
        if str(repo).lower() == str(self.cfg.control_repo).lower():
            files, unread = self.merge_files(gh, repo, number, a["sha"])
        refused = controlpaths.merge_refused(repo, self.cfg.control_repo, labels, files=files, unread=unread)
        if not refused and str(repo).lower() == str(self.cfg.control_repo).lower() and not a.get("queue"):
            # Since the related change every merge in the control repository goes through the
            # coordinator's merge queue: the engine only ever queues there (below).
            refused = "in the control repository the engine only queues (projects.yml `merge_queue`): a person merges"
        if refused:
            self.record("merge skipped", where, refused, ok=False)
            return
        if self.cfg.label("stuck") in labels or self.cfg.label("working") in labels:
            self.record("merge skipped", where, "it was labelled stuck or working since it was planned")
            return
        try:
            approval = reviewguard.Approval(repo, int(a["issue"]), int(number), a["sha"], a.get("approved_run") or 0,
                                           a.get("task_hash") or "", a.get("epoch") or "0", a.get("scope_digest") or "")
            reviewguard.check(gh, self.control, self.cfg, approval)
        except (effectivescope.ScopeError, GitHubError) as error:
            self.record("merge skipped", where, f"acceptance scope held: {error}", ok=False)
            return
        # The commit that lands on the default branch gets its title and
        # message from here, not from the agent's commits: a squash would
        # otherwise carry their text (and a "[skip ci]" in it) along.
        title = f"{prompts.commit_title(a.get('title') or '') or 'Agent change'} (#{number})"
        message = f"Issue #{a['issue']}. Written by an agent, reviewed at {a['sha'][:12]}, merged by the system when every check was green."
        if a.get("queue"):
            # projects.yml `merge_queue` (agentlib/mergequeue.py): the coordinator's merge queue
            # tests it on the default branch with the entries ahead of it and squash-merges it,
            # pinned to this commit, when every check there is green. Queued is in progress: the
            # planner waits on the label, and the merged line is written when it has merged.
            work = a.get("approved_run") if isinstance(a.get("approved_run"), int) and not isinstance(a.get("approved_run"), bool) else 0
            message = (f"Issue #{a['issue']}. Written by an agent, reviewed at {a['sha'][:12]}, merged by the merge queue when every check "
                       "on the default branch with it was green.")
            try:
                gh.comment(org, repo, number, mergequeue.enqueue_comment(a["sha"], int(a["issue"]), int(number), title, message, work,
                           task_hash=approval.task_hash, epoch=approval.epoch, scope_digest=approval.scope_digest))
                gh.add_labels(org, repo, number, [mergequeue.LABEL])
            except GitHubError as error:
                self.record("queue failed", where, f"{error.status} {error.message}; the next tick tries again", ok=False)
                return
            self.record("queued", where, f"queued {a['sha'][:12]} for the merge queue: {a['why']}")
            return
        try:
            # `sha` makes GitHub refuse the merge if the head moved in between.
            gh.merge(org, repo, number, a["sha"], a["method"], title, message)
        except GitHubError as error:
            if error.status in (405, 422):
                # Not allowed to merge it (a branch rule, a conflict, a
                # workflow file in the diff). Retrying every tick will not
                # help: hand it to a person.
                gh.add_labels(org, repo, number, [self.cfg.label("stuck")])
                gh.comment(
                    org, repo, number,
                    "The system tried to merge this pull request (green, approved with low risk) and GitHub refused: "
                    f"{prompts.one_line(error.message)}\n\n"
                    f"Needs a person: merge it by hand, or fix what blocks it and remove `{self.cfg.label('stuck')}`.",
                )
                self.record("merge refused, marked stuck", where, error.message, ok=False)
                return
            self.record("merge failed", where, f"{error.status} {error.message}; the next tick tries again", ok=False)
            return
        outcome = f"merged {a['sha'][:12]} ({a['method']}): {a['why']}"
        try:
            # The merged line: which change of which issue, at
            # which commit, merged by the tick, on whose approval.
            work = a.get("approved_run") if isinstance(a.get("approved_run"), int) and not isinstance(a.get("approved_run"), bool) else 0
            self.ledger(markers.merged_marker(repo, int(a["issue"]), int(number), a["sha"], runtime.run_id(), "tick", work, trial=self.cfg.is_trial(repo)),
                        f"{repo}#{a['issue']}: pull request #{number} merged at {a['sha'][:12]}")
        except (GitHubError, ValueError, TypeError, KeyError) as error:
            outcome += f"; the merged line could not be written ({getattr(error, 'status', type(error).__name__)})"
        try:
            if a.get("branch"):
                gh.delete_branch(org, repo, a["branch"])
        except GitHubError:
            outcome += "; could not delete the branch"
        self.record("merged", where, outcome)

    def merge_files(self, gh: GitHub, repo: str, number: int, sha: str) -> tuple[list | None, str]:
        """(the paths a control-repository pull request changes, read afresh
        from GitHub's list of its files, renames' old names too; '') or
        (None, why). The pull request is read again after its files: they
        count only if its head is still `sha`, the approved commit, so the
        list is that commit's (the merge itself is pinned to `sha` too)."""
        try:
            entries = gh.pull_files(self.cfg.org, repo, number)
            head = ((gh.pull(self.cfg.org, repo, number) or {}).get("head") or {}).get("sha")
        except GitHubError as error:
            return None, f"GitHub answered {error.status}"
        if head != sha:
            return None, "its head moved while its files were read"
        return controlpaths.listed_paths(entries, controlpaths.PULL_FILES_MOST)

    def kept_verdict(self, a: dict):
        """A verdict a review run finished and GitHub's rate limit kept it
        from writing (agentlib/keptverdict.py; the planner checked the run
        and its artifact): written to the Reviews ledger as that run's
        verdict, with `posted=` naming this tick run. Once: not when a line
        of the last days names the run already."""
        repo, pr, run = a["repo"], int(a["pr"]), int(a["run"])
        where = f"{repo}#{pr}"
        try:
            comment = keptverdict.posted(keptverdict.checked_comment(a["comment"], run, repo, int(a["issue"]), a["sha"]), runtime.run_id())
        except (KeyError, TypeError, ValueError) as error:
            self.record("kept verdict not written", where, f"review run {run}: {error}", ok=False)
            return
        recent = runtime.ledger_comments(self.control, self.cfg, planner.REVIEWS_TITLE, since=runtime.now() - timedelta(days=3))
        if any(entry.run == run for entry in markers.ledger_entries(recent, ACTIONS_BOT)):
            self.record("kept verdict already written", where, f"review run {run}: the Reviews ledger names it")
            return
        try:
            binding = keptverdict.checked_binding(a.get("binding"))
            if binding is None or self.write is None:
                raise effectivescope.ScopeError("the saved verdict has no authenticated scope binding or target identity")
            if (self.write.pull(self.cfg.org, repo, pr).get("head") or {}).get("sha") != a["sha"]:
                raise effectivescope.ScopeError("the pull request head changed")
            current = self.write.issue(self.cfg.org, repo, int(a["issue"]))
            vouched = trackers.trusted_vouch(self.control, self.cfg, repo, int(a["issue"]), runtime.now()) if (current.get("user") or {}).get("login") == self.cfg.bot_login else ""
            fingerprint = tasks.read(self.write, self.cfg, repo, current, markers.parse_epoch(binding.epoch), vouched).fingerprint
            if fingerprint != binding.task_hash:
                raise effectivescope.ScopeError("the authenticated task changed after the review")
            inputs = {"repo": repo, "issue": int(a["issue"]), "pr": pr, "task_hash": binding.task_hash, "epoch": binding.epoch}
            scope = effectivescope.resolve_review(self.control, self.cfg, inputs, a["sha"], target=self.write)
            effectivescope.check(scope, binding.scope_digest)
            effectivescope.check_review(self.control, self.cfg, inputs, a["sha"], scope, target=self.write)
        except (effectivescope.ScopeError, GitHubError, ValueError) as error:
            reason = f"GitHub answered {error.status}" if isinstance(error, GitHubError) else str(error)
            self.record("kept verdict held", where, f"review run {run}: {reason}; saved verdict retained without a writer retry", ok=False)
            return
        self.control.comment(self.cfg.org, self.cfg.control_repo, self.reviews_issue()["number"], comment)
        self.record("kept verdict written", where, a["why"])

    def merged_line(self, a: dict):
        """A change of the agents' a person merged (planner `person_merges`):
        its merged line, `by=person`."""
        # `by=tick`: the merge queue merged what the tick queued (planner person_merges).
        by = "tick" if a.get("by") == "tick" else "person"
        work = a.get("work") if by == "tick" and isinstance(a.get("work"), int) and not isinstance(a.get("work"), bool) else 0
        who = "the merge queue" if by == "tick" else "a person"
        self.ledger(markers.merged_marker(a["repo"], int(a["issue"]), int(a["pr"]), a["sha"], runtime.run_id(), by, work, trial=self.cfg.is_trial(a["repo"])),
                    f"{a['repo']}#{a['issue']}: pull request #{int(a['pr'])} was merged by {who}")
        self.record("merged line", f"{a['repo']}#{a['pr']}", f"merged by {who}, written down")

    def waits_line(self, waiting: list, actions: list | None = None):
        """What waited this tick (the plan's `waiting`), one comment in the
        month's Waits ledger, each wait with the planner's rule that holds
        it, and what moved since the tick before with who moved it
        (markers.waits_moves; the related change: read from the last line of the
        last two hours, none when there is none). Never fails the tick."""
        try:
            issue = runtime.state_issue(self.control, self.cfg, markers.WAITS_TITLE, markers.WAITS_BODY)
            items = [i for i in waiting if isinstance(i, dict)]
            since = (runtime.now() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
            try:
                earlier = markers.waits_entries(self.control.comments(self.cfg.org, self.cfg.control_repo, issue["number"], since=since), ACTIONS_BOT)
            except GitHubError:
                earlier = []
            moved = markers.waits_moves(earlier[-1] if earlier else None, items, [a for a in actions or [] if isinstance(a, dict)])
            self.control.comment(self.cfg.org, self.cfg.control_repo, issue["number"],
                                 markers.waits_comment(runtime.run_id(), runtime.now(), items, moved))
        except GitHubError as error:
            self.record("waits line failed", "Waits", f"{error.status} {error.message}", ok=False)

    def work(self, a: dict):
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], a["label_number"]
        resume = str((a.get("resume") or {}).get("prior") or "") if a.get("reason") in ("resume", "parked") else ""
        if resume and not markers.PRIOR_RE.match(resume) or (resume and "-" in resume.split(".", 1)[0]):
            self.record("could not start work", f"{repo}#{number}", "the kept work to carry on is not named as one earlier run's archive", ok=False)
            return
        if resume and a.get("mode") == "fix" and (a.get("reason") != "resume" or resume.split(".")[5] != "none"):
            self.record("could not start work", f"{repo}#{number}", "a saved fix must name its own contract-free archive", ok=False)
            return
        if a.get("reason") in ("resume", "parked") and not resume:
            self.record("could not start work", f"{repo}#{number}", "a resumed attempt names no kept work", ok=False)
            return
        where = f"{repo}#{number}"
        working = self.cfg.label("working")
        mode = a.get("ledger_mode") or a["mode"]
        # 1. The start is written down in this repository, before anything is
        #    started: the planner counts these, and nothing a run says later
        #    can take one back. 2. The mark. 3. The dispatch. If the dispatch
        #    itself fails, the start is taken back with a cancel line: a run
        #    that never existed must not use up the issue's starts.
        inputs = {
            "repo": repo, "issue": a["issue"], "mode": a["mode"], "pr": a.get("pr") or "", "attempt": a.get("attempt") or 1,
            "reason": a.get("reason") or "", "runner": a["runner"], "review_runner": a["review_runner"], "account": a["account"],
            "tries": a.get("tries") or 1, "timeout_minutes": a["timeout_minutes"], "epoch": a["epoch"], "task_hash": a["task_hash"],
            # The session store's anchor of the work, for the run's session
            # grant (docs/media.md, "The session grant"); empty when unknown.
            "session_anchor": a.get("session_anchor") or "",
            # Acts the ghost may ask for (docs/tools.md): set only for a
            # ticket a person allowed them on, so absent everywhere else.
            "create_acts": str(int(a["create_acts"])) if a.get("create_acts") else "",
            # Only these of the business's Google accounts (docs/google.md,
            # "Several accounts"): empty, every account it connected for its agents.
            "google_accounts": a.get("google_accounts") or "",
            # The first round of an attempt: only a work run's own finish job
            # starts a fix round (docs/how-it-works.md, "Fix rounds"). Kept
            # work carried on in a new attempt starts at round 2, from the
            # kept archive the planner named ("Kept work and the review cap").
            "round": "2" if resume else "", "prior": resume or "",
            # Which model family writes it (docs/how-it-works.md, "Which model writes").
            # Empty is Claude, so every run's binding stays as it was.
            "family": a.get("family") if a.get("family") in markers.OTHER_WRITERS else "",
            # One start's sandbox size, after a run killed for memory (planner `memory_size`).
            "sandbox": a.get("sandbox") if a.get("sandbox") in ("small", "standard", "large") else "",
            # A proof run, from a person's `proof:any` label (planner `proof_allowed`).
            "arch": "any" if a.get("arch") == "any" else "",
            # The shell set the planner picked by free room (docs/how-it-works.md,
            # "Which shell set"): one runner label, or empty for the usual one.
            # Only one of business.yml's sets (`runners.shells`); the run's
            # prepare job checks it again, with the repository's architecture.
            "shell": a["shell"] if a.get("shell") in {s.label for s in self.cfg.shell_sets} else "",
        }
        nonce = starts.new_nonce()
        restart = a.get("restart")
        # A branch left over from a pull request closed without merging
        # (planner `stale_branch`): removed before the dispatch, so the run
        # starts from the default branch instead of on commits it could
        # only add to. Only the issue's own agent branch, and only while it
        # is still at the closed pull request's head.
        stale = a.get("stale_branch") if isinstance(a.get("stale_branch"), dict) else None
        if stale and (restart or stale.get("branch") != markers.branch_for(a["issue"]) or not re.fullmatch(r"[0-9a-f]{40}", str(stale.get("sha") or ""))):
            stale = None
        self.ledger_start(
            markers.run_marker("start", repo, a["issue"], a["epoch"], mode, a["account"], a["task_hash"], run=runtime.run_id(), ghost=self.checked_ghost(a.get("ghost")),
                               family=a.get("family") if a.get("family") in markers.FAMILIES else "", labelled_by=str(a.get("labelled_by") or ""),
                               label_at=label_time(a.get("label_at")), trial=self.cfg.is_trial(repo), proof=a.get("arch") == "any",
                               why=a.get("why_code") if markers.why_code(a.get("why_code") or "") else "",
                               plan=str(a.get("plan") or "") if re.fullmatch(r"(?:claude-account-[1-9][0-9]?|chatgpt-plan|lab-model)", str(a.get("plan") or "")) else "",
                               model=str(a.get("model") or "") if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", str(a.get("model") or "")) else "",
                               shell=inputs["shell"]),
            "work", nonce, inputs, f"{repo}#{a['issue']}: start {a.get('attempt') or 1} ({mode}), {self.writer_words(a)}" + self.on_shift(self.checked_ghost(a.get("ghost")))
            + (f"; its model job on {inputs['shell']}" if inputs["shell"] else "")
            + (f"; removes {stale['branch']} at {stale['sha'][:12]}, left over from pull request #{int(stale.get('pr') or 0)} that was closed without merging" if stale else ""),
        )
        removed = ""
        try:
            if stale:
                now = gh.branch_sha(org, repo, stale["branch"])
                if now == stale["sha"]:
                    try:
                        gh.delete_branch(org, repo, stale["branch"])
                    except GitHubError:
                        # Gone already is as good; still there means the run
                        # could not push, so it is not started.
                        if gh.branch_sha(org, repo, stale["branch"]):
                            raise
                    removed = f"; removed {stale['branch']}, left over from closed pull request #{int(stale.get('pr') or 0)}"
                elif now:
                    # Someone pushed to it since the tick looked: theirs to
                    # keep. The run builds on it, as on any leftover branch.
                    removed = f"; kept {stale['branch']}: it moved since the planner looked"
            if restart:
                # A clean restart: the old pull request is closed and its
                # branch removed, so the new run starts from the default branch.
                gh.comment(org, repo, restart["pr"], "The fix rounds for this pull request are used up. The system is closing it and starting the issue again from scratch, once, with a brief that says what failed here.")
                gh.close_pull(org, repo, restart["pr"])
                try:
                    gh.delete_branch(org, repo, restart["branch"])
                except GitHubError:
                    pass
            gh.add_labels(org, repo, number, [working])
            gh.remove_label(org, repo, a["issue"], self.cfg.label("blocked"))
            work_run = self.control.dispatch(org, self.cfg.control_repo, "work.yml", self.ref, {**inputs, "nonce": nonce}, details=True)
            dispatchstatus.queued(a, work_run)
        except GitHubError as error:
            # Whatever failed after the start was written down (the restart's
            # calls, the label, the dispatch itself): no run exists, so the
            # start is taken back. The cancel names the nonce: should a run
            # with it turn up after all, it finds its start taken back.
            try:
                self.ledger_start(markers.run_marker("cancel", repo, a["issue"], a["epoch"], run=runtime.run_id()), "work", nonce, None,
                                  f"{repo}#{a['issue']}: the run was not started; that start does not count", cancel=True)
            finally:
                try:
                    gh.remove_label(org, repo, number, working)
                except GitHubError:
                    pass
            self.record("could not start work", where, f"{error.status} {error.message}", ok=False)
            return
        if work_run:
            # The run the start became, by its id (the hand-off ladder's trail links each run). Never fails the start.
            try:
                issue = runtime.state_issue(self.control, self.cfg, planner.RUNS_TITLE, markers.RUNS_BODY, when=runtime.now())
                self.control.comment(org, self.cfg.control_repo, issue["number"],
                                     markers.run_marker("dispatched", repo, a["issue"], a["epoch"], run=runtime.run_id(), work=work_run)
                                     + f"\n{repo}#{a['issue']}: that start is run {work_run}")
            except GitHubError as error:
                self.record("dispatched line failed", where, f"{error.status} {error.message}", ok=False)
        kind = "clean restart" if restart else ("fix run" if a["mode"] == "fix" else "work")
        self.record(f"started {kind}", where, f"{self.writer_words(a)}, runner {a['runner']}: {a['why']}{removed}")

    def review(self, a: dict):
        inputs = {"repo": a["repo"], "pr": a["pr"], "sha": a["sha"], "runner": a["runner"], "account": a["account"], "task_hash": a.get("task_hash") or "",
                  "epoch": a.get("epoch") or "0",
                  # Which family wrote the change: its review is by another (docs/how-it-works.md, "Which model writes").
                  "author_family": a.get("author_family") if a.get("author_family") in markers.OTHER_WRITERS else ""}
        # Written down before it is started, like a work run: a review that
        # dies without a verdict has still left this line for the planner to
        # count. A dispatch that failed is taken back.
        nonce = starts.new_nonce()
        seats = a.get("ghosts") if isinstance(a.get("ghosts"), dict) else {}
        gate, second = self.checked_ghost(seats.get("gate")), self.checked_ghost(seats.get("second"))
        if gate and second and gate["id"] == second["id"]:
            second = None
        self.ledger_start(markers.review_start_marker(a["repo"], a["pr"], a["sha"], runtime.run_id(), gate=gate, second=second),
                          "review", nonce, inputs, f"{a['repo']}#{a['pr']}: review of {a['sha'][:12]} started")
        try:
            self.control.dispatch(self.cfg.org, self.cfg.control_repo, "review.yml", self.ref, {**inputs, "nonce": nonce})
            dispatchstatus.queued(a)
        except GitHubError:
            self.ledger_start(markers.review_start_marker(a["repo"], a["pr"], a["sha"], runtime.run_id(), cancel=True), "review", nonce, None,
                              f"{a['repo']}#{a['pr']}: the review was not started; that start does not count", cancel=True)
            raise
        self.record("started review", f"{a['repo']}#{a['pr']}", a["why"])

    def file_lead_ticket(self, a: dict):
        """A ticket the lead asked for, as the planner decided it
        (agentlib/policy.py, docs/lead.md). In this order:

          1. the issue, filed as the bot with the `filed` and `lead` labels
             and WITHOUT the start label (or taken up, if an earlier tick
             filed it and died);
          2. the line in the Lead ledger, which names that issue and holds
             what the change may touch;
          3. for `start` only: the start label.

        The start label is the one thing that starts an agent, and the
        planner accepts the bot's start label only on an issue the bot
        opened that has a `start` line in the ledger. The line needs the
        issue's number, so the issue comes first; the label comes last,
        after the line is written. Whatever step this dies at, there is
        never a labelled issue without its line:

          * before 1: nothing happened; the request is still pending at the
            broker (it is reported done only after this tick) and the next
            tick decides it again;
          * between 1 and 2: an issue without the start label, a proposal at
            most (the `filed` label puts it in the Proposed lane); the next
            tick finds it by its body, exactly as the system writes it for
            that request, only on an issue the bot opened after the lead
            decided, and carries on from there: nothing is filed twice;
          * between 2 and 3: the line and no label, so nothing starts; the
            next tick, within the hour, puts the label on, unless someone
            put it on or took it off since, or the issue is blocked;
          * after 3: the next tick answers the request as recorded.

        LEAD_AUTOSTART is read again here, just before anything is filed:
        anything but exactly `true`, and a `start` is filed as a proposal.

        `never`: the line only, with issue 0. Nothing is filed. A ticket
        GitHub refuses to file there for good (CANNOT_FILE) becomes such a
        line too, with rule `cannot-file`."""
        request, outcome, rule, repo = a["request"], a["outcome"], a["rule"], a["repo"]
        org, run = self.cfg.org, runtime.run_id()
        where = f"{repo}: lead request {request['request_id'][:8]}"
        if outcome == "start" and runtime.env("LEAD_AUTOSTART") != "true":
            if a.get("recorded"):
                self.record("skipped", where, "LEAD_AUTOSTART is off now: the start label is not put on")
                return
            outcome, rule = "propose", "autostart-off"

        # The ledger's issue first: if it cannot be had, nothing is filed.
        if self._lead_issue is None and not a.get("recorded"):
            self._lead_issue = runtime.state_issue(self.control, self.cfg, leadtickets.TITLE, leadtickets.BODY)

        def ledger(number: int, note: str):
            self.control.comment(self.cfg.org, self.cfg.control_repo, self._lead_issue["number"],
                                 leadtickets.comment(repo, number, request, outcome, rule, a.get("max_changed_lines") or 1, run, note))

        if outcome == "never":
            ledger(0, f"{repo}: the lead asked for something policy.yml never does ({rule}); nothing was filed")
            self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": rule, "repo": repo, "issue": 0})
            self.record("lead request refused", where, a["why"])
            return
        if outcome not in ("start", "propose"):
            self.record("skipped", where, f"unknown outcome {outcome!r}", ok=False)
            return
        gh = self.need_write()
        ready = self.cfg.label("ready")
        number = int(a.get("issue") or 0)
        if not number:
            body, _hidden = leadtickets.ticket_body(request, outcome, rule, a.get("owner") or "", ready)
            try:
                number = int(gh.create_issue(org, repo, leadtickets.ticket_title(request), body, [self.cfg.label("filed"), self.cfg.label("lead")])["number"])
            except GitHubError as error:
                if error.status not in CANNOT_FILE:
                    raise
                # GitHub will not file it there (no such repository for this
                # token, issues switched off, a title or label it refuses):
                # asking again every tick changes nothing. Written down as
                # never, so the request is answered and not decided again.
                outcome, rule = "never", "cannot-file"
                ledger(0, f"{repo}: GitHub would not file the lead's ticket ({error.status}); nothing was filed")
                self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": rule, "repo": repo, "issue": 0})
                self.record("lead request not filed", where, f"{error.status} {prompts.one_line(error.message, 200)}", ok=False)
                return
        if not a.get("recorded"):
            ledger(number, f"{repo}#{number}: " + ("started for the owner" if outcome == "start" else "proposed; it waits for the owner's label") + f" ({rule})")
        if outcome == "start":
            gh.add_labels(org, repo, number, [ready])
        self.lead_results.append({"request_id": request["request_id"], "outcome": outcome, "rule": rule, "repo": repo, "issue": number})
        self.record("lead ticket started" if outcome == "start" else "lead ticket proposed", f"{repo}#{number}", a["why"])

    # ----------------------------------------------- jobs VECTOR drafted

    def _lead_line(self, repo: str, number: int, request: dict, outcome: str, rule: str, note: str, draft: dict | None = None):
        if self._lead_issue is None:
            self._lead_issue = runtime.state_issue(self.control, self.cfg, leadtickets.TITLE, leadtickets.BODY)
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._lead_issue["number"],
                             leadtickets.comment(repo, number, request, outcome, rule, 1, runtime.run_id(), note, draft))
        self.lead_results.append({"request_id": request["request_id"], "outcome": outcome, "rule": rule, "repo": repo, "issue": number})

    def draft_schedule(self, a: dict):
        """A job VECTOR drafted for the owner (docs/lead.md, "Jobs: the
        schedule kind"), with this workflow's own token on the control
        repository, in this order:

          1. the Lead ledger's issue (if it cannot be had, nothing is made);
          2. the new file, from the edit and the file on the default branch,
             held to scheduledraft.check (a digest, no auto_start, the
             snapshot or the web, at most 3 tickets): else a `never` line;
          3. no other open draft of the same file (else `never`,
             schedule-draft-waiting);
          4. the branch `schedule-draft/<id>-<request>` from the default
             branch, the file committed on it, the pull request;
          5. the line: `propose`, schedule.draft, the pull request's number,
             and a block with the file's SHA-256 and the branch.

        Whatever step this dies at, nothing merges without the line and the
        owner's yes: before 5 the request is still pending at the broker and
        the next tick takes up the branch and its pull request by name (the
        branch's file is replaced with the one this tick makes). `mode:
        record` (a refusal, a member's answer) writes the line only."""
        request, outcome, rule, repo = a["request"], a["outcome"], a["rule"], a["repo"]
        where = f"{repo}: the lead's job request {request['request_id'][:8]}"
        if a.get("mode") == "record":
            self._lead_line(repo, 0, request, outcome, rule, f"{repo}: a job the lead asked for; nothing was drafted or merged ({rule})")
            self.record("job request recorded", where, a["why"])
            return
        if self._lead_issue is None:
            self._lead_issue = runtime.state_issue(self.control, self.cfg, leadtickets.TITLE, leadtickets.BODY)
        org, control, base = self.cfg.org, self.cfg.control_repo, self.ref
        path = request["paths"][0]
        # The same steps for a drafted job and for a change to the goals
        # (agentlib/goalsdraft.py): only the file and its rules differ.
        draft = goalsdraft if path == goalsdraft.PATH else scheduledraft
        word = "goals" if draft is goalsdraft else "job"

        def refuse(rule_: str, why: str):
            self._lead_line(repo, 0, request, "never", rule_, f"{repo}: the {word} change was not drafted ({rule_})")
            self.record(f"{word} not drafted", where, why)

        try:
            edit = draft.parse_edit(request["body"])
            if draft.path_of(edit["id"]) != path:
                raise draft.DraftError(f"{'goals' if draft is goalsdraft else 'schedule'}-path", "the edit names another file than the request's path")
            current, _blob = self.control.file_text(org, control, path, base)
            text, job, notes, model = draft.make(edit, current, runtime.now().date())
        except draft.DraftError as error:
            refuse(error.rule, prompts.one_line(str(error), 300))
            return
        if draft is scheduledraft:
            try:
                before = schedules.parse(edit["id"], current) if current else None
            except schedules.ScheduleError:
                before = None
            if scheduledraft.raises_paid(before, job, self.cfg):
                # A paid model, or a paid job more often: a person's yes only.
                notes.append("This puts the job on a paid model, or runs a job on one more often: it merges only on the owner's yes, never by itself.")
        branch = draft.branch_name(edit["id"], request["request_id"])
        drafts = [p for p in self.control.open_pulls(org, control)
                  if str((p.get("head") or {}).get("ref") or "").startswith(draft.branch_prefix(edit["id"]))
                  and ((p.get("user") or {}).get("login")) == ACTIONS_BOT]
        if any(p["head"]["ref"] != branch for p in drafts):
            refuse(f"{'goals' if draft is goalsdraft else 'schedule'}-draft-waiting", f"another draft of this {word} change waits for the owner's answer")
            return
        mine = next((p for p in drafts if p["head"]["ref"] == branch), None)
        if self.control.branch_sha(org, control, branch) is None:
            head = self.control.branch_sha(org, control, base)
            if head is None:
                raise GitHubError(404, "GET", base, "the default branch could not be read")
            self.control.create_branch(org, control, branch, head)
        _old, blob = self.control.file_text(org, control, path, branch)
        if _old != text:
            self.control.put_file(org, control, path, branch, text, draft.COMMIT_MESSAGE.format(request=request["request_id"][:8]), blob)
        if mine is None:
            heading = goalsdraft.title(edit) if draft is goalsdraft else f"Schedule {edit['action']}: {edit['id']}"
            mine = self.control.create_pull(org, control, heading, draft.preview(edit, job, self.cfg.timezone, notes, model), branch, base)
        number = int(mine["number"])
        self._lead_line(repo, number, request, "propose", rule, f"{repo}#{number}: a {word} change drafted for the owner's yes ({rule})",
                        {"path": path, "sha256": draft.sha256(text), "branch": branch, "action": edit["action"]})
        self.record(f"{word} drafted", f"{repo}#{number}", a["why"])

    def merge_schedule(self, a: dict):
        """The owner said yes to a drafted job: merge its pull request, and
        only if it is still exactly what was drafted: open, from the draft's
        branch of this repository, opened by this workflow's identity, one
        file changed (the job's), whose text at the head hashes to the
        draft line's SHA-256. Squashed, pinned to that head, with a fixed
        title. Then the line: `start`, schedule.merge. Anything else is a
        `never` line and nothing merges."""
        request, repo, number = a["request"], a["repo"], int(a["pr"])
        org, control, path = self.cfg.org, self.cfg.control_repo, request["paths"][0]
        where = f"{repo}#{number}"
        draft = goalsdraft if path == goalsdraft.PATH else scheduledraft
        word = "goals" if draft is goalsdraft else "job"

        def refuse(rule_: str, why: str):
            self._lead_line(repo, number, request, "never", rule_, f"{repo}#{number}: the {word} change was not merged ({rule_})")
            self.record(f"{word} not merged", where, why)

        pull = self.control.pull(org, control, number)
        head = pull.get("head") or {}
        if pull.get("state") != "open" or pull.get("merged"):
            return refuse("schedule-draft-missing", "the draft's pull request is not open")
        if (head.get("ref") != a["branch"] or ((head.get("repo") or {}).get("full_name") or "").lower() != f"{org}/{control}".lower()
                or ((pull.get("user") or {}).get("login")) != ACTIONS_BOT or ((pull.get("base") or {}).get("ref")) != self.ref):
            return refuse("schedule-draft-changed", "the pull request is not the draft this tick opened")
        files = [f.get("filename") for f in self.control.pull_files(org, control, number)]
        if files != [path]:
            return refuse("schedule-draft-changed", "the pull request changes more than the job's file")
        text, _blob = self.control.file_text(org, control, path, head.get("sha") or "")
        if text is None or draft.sha256(text) != a["sha256"]:
            return refuse("schedule-draft-changed", "the file is not the one drafted")
        try:
            draft.check(draft.id_of_path(path), text)
        except draft.DraftError as error:
            return refuse(error.rule, prompts.one_line(str(error), 300))
        job = draft.id_of_path(path)
        heading = goalsdraft.merge_title(a.get("action") or "", number) if draft is goalsdraft else f"Schedule {a.get('action') or 'change'}: {job} (#{number})"
        self.control.merge(org, control, number, head["sha"], "squash", heading,
                           f"Merged on the owner's yes in the Command Center (the lead's request {request['request_id'][:8]}, "
                           f"the draft {a.get('draft_request', '')[:8]}).")
        self._lead_line(repo, number, request, "start", a["rule"], f"{repo}#{number}: merged on the owner's yes ({a['rule']})")
        try:
            self.control.delete_branch(org, control, a["branch"])
        except GitHubError:
            pass
        self.record(f"{word} merged", where, a["why"])

    def edit_schedule(self, a: dict):
        """An owner's change to a job from the Schedules screen, made by
        `_edit_schedule` below. A step GitHub refuses (the branch, the file,
        opening the pull request: a token that may not open one, a rule on
        the branch) never fails the tick: the change waits and is tried
        again each tick, and once it has waited EDIT_GIVE_UP since the
        owner's choice (or at once, when the choice says no time) it is
        refused with GitHub's reason, its pull request closed and its branch
        removed. One choice that cannot be made never stops the rest."""
        cid, job = a["choice_id"], (a.get("detail") or {}).get("job") or "?"
        try:
            self._edit_schedule(a)
        except NoAppToken:
            # The workflow's own token may not open pull requests (an
            # organisation's rule we keep); only the business's App does it.
            self._edit_waits_or_gives_up(a, cid, job, NO_APP_WORDS, "no_app")
        except GitHubError as error:
            self._edit_waits_or_gives_up(a, cid, job, prompts.one_line(f"{error.status} {error.message}", 100), "make_failed")

    def _edit_waits_or_gives_up(self, a: dict, cid: str, job: str, why: str, word: str):
        """A change that could not be made this tick waits, said in plain
        words, and EDIT_GIVE_UP after the owner's choice it is refused: its
        pull request closed and its branch removed (by the App, when there
        is one; a branch the App made only the App removes)."""
        asked = markers.parse_time(a.get("at") or "")
        if asked is not None and runtime.now() - asked <= EDIT_GIVE_UP:
            head = "it waits" if word == "no_app" else "GitHub refused a step"
            self.record("job change waits", job, f"{head}; it is tried again next tick, for {EDIT_GIVE_UP_WORDS} "
                                                 f"after the owner's choice: {why}")
            return
        org, control = self.cfg.org, self.cfg.control_repo
        branch = scheduledraft.screen_branch(job, cid)
        if self.write is not None:
            try:
                for pull in self.control.pulls_for_branch(org, control, branch, state="open"):
                    self.write.close_pull(org, control, int(pull["number"]))
                if self.control.branch_sha(org, control, branch) is not None:
                    self.write.delete_branch(org, control, branch)
            except GitHubError:
                pass
        self._refuse_choice(cid, job, word, why=why)

    def _refuse_choice(self, cid: str, job: str, word: str, **names):
        line = choices.LINES[word].format(**names)[:choices.MAX_LINE]
        self.choice_outcomes.append({"choice_id": cid, "state": "refused", "line": line})
        self.record("job change refused", job, line)

    def _edit_schedule(self, a: dict):
        """An owner's change to a job from the Schedules screen (docs/
        sessions.md, "The Schedules screen"), on the control repository: read
        with this workflow's own token, written (the branch, the file, the
        pull request, its merge) with the business's App token, in this order:

          1. the job's new file (or its removal), made from the owner's
             change and the file on the default branch, and held to the
             loader (agentlib/scheduledraft.py `screen_text`): else refused;
          2. if the default branch already holds it (a tick that died after
             merging), its pull request is looked up, nothing is changed;
          3. otherwise the branch `schedule-edit/<job>-<choice>`, the file
             on it, the pull request, merged on this choice (the owner's
             yes to exactly this change), squashed and pinned to its head;
          4. the Choices ledger line, with the pull request's address, and
             the outcome the card shows.

        A merge GitHub refuses leaves the pull request open and the choice
        pending: the next tick tries again, and after six hours it is
        refused with GitHub's reason and the pull request is closed."""
        org, control, base = self.cfg.org, self.cfg.control_repo, self.ref
        kind, detail, cid = a["kind"], a["detail"], a["choice_id"]
        job = detail["job"]

        def refuse(word: str, **names):
            self._refuse_choice(cid, job, word, **names)

        if kind == "add_job":
            current = scheduledraft.template_text(detail.get("template") or job)
            if current is None:
                return refuse("template_gone")
        else:
            current, _blob = self.control.file_text(org, control, scheduledraft.path_of(job), base)
        try:
            path, text = scheduledraft.screen_text(kind, detail, current)
        except scheduledraft.DraftError as error:
            if error.rule == "schedule-missing" and kind == "remove_job":
                path, text = scheduledraft.path_of(job), None
            elif error.rule == "schedule-missing":
                return refuse("job_gone")
            else:
                return refuse("edit_invalid", why=prompts.one_line(str(error), 120))
        branch = scheduledraft.screen_branch(job, cid)
        there, _blob = self.control.file_text(org, control, path, base)
        url = None
        if there == text:
            # Made already: by an earlier tick that died before its line.
            merged = [p for p in self.control.pulls_for_branch(org, control, branch, state="all") if p.get("merged_at") or p.get("merged")]
            url = (merged[0].get("html_url") if merged else None)
        else:
            if kind in ("duplicate_job", "add_job") and there is not None:
                return refuse("id_taken")
            # Every write with the business's App (the workflow's own token
            # may not open a pull request); reads stay on the control token.
            gh = self.write
            if gh is None:
                raise NoAppToken()
            if self.control.branch_sha(org, control, branch) is None:
                head = self.control.branch_sha(org, control, base)
                if head is None:
                    raise GitHubError(404, "GET", base, "the default branch could not be read")
                gh.create_branch(org, control, branch, head)
            on_branch, blob = self.control.file_text(org, control, path, branch)
            message = f"Schedule change from the Schedules screen: {job} (an owner's choice {cid[4:12]})"
            if text is None and on_branch is not None:
                gh.delete_file(org, control, path, branch, message, blob)
            elif text is not None and on_branch != text:
                gh.put_file(org, control, path, branch, text, message, blob)
            open_ = [p for p in self.control.pulls_for_branch(org, control, branch, state="open") if ((p.get("user") or {}).get("login")) == self.cfg.bot_login]
            title = {"edit_job": f"Schedule change: {job}", "duplicate_job": f"Schedule duplicate: {job} as {detail.get('new_id')}",
                     "remove_job": f"Schedule removal: {job}", "add_job": f"Schedule added: {detail.get('new_id')} from the template {job}"}[kind]
            body = (f"An owner's change from the Schedules screen (choice `{cid}`), made by the tick and merged on that choice.\n\n"
                    f"- Job: `{job}`\n- From: `{json.dumps(detail.get('from') or {}, sort_keys=True)}`\n- To: `{json.dumps(detail.get('to') or {}, sort_keys=True)}`"
                    + (f"\n- New job: `{detail.get('new_id')}`" if kind in ("duplicate_job", "add_job") else ""))
            pull = open_[0] if open_ else gh.create_pull(org, control, title, body, branch, base)
            number = int(pull["number"])
            head = ((self.control.pull(org, control, number) or {}).get("head") or {}).get("sha") or ((pull.get("head") or {}).get("sha"))
            try:
                gh.merge(org, control, number, head, "squash", f"{title} (#{number})",
                                   f"Merged on an owner's choice in the Schedules screen ({cid}).")
            except GitHubError as error:
                asked = markers.parse_time(a.get("at") or "")
                if asked is not None and runtime.now() - asked > EDIT_GIVE_UP:
                    gh.close_pull(org, control, number)
                    return refuse("merge_failed", why=prompts.one_line(str(error), 100))
                self.record("job change waits", f"{control}#{number}", f"GitHub did not merge it yet: {prompts.one_line(str(error), 200)}")
                return
            try:
                gh.delete_branch(org, control, branch)
            except GitHubError:
                pass
            url = f"https://github.com/{org}/{control}/pull/{number}"
        words = None
        when = (detail.get("to") or {}).get("when")
        if when is None and kind in ("duplicate_job", "add_job") and current:
            try:
                when = schedules.parse(job, current).when
            except schedules.ScheduleError:
                when = None
        if when and kind != "remove_job":
            words = whenwords.words(when, self.cfg.timezone)
        line = scheduledraft.screen_line(kind, detail, a.get("name") or job, words)
        if self._choice_issue is None:
            self._choice_issue = runtime.state_issue(self.control, self.cfg, choices.TITLE, choices.BODY)
        self.control.comment(org, self.cfg.control_repo, self._choice_issue["number"],
                             choices.comment(cid, kind, job, 0, runtime.run_id(), None, None, line, url))
        self.choice_outcomes.append({"choice_id": cid, "state": "done", "line": line, **({"url": url} if url else {})})
        self.record(f"job change: {kind}", job, line)

    def file_ticket(self, source, a: dict):
        """The issue for a tracker's ready item (docs/tickets.md: a Plane work
        item, a Linear issue), as the planner decided it, in the lead's
        order and for the lead's reasons (`file_lead_ticket`):

          1. the issue, filed as the bot with the `filed` label and the
             source's (`plane`, `linear`) and WITHOUT the start label (or
             taken up, if an earlier tick filed it and died: the planner
             found it by its whole body);
          2. the line in the source's ledger, which names that issue and
             the item;
          3. the start label.

        There is never a labelled issue without its line. Then the tracker
        hears that a ghost picked it up (scripts/tickets_tick.py sends it
        after the status feed). A ticket GitHub refuses to file there for
        good (CANNOT_FILE) is said on the item instead. With `recorded`, the
        line is there already (a tick died before the label): only step 3."""
        org, repo, item, run = self.cfg.org, a["repo"], a["item"], runtime.run_id()
        gh = self.need_write()
        ready, name = self.cfg.label("ready"), source.name
        updates = self.ticket_updates[source.kind]
        number = int(a.get("issue") or 0)
        if a.get("recorded"):
            gh.add_labels(org, repo, number, [ready])
            self.record(f"{name} ticket started", f"{repo}#{number}", a["why"])
            return
        # The ledger's issue first: if it cannot be had, nothing is filed.
        if source.kind not in self._ledger_issues:
            self._ledger_issues[source.kind] = runtime.state_issue(self.control, self.cfg, source.title, source.body)
        if not number and a.get("public"):
            # A promoted item for a public repository (docs/lead.md,
            # "Grooming the backlog"): its text checked once more here.
            hit = publicguard.find(self.cfg, a["title"], a["body"], private_repos=(self.cfg.control_repo,))
            if hit:
                self.record(f"{name} ticket not filed", f"{repo}: {name} {item['ref']}", f"not filed in public {repo} ({hit})", ok=False)
                return
        if not number:
            try:
                number = int(gh.create_issue(org, repo, a["title"], a["body"], [self.cfg.label("filed"), self.cfg.label(source.kind)])["number"])
            except GitHubError as error:
                if error.status not in CANNOT_FILE:
                    raise
                updates.append(trackers.update(item["id"], item["project_id"], f"refused/cannot-file/{repo}",
                                               f"No ghost takes this: GitHub would not file an issue in `{repo}` ({error.status}). "
                                               "Check that the repository exists and has issues switched on."))
                self.record(f"{name} ticket not filed", f"{repo}: {name} {item['ref']}", f"{error.status} {prompts.one_line(error.message, 200)}", ok=False)
                return
        self.control.comment(org, self.cfg.control_repo, self._ledger_issues[source.kind]["number"],
                             source.comment(repo, number, item["id"], item["project_id"], item["ref"], run, a.get("by_id") or "", a.get("ghost"),
                                            vouched=a.get("vouched") is True, call=a.get("call") if thread.parse(a.get("call")) else ""))
        gh.add_labels(org, repo, number, [ready])
        server = (runtime.env("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        handed = (f"Assigned to {a.get('callsign') or 'the ghosts'} by {a.get('by') or 'a member'}." if a.get("how") == "assignment"
                  else ((f"Proposed by {a['origin']} and accepted by VECTOR; " if a.get("origin") else "")
                        + "Promoted from the backlog by the lead: it was decision-ready under policy."
                        + (f" It was asked for in the founders' call of {thread.parse(a['call'])[0]} (line {thread.parse(a['call'])[1]}). Not what was "
                           "meant? Say so here, or stop it from its card on any screen: the ghost stops and nothing merges."
                           if thread.parse(a.get("call")) else "")) if a.get("how") == "lead"
                  else f"Made ready by {a.get('by') or 'a member'}.")
        updates.append(trackers.update(
            item["id"], item["project_id"], f"picked/{repo}/{number}",
            f"{a.get('callsign') or 'A ghost'} picked this up: it works on it as {org}/{repo}#{number} on GitHub. This item hears about a pull "
            f"request, a merge, or anything only a person can decide. {handed}",
            [{"title": f"GitHub: {repo}#{number}", "url": f"{server}/{org}/{repo}/issues/{number}"}], a.get("state") or "", a.get("assignee") or "",
            a.get("writer") or ""))
        self.record(f"{name} ticket started", f"{repo}#{number}", a["why"])

    def send_ghost_message(self, a: dict):
        """A message between ghosts the planner decided (agentlib/
        ghostmessages.py): its line in this month's Messages ledger, and
        nothing else. What it sends (the note, the tracker comment) the
        planner already put in the plan, keyed: the step after the status
        feed sends it, and every tick again for a while, each key once."""
        if self._message_issue is None:
            self._message_issue = runtime.state_issue(self.control, self.cfg, ghostmessages.TITLE, ghostmessages.BODY)
        block = a["block"]
        note = (f"{block['from'] or 'a ghost'} to {block['to'] or a['block'].get('about')} about {block['about']}: {a['outcome']} ({a['rule']})")
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._message_issue["number"],
                             ghostmessages.comment(a["key"], a["outcome"], a["rule"], runtime.run_id(), block, note))
        self.record("message between ghosts", a["key"], f"{a['outcome']} ({a['rule']})")

    def file_plane_ticket(self, a: dict):
        self.file_ticket(trackers.PLANE, a)

    def file_linear_ticket(self, a: dict):
        self.file_ticket(trackers.LINEAR, a)

    def file_tracker_item(self, a: dict):
        """An item for the company's tracker, as the planner decided it
        (agentlib/trackeritems.py): its line in the `Tracker <yyyy-mm>`
        ledger, with the whole item, and then the item handed to the step
        after Act, which sends it to the broker. The line comes first: a tick
        that dies after it is followed by one that sends the item again from
        the line (the plan's `tracker_resend`), and the broker creates it
        once, by its key."""
        made, kind, source = a["item"], a["kind"], a["source"]
        if self._tracker_issue is None:
            self._tracker_issue = runtime.state_issue(self.control, self.cfg, trackeritems.TITLE, trackeritems.BODY)
        note = f"{source}: \"{made['title'][:120]}\" for the tracker ({kind} {made['project']})"
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._tracker_issue["number"], trackeritems.comment(kind, source, runtime.run_id(), made, note))
        self.tracker_creates.append({"kind": kind, "item": made})
        if a.get("lead_request"):
            # Answered `filed` with the item's reference once the step after
            # this one has it (scripts/lead_tick.py reads its results).
            self.lead_results.append({"request_id": a["lead_request"], "outcome": "filed", "rule": a.get("rule") or "tracker_items", "repo": "", "issue": 0,
                                      "tracker_key": made["key"]})
        self.record("tracker item written down", f"{kind} {made['project']}: {made['key']}", a["why"])

    def propose_admin(self, a: dict):
        """A proposal to the business's admin system, as the planner decided
        it (agentlib/adminrequests.py): its line in the `Admin proposals
        <yyyy-mm>` ledger, then handed to the tracker step after Act, which
        sends it to the broker once."""
        if getattr(self, "_admin_issue", None) is None:
            self._admin_issue = runtime.state_issue(self.control, self.cfg, adminrequests.TITLE, adminrequests.BODY)
        note = f"proposed by the scheduled job's run {int(a['run'])}: {a['proposal'].get('why') or 'a proposal'}"
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._admin_issue["number"], adminrequests.comment(a["key"], runtime.run_id(), a["proposal"], note))
        self.tracker_creates.append({"kind": "admin", "item": {"key": a["key"], "arguments": a["proposal"]["arguments"]}})
        self.record("admin proposal written down", a["key"], a["why"])

    def make_act(self, a: dict):
        """An act for the business's own product, as the planner decided it
        (agentlib/actrequests.py): its line in the `Acts <yyyy-mm>` ledger,
        then handed to the tracker step after Act, which sends it to the
        broker once by its key (the broker keeps each key once too, across
        restarts, in its spend ledger)."""
        if getattr(self, "_act_issue", None) is None:
            self._act_issue = runtime.state_issue(self.control, self.cfg, actrequests.TITLE, actrequests.BODY)
        note = f"asked for by the scheduled job's run {int(a['run'])} (digest #{a.get('number')}): {a['entry'].get('why') or 'an act'}"
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._act_issue["number"], actrequests.comment(a["key"], runtime.run_id(), a["entry"], note))
        self.tracker_creates.append({"kind": actrequests.RESULT_KIND, "number": a.get("number"),
                                     "item": {"key": a["key"], "act": a["entry"]["act"], "arguments": a["entry"]["arguments"]}})
        self.record("act written down", a["key"], a["why"])

    def desk_tickets_line(self, a: dict):
        """VECTOR's desk's tickets from a call still on (agentlib/planner.py
        `handle_desk_tickets`): one ghost tickets request line, source
        `call`, for the call's page here. The next tick decides each by
        policy.yml, as a ghost's."""
        self.control.comment(self.cfg.org, self.cfg.control_repo, self.reviews_issue()["number"],
                             ghosttickets.request_comment(self.cfg.control_repo, int(a["issue"]), 0, runtime.run_id(), "call", a["items"]))
        self.record("desk tickets written down", f"{self.cfg.control_repo}#{int(a['issue'])}", a["why"])

    def event_tickets_line(self, a: dict):
        """The event bus's tickets for alerts (agentlib/planner.py
        `handle_event_tickets`; broker/eventtickets.py): one ghost tickets
        request line, source `event`, in this repository. The next tick
        decides each by policy.yml, as a ghost's."""
        self.control.comment(self.cfg.org, self.cfg.control_repo, self.reviews_issue()["number"],
                             ghosttickets.request_comment(self.cfg.control_repo, 0, 0, runtime.run_id(), "event", a["items"]))
        self.record("alert tickets written down", f"{len(a['items'])} ticket(s)", a["why"])

    def event_ticket_close(self, a: dict):
        """An alert's ticket whose incident closed (agentlib/planner.py
        `handle_event_tickets`): a comment, and the issue closed when nothing
        was started for it. A started one is noted only: its ghost carries
        on, and its review decides."""
        gh = self.need_write()
        if a.get("close"):
            gh.comment(self.cfg.org, a["repo"], int(a["issue"]), "The alert this ticket was filed for has closed, and nothing was started for it: "
                                                                 "closed. If it comes back, the event bus files it again.")
            gh.close_issue(self.cfg.org, a["repo"], int(a["issue"]), reason="not_planned")
            self.record("alert ticket closed", f"{a['repo']}#{a['issue']}", a["why"])
            return
        gh.comment(self.cfg.org, a["repo"], int(a["issue"]), "The alert this ticket was filed for has closed. The work goes on: if the change is "
                                                             "no longer needed, say so in the pull request and close it.")
        self.record("alert ticket noted", f"{a['repo']}#{a['issue']}", a["why"])

    def file_ghost_ticket(self, a: dict):
        """A ticket a ghost proposed, as the planner decided it
        (agentlib/ghosttickets.py; docs/tickets.md, "Tickets from the
        ghosts"). In this order, so that whatever step this dies at, nothing
        is filed twice and nothing is filed without a line:

          * for the tracker: its Tracker ledger line (the step after Act
            creates it, by its key, exactly once), then its Ghost tickets
            line. A tick that dies in between leaves the key in the Tracker
            ledger, and a key there is never decided again;
          * as a GitHub issue: the issue, as the bot, with `agent-filed`
            (and `from:<origin>`) and never the start label (or taken up, if
            an earlier tick filed it and died: the planner found its key's
            line in it), then its Ghost tickets line with the issue's number;
          * never: the line only, with issue 0.

          * start: as a GitHub issue, then its `start` line, then the start
            label, last: the planner accepts the bot's label only on an issue
            the bot opened that has a `start` line. LEAD_AUTOSTART is read
            again here: anything but exactly `true`, and it is filed as a
            proposal. `recorded`: the line is there and a tick died before
            the label; only the label.

        A ticket GitHub refuses to file there for good (CANNOT_FILE) becomes
        a `never` line, rule `cannot-file`."""
        if a.get("recorded"):
            if runtime.env("LEAD_AUTOSTART") != "true":
                self.record("skipped", a["key"], "LEAD_AUTOSTART is off now: the start label is not put on")
                return
            self.need_write().add_labels(self.cfg.org, a["repo"], int(a["issue"]), [self.cfg.label("ready")])
            self.record("ghost's ticket started", f"{a['repo']}#{a['issue']}", a["why"])
            return
        item, made, outcome, rule, repo = a["item"], a["key"], a["outcome"], a["rule"], a["repo"]
        if outcome == "start" and runtime.env("LEAD_AUTOSTART") != "true":
            outcome, rule = "propose", "autostart-off"
        origin, who, depth = a["origin"], a["who"], int(a["depth"])
        if self._ghost_issue is None:
            self._ghost_issue = runtime.state_issue(self.control, self.cfg, ghosttickets.TITLE, ghosttickets.BODY)

        def ledger(number: int, outcome_: str, rule_: str, where: str, note: str):
            block = {"kind": item["kind"], "max_changed_lines": max(1, int(a.get("max_changed_lines") or 1)), "paths": list(item["paths"]),
                     "size": int(item["size"]), "title": ghosttickets.ticket_title(item), "source": who.get("source") or "author",
                     "ghost": who.get("ghost") or "", "role": who.get("role") or "", "session": who.get("session") or "", "where": where}
            if a.get("lane") in triage.LANES and outcome_ in ("propose", "never"):
                # Who decides it (agentlib/triage.py), for the retro's count.
                block["lane"] = a["lane"]
            self.control.comment(self.cfg.org, self.cfg.control_repo, self._ghost_issue["number"],
                                 ghosttickets.comment(made, repo, number, outcome_, rule_, (origin["repo"], origin["issue"]), depth, runtime.run_id(), block, note))

        source = f"{origin['repo']}#{origin['issue']}"
        if outcome == "never":
            ledger(0, "never", rule, "", f"{made} from {source}: not filed ({rule})")
            self.record("ghost's ticket not filed", made, a["why"])
            return
        if outcome not in ("start", "propose"):
            self.record("skipped", made, f"unknown outcome {outcome!r}", ok=False)
            return
        if outcome == "propose" and a["where"] in ("plane", "linear"):
            tracked = a["tracked"]
            self.file_tracker_item({"item": tracked, "kind": a["where"], "source": "ghost", "why": a["why"]})
            ledger(0, outcome, rule, a["where"], f"{made} from {source}: for the tracker ({a['where']} {tracked['project']}), filed by "
                                                f"{who.get('callsign') or 'a ghost'}")
            self.record("ghost's ticket for the tracker", made, a["why"])
            return
        gh = self.need_write()
        org, number = self.cfg.org, int(a.get("issue") or 0)
        if not number:
            run_url = f"https://github.com/{org}/{self.cfg.control_repo}/actions/runs/{int(origin['run'])}" if origin.get("run") else ""
            if a.get("public"):
                # A public repository: only a start, its text with nothing
                # private (agentlib/publicguard.py), checked once more here,
                # and no `from:` label (it may name a private repository).
                body, _hidden = ghosttickets.public_ticket_body(item, made, who, outcome, rule)
                hit = publicguard.find(self.cfg, ghosttickets.ticket_title(item), body, private_repos=(self.cfg.control_repo,))
                # A split's part is filed whether it starts or waits: its text is held to the
                # private terms like a start's, and it carries no start label until it is decided.
                split_part = who.get("source") == "split"
                if (outcome != "start" and not split_part) or hit:
                    why = hit or "only a start is filed in a public repository"
                    ledger(0, "never", "public.private-term" if hit else "repo-public", "", f"{made} from {source}: not filed in public {repo} ({why})")
                    self.record("ghost's ticket not filed", made, why)
                    return
                labels = [self.cfg.label("filed")]
            else:
                lane = a.get("lane") if outcome == "propose" and a.get("lane") in triage.LANES else ""
                section = triage.lane_section(lane, a.get("lane_why") or "") if lane else None
                body, _hidden = ghosttickets.ticket_body(item, made, who, {**origin, "run_url": run_url}, depth, outcome, rule, self.cfg.label("ready"),
                                                         first=section)
                labels = [self.cfg.label("filed")] + [label for label in [ghosttickets.from_label(origin["repo"], origin["issue"])] if label]
                if lane:
                    # Whose it is (docs/lead.md, "Triage"): the session store
                    # keeps what isn't the owner's out of his "Needs you".
                    labels.append(triage.label(lane))
            # The ticket's labels the repository has, and its milestone
            # (agentlib/githubcatalog.py): nothing is made, a label or a
            # milestone it does not have is left out.
            milestone = None
            if item.get("labels") or item.get("module") or item.get("cycle"):
                try:
                    repo_labels, milestones = gh.repo_labels(org, repo), gh.open_milestones(org, repo)
                    kept, _left = githubcatalog.labels_for(item.get("labels"), repo_labels, self.cfg.labels.values())
                    labels += [label for label in kept if label not in labels][:6]
                    milestone = githubcatalog.milestone_for(item, milestones, runtime.now().strftime("%Y-%m-%d"))
                except GitHubError:
                    pass
            try:
                number = int(gh.create_issue(org, repo, ghosttickets.ticket_title(item), body, labels, milestone=milestone)["number"])
            except GitHubError as error:
                if error.status not in CANNOT_FILE:
                    raise
                ledger(0, "never", "cannot-file", "", f"{made} from {source}: GitHub would not file it in {repo} ({error.status})")
                self.record("ghost's ticket not filed", made, f"{error.status} {prompts.one_line(error.message, 200)}", ok=False)
                return
        by = who.get("callsign") or "a ghost"
        ledger(number, outcome, rule, "github", f"{repo}#{number} from {source}: " + (f"filed by {by}; starts by itself ({rule})" if outcome == "start"
                                                                                    else f"proposed by {by}; it waits for a person's label"))
        if outcome == "start":
            gh.add_labels(org, repo, number, [self.cfg.label("ready")])
        elif ghosttickets.workflow_change(item) and repo == origin["repo"] and not a.get("issue"):
            # A CI workflow change the work needs: the work it
            # came from links to it, on its pull request, or on the issue
            # when nothing was published. Display only: a failure is said
            # in the summary and changes nothing.
            on = int(origin.get("pr") or 0) or int(origin["issue"])
            try:
                gh.comment(org, repo, on, f"The CI workflow change this work needs was filed for a person: #{number}. "
                                          "Agents may not edit workflows, so a person makes it.")
            except GitHubError as error:
                self.record("could not link the workflow ticket", f"{repo}#{on}", f"{error.status}; the ticket is filed all the same")
        self.record("ghost's ticket started" if outcome == "start" else "ghost's ticket proposed", f"{repo}#{number}", a["why"])

    def note(self, a: dict):
        gh = self.need_write()
        gh.comment(self.cfg.org, a["repo"], a["number"], a["comment"])
        self.record("left a note", f"{a['repo']}#{a['number']}", a["why"])

    def schedule(self, a: dict):
        inputs = {"schedule": a["id"], "runner": a["runner"], "account": a["account"], "timeout_minutes": a["timeout_minutes"],
                  # A doctor's session in the store, for its run's session
                  # grant (docs/shift-doctor.md); the ticket job reads it from
                  # the inputs. Empty for every other schedule.
                  "session_anchor": a.get("session_anchor") or "",
                  # A model trial is started by hand only (docs/schedules.md,
                  # "A model trial"): the planner's start is never one, and
                  # says so in the digest the run checks.
                  "trial": "",
                  # A `model: frontier` job the order put on the gateway's model
                  # (docs/schedules.md, "Claude, in order"), and why; else empty.
                  "fallback": a.get("fallback") or "",
                  # The events this run starts on (docs/schedules.md, "Starting on an event"); else empty.
                  "events": "",
                  # A late run's slot (docs/schedules.md, "A late run"); its name then ends in "(late)". Else empty.
                  "late": a.get("late") or ""}
        if a.get("event_entry"):
            # Started on events (docs/schedules.md, "Starting on an event"):
            # their references for the run, and their keys written down first,
            # so each event starts one run whatever step this dies at.
            inputs["events"] = a.get("events") or "[]"
            event_nonce = self.schedule_event_line({"id": a["id"], "entry": a["event_entry"], "why": "the events this run starts on"})
        # Written down before it is started, like a work run and a review:
        # the line is what the started run shows for itself.
        nonce = starts.new_nonce()
        self.ledger_start(starts.schedule_start_marker(a["id"], a["account"], runtime.run_id()), "schedule", nonce, inputs,
                          f"schedule {a['id']}: started, account {a['account']}")
        try:
            self.control.dispatch(self.cfg.org, self.cfg.control_repo, "schedule.yml", self.ref, {**inputs, "nonce": nonce})
            dispatchstatus.queued(a)
        except GitHubError:
            self.ledger_start(starts.schedule_start_marker(a["id"], a["account"], runtime.run_id(), cancel=True), "schedule", nonce, None,
                              f"schedule {a['id']}: the run was not started", cancel=True)
            if a.get("event_entry"):
                # Its events were not started on: they wait for the next tick.
                self.control.comment(self.cfg.org, self.cfg.control_repo, self._event_issue["number"], schedevents.cancel(a["id"], runtime.run_id(), event_nonce))
            raise
        self.record("started schedule", a["id"], a["why"])

    def schedule_event_line(self, a: dict) -> str:
        """A line of the Schedule events ledger (agentlib/schedevents.py): the
        keys of what started a job, or the first sight of its triggers. Its
        nonce, which a cancel line names."""
        if getattr(self, "_event_issue", None) is None:
            self._event_issue = runtime.state_issue(self.control, self.cfg, schedevents.TITLE, schedevents.BODY)
        entry = dict(a["entry"], nonce=secrets.token_hex(8))
        self.control.comment(self.cfg.org, self.cfg.control_repo, self._event_issue["number"], schedevents.line(a["id"], runtime.run_id(), entry))
        self.record("schedule events written down", a["id"], a["why"])
        return entry["nonce"]

    # ----------------------------------------------------------------- run

    def out_of_allowance(self) -> RateLimited | None:
        """The refusal of a token whose allowance ran out this tick (the App's
        write token or the workflow's own), or None."""
        for client in (self.write, self.control):
            refused = getattr(client, "exhausted", None)
            if refused is not None:
                return refused
        return None

    def run(self, plan: dict):
        for action in sorted(plan.get("actions", []), key=lambda a: ORDER.get(a.get("type"), 99)):
            dispatch = action.get("type") in dispatchstatus.KINDS
            if dispatch:
                action["dispatch"] = {"state": "attempted"}
            handler = getattr(self, action.get("type", ""), None) if action.get("type") in ORDER else None
            where = action.get("id") or (f"job {(action.get('detail') or {}).get('job')}" if action.get("type") == "edit_schedule" else
                                         f"{action.get('repo')}#{action.get('label_number') or action.get('pr') or action.get('number')}")
            # GitHub's allowance ran out (docs/how-it-works.md, "GitHub's rate
            # limit"): Act stops here, between two actions, never inside one.
            # The action it was in took its own way out (a start line gets its
            # cancel line, a label that did not go on starts nothing); the
            # ones after it are not begun, and the next tick plans them again.
            if self.out_of_allowance() is not None:
                self.record("not done", where, f"{action.get('type')}: no GitHub allowance left this tick; the next tick plans it again", ok=False)
                if dispatch:
                    action["dispatch"] = {"state": "not_started", "why": self.results[-1][2]}
                continue
            if handler is None:
                self.record("skipped", where, f"unknown action {action.get('type')!r}", ok=False)
                continue
            before, failed = len(self.results), self.failed
            try:
                handler(action)
            except GitHubError as error:
                self.record(f"{action['type']} failed", where, f"{error.status} {error.message}", ok=False)
            finally:
                if dispatch and action["dispatch"]["state"] == "attempted":
                    action["dispatch"] = {"state": "failed" if self.failed > failed else "not_started",
                                          "why": self.results[-1][2] if len(self.results) > before else "the action did not confirm a dispatch"}
        dispatchstatus.finish(plan, self.cfg)
        if isinstance(plan.get("waiting"), list) and getattr(self.control, "exhausted", None) is None:
            self.waits_line(plan["waiting"], plan.get("actions") if isinstance(plan.get("actions"), list) else [])

    def summary(self) -> str:
        if not self.results:
            return "### Done\n\nNothing to do.\n"
        lines = ["### Done", "", "| What | Where | Outcome |", "| --- | --- | --- |"]
        for what, where, outcome in self.results:
            lines.append(f"| {what} | {where} | {prompts.one_line(outcome, 500).replace('|', chr(92) + '|')} |")
        return "\n".join(lines) + "\n"


# The most Act waits for GitHub's rate limit, in seconds, per token.
ACT_LIMIT_WAIT = 10


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    # Where to leave what became of the lead's requests (scripts/lead_tick.py
    # tells the broker), and what to tell each tracker (scripts/tickets_tick.py):
    # `--plane-results`, `--linear-results`. Without them, nothing is left.
    files = {"--lead-results": "", "--tracker-create": "", **{f"--{source.kind}-results": "" for source in trackers.SOURCES}}
    while len(argv) >= 3 and argv[1] in files and not files[argv[1]]:
        files[argv[1]], argv = argv[2], argv[:1] + argv[3:]
    lead_results = files["--lead-results"]
    if len(argv) != 1:
        print("usage: act.py plan.json [--lead-results FILE] [--tracker-create FILE] " + " ".join(f"[--{source.kind}-results FILE]" for source in trackers.SOURCES))
        return 2
    runtime.require_enabled()
    cfg = config.load()
    runtime.require_control_repo(cfg)
    with open(argv[0], encoding="utf-8") as handle:
        plan = json.load(handle)
    api = runtime.env("GITHUB_API_URL", "https://api.github.com")
    write_token = os.environ.get("WRITE_TOKEN", "")
    # A few seconds for GitHub's rate limit at most, per token: past that Act
    # stops between actions (Actor.run), and the next tick plans the rest again.
    control = runtime.github_from_env("CONTROL_TOKEN")
    control.limit_wait = ACT_LIMIT_WAIT
    try:
        ghosts = ghosts_mod.load()
    except config.ConfigError as error:
        print(f"::warning::no ghosts on this tick's start lines: {prompts.one_line(str(error), 300)}")
        ghosts = None
    write = GitHub(write_token, api=api) if write_token else None
    if write is not None:
        write.limit_wait = ACT_LIMIT_WAIT
    actor = Actor(cfg, write, control, runtime.env("GITHUB_REF_NAME", "main"), ghosts)
    actor.run(plan)
    dispatchstatus.save(argv[0], plan)
    if lead_results:
        handle = os.open(lead_results, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump({"results": actor.lead_results}, out, ensure_ascii=True)
    if files["--tracker-create"]:
        handle = os.open(files["--tracker-create"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump({"items": actor.tracker_creates}, out, ensure_ascii=True)
    # The choices carried out, beside the Plane results (scripts/tickets_tick.py
    # `report` tells the session store); with no tracker results, nowhere.
    there = files.get("--plane-results") or files.get("--linear-results") or ""
    if there and actor.choice_outcomes:
        handle = os.open(os.path.join(os.path.dirname(there), "choice-results.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump({"outcomes": actor.choice_outcomes}, out, ensure_ascii=True)
    for source in trackers.SOURCES:
        path = files[f"--{source.kind}-results"]
        if path:
            handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(handle, "w", encoding="ascii") as out:
                json.dump({"updates": actor.ticket_updates[source.kind]}, out, ensure_ascii=True)
    runtime.summary(actor.summary())
    for what, where, outcome in actor.results:
        print(prompts.one_line(f"{what}: {where}: {outcome}", 600))
    return 1 if actor.failed else 0


if __name__ == "__main__":
    sys.exit(main())
