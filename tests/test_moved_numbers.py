"""A ticket that moved to the lab forge with its repository has another number there, and the ledgers and the tracker's items
keep GitHub's (agentlib/ledgerread.py `renumbered`; docs/how-it-works.md, "When a repository moves"). Its item, its limits,
what it was narrowed to and its hand-off stay its own, in the planner and in a run, and a number nobody can tell is never
taken for a closed ticket. With tickets as the system files them, footer and all."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, BOT, CONTROL, NOW, FakeGitHub

import test_choices_tick as tct
import test_effective_scope as tes
import test_ghost_tickets as tgt
import test_groom as tg
import test_ladder as tl
import test_lead_tick as tlt
import test_plane as tp
import test_sizecheck as tsc
import test_unstick as tu
import work
from agentlib import choices, effectivescope, ghosttickets, github, homes, leadtickets, ledgerread, markers, origins, planner, sizecheck, stallplan, trackers, unstick
from agentlib.forgeread import ForgeError
from agentlib.forgeroute import Failed
from agentlib.forgetickets import ForgeTickets
from agentlib.github import GitHubError
from test_homes import registry

FIRST = 100000
CLOSED, PULL = 400, 77           # a ticket closed before the move and a pull request: they keep GitHub's numbers


def kept(*tickets) -> tuple:
    """The store's rows of a repository's open tickets, each opened again as FIRST + its number, and its last row."""
    rows = [{"number": FIRST + old, "kind": "issue", "old": old, "origin": {"author": {"login": BOT}, "created_at": fx.ago(hours=9), "last_event": 0}} for old in tickets]
    end = {"count": len(rows), "digest": origins.digest_of(rows), "twice": [], "at": fx.ago(hours=1),
           "old": {**{name: [] for name in origins.BECAME}, "completed": [CLOSED], "merged": [PULL]}}
    return rows, end


class There:
    """The forge as the engine asks it: this repository's tickets by the numbers they have now, and GitHub's as `ForgeTickets` answers them."""

    def __init__(self, gh, where: dict, away=()):
        self._gh, self.where, self.asked = gh, where, []

        def rows(repo):
            self.asked.append(repo)
            if repo in away:
                raise Failed("the broker answered 503")
            return kept(*where.get(repo, ()))
        self._tickets = ForgeTickets(None, "acme", origins=rows)
        self.moved_tickets = self._tickets.moved_tickets
        for repo in where:
            self._tickets._home = lambda _owner, name: f"repos/acme/{name}"

    def __getattr__(self, name):
        return getattr(self._gh, name)

    def issues(self, owner, repo, *args, **kwargs):
        self.repo(owner, repo)
        self._tickets._before(repo)
        return self._gh.issues(owner, repo, *args, **kwargs)

    open_items = issues

    def repo(self, owner, repo):
        if owner != "acme" or repo not in self.where:
            raise ForgeError(404, f"repos/{owner}/{repo}", "not there")
        return {"name": repo, "full_name": f"{owner}/{repo}", "default_branch": "main", "archived": False, "private": True, "id": 5}

    def seen_at(self, *_args):
        return True

    def issue(self, owner, repo, number):
        self.repo(owner, repo)
        old = self._tickets._old(owner, repo, number, "issue")
        return old if isinstance(old, dict) else self._gh.issue(owner, repo, old or number)


def at_home(gh, away=(), **where):
    """The client by home, with these repositories on the forge: {name: its tickets' numbers at GitHub}."""
    names = {name.replace("_", "-"): tickets for name, tickets in where.items()}
    lives = registry(**{**{name: "github" for name in (CONTROL, "app", "agents", "web", "docs") if name not in names}, **{name: "forge" for name in names}})
    return homes.ByHome(gh, There(gh, names, away), lives, "acme")


class Pure(unittest.TestCase):
    MOVED = {"app": {7: 100007, 9: 100009}}

    def one(self, title, body, moved=None):
        (found,) = ledgerread.renumbered(title, [{"id": 5, "body": body, "user": {"login": ACTIONS_BOT}}], self.MOVED if moved is None else moved)
        self.assertEqual((found["id"], found["user"]), (5, {"login": ACTIONS_BOT}))
        return found["body"]

    def test_only_the_engines_own_fields_change(self):
        for title, body, want in (
                ("Plane", "<!-- agent-plane-ticket repo=app issue=7 item=x run=7 -->\n<!-- agent-plane-follows app#9 -->\napp#7 issue=7",
                 "<!-- agent-plane-ticket repo=app issue=100007 item=x run=7 -->\n<!-- agent-plane-follows app#100009 -->\napp#7 issue=7"),
                ("Ghost tickets", "<!-- agent-ghost-ticket key=ghost/7/a/1 repo=lib issue=7 outcome=start origin=app#7 run=7 -->\napp#7",
                 "<!-- agent-ghost-ticket key=ghost/7/a/1 repo=lib issue=7 outcome=start origin=app#100007 run=7 -->\napp#7"),
                ("Split", '<!-- agent-split key=size/app/7/2026 outcome=duplicate run=7 -->\n```json\n{"of":9,"reason":"x,\\"of\\":7,"}\n```',
                 '<!-- agent-split key=size/app/100007/2026 outcome=duplicate run=7 -->\n```json\n{"of":100009,"reason":"x,\\"of\\":7,"}\n```'),
                ("Unstick", '<!-- agent-unstick card=app#7 class=b run=7 -->\n```json\n{"rest": "unstick/app/7/follow", "task_card": "app#7", "why": "app#7"}\n```',
                 '<!-- agent-unstick card=app#100007 class=b run=7 -->\n```json\n{"rest": "unstick/app/7/follow", "task_card": "app#100007", "why": "app#7"}\n```'),
                ("Keeper", "<!-- agent-keep card=app#7 verdict=done run=7 -->", "<!-- agent-keep card=app#100007 verdict=done run=7 -->")):
            self.assertEqual(self.one(title, body), want)

    def test_what_did_not_move_stays_as_it_is(self):
        line = "<!-- agent-plane-ticket repo=app issue=8 item=x run=7 -->"
        self.assertEqual(self.one("Plane", line), line, "closed before the move")
        self.assertEqual(self.one("Plane", "<!-- agent-plane-ticket repo=apple issue=7 item=x -->"), "<!-- agent-plane-ticket repo=apple issue=7 item=x -->")
        self.assertEqual(self.one("Plane", "said by hand: repo=app issue=7 "), "said by hand: repo=app issue=7 ")
        for title in ("Runs", "Reviews", "Grants", "Accounts", "Stalls", "Tracker"):
            self.assertEqual(self.one(title, "<!-- agent-run repo=app issue=7 run=1 -->"), "<!-- agent-run repo=app issue=7 run=1 -->", title)
        comments = [{"body": "<!-- agent-plane-ticket repo=app issue=7 -->"}]
        self.assertIs(ledgerread.renumbered("Plane", comments, {}), comments, "nothing moved: nothing is looked at")
        ledgerread.renumbered("Plane", comments, self.MOVED)
        self.assertEqual(comments[0]["body"], "<!-- agent-plane-ticket repo=app issue=7 -->", "the ledger's own copy is not written")

    def test_which_tickets_moved_is_the_stores_word(self):
        gh = at_home(FakeGitHub(), app=(7, 9))
        self.assertEqual(homes.moved_tickets(gh, None, "app"), {7: 100007, 9: 100009})
        self.assertEqual(homes.moved_tickets(gh, None, "agents"), {})
        self.assertEqual(homes.moved_here(gh), ({"app": {7: 100007, 9: 100009}}, {}))
        known, unknown = homes.moved_here(at_home(FakeGitHub(), away=("app",), app=(7,), lib=(9,)))
        self.assertEqual((known, list(unknown)), ({"lib": {9: 100009}}, ["app"]))
        self.assertEqual(homes.moved_here(FakeGitHub()), ({}, {}))


class Cards(tp.Base):
    """ticket 425 on 2026-12-28: its ledger line said control#557, the forge's ticket was #100004, and the planner took it for closed."""
    plan_with = tg.Planned.plan

    def setUp(self):
        super().setUp()
        self.gh.add_repo("lib")
        self.ledger(tp.ledger_line())
        self.away, self.moved = (), {"app": (501,)}

    def plan(self, doc, **more):
        real = self.gh
        self.gh = at_home(real, self.away, **self.moved)
        try:
            return self.plan_with(doc=doc, **more)
        finally:
            self.gh = real

    def doc(self, state="started", closed_rows=()):
        doc = tg.document(tg.row(7, state={"name": {"started": "In Progress", "backlog": "Backlog"}.get(state, "Todo"), "group": state})) if state else tg.document()
        doc["keep"] = True
        doc["projects"][0]["keep"] = {"cards": [], "closed": list(closed_rows)}
        return doc

    def updates(self, p):
        return [u for u in p["plane_updates"] if u["item"] == tp.uid(7)]

    def of(self, p, kind):
        return [a for a in p["actions"] if a["type"] == kind]

    def finished(self, group="completed"):
        return {"id": tp.uid(7), "ref": "ACME-7", "group": group, "updated_at": fx.ago(minutes=5)}

    def test_a_card_whose_ticket_was_finished_on_the_forge_moves(self):
        ended = {"number": 100501, "state": "closed", "state_reason": "completed", "closed_by": {"login": "nick"}, "closed_at": fx.ago(hours=1),
                 "labels": [{"name": "agent-plane"}], "title": "Fix the parser (ACME-7)", "body": ""}
        read = self.gh.issue
        self.gh.issue = lambda owner, name, number: dict(ended) if (name, number) == ("app", 100501) else read(owner, name, number)
        (update,) = self.updates(self.plan(self.doc()))
        self.assertEqual((update["key"], update["state"]), ("closeddone/app/100501", "group:completed"))

    def test_a_card_in_progress_hears_of_its_open_ticket(self):
        self.mirror(100501)
        p = self.plan(self.doc())
        self.assertEqual((self.filed(p), [u["key"] for u in self.updates(p)]), ([], ["picked/app/100501"]), "which ticket is its own, said once with its number now")

    def test_closing_a_card_closes_the_moved_ticket(self):
        for labels in (("agent-filed", "agent-plane", "agent-ready"), ("agent-filed", "agent-plane", "agent-builder")):
            for group, reason in (("completed", "completed"), ("cancelled", "not_planned")):
                self.gh.items["app"] = []
                self.mirror(100501, labels=labels)
                (closes,) = self.of(self.plan(self.doc(state="", closed_rows=[self.finished(group)])), "close_mirror")
                self.assertEqual((closes["repo"], closes["issue"], closes["reason"]), ("app", 100501, reason))

    def test_a_builders_ticket_is_not_taken_up_again(self):
        """Its card in the backlog with the same text: `agent-ready` went on beside `agent-builder`."""
        for state in ("backlog", "unstarted"):
            self.gh.items["app"] = []
            first = self.filed(self.plan(self.doc(state)))
            body = first[0]["body"] if first else None
            for labels in (("agent-filed", "agent-plane", "agent-builder"), ("agent-filed", "agent-plane", "agent-ready")):
                self.gh.items["app"] = []
                self.mirror(100501, labels=labels, body=body)
                self.assertEqual(self.filed(self.plan(self.doc(state))), [], (state, labels))

    def test_a_ticket_closed_before_the_move_still_counts_as_closed(self):
        self.ledger(tp.ledger_line(issue=CLOSED))
        p = self.plan(self.doc())
        (update,) = self.updates(p)
        self.assertIn(f"/app/{CLOSED}", update["key"])
        self.assertTrue(update["state"], "it moves, as it did before")

    def test_unreadable_origins_hold_that_repository_and_no_other(self):
        self.away, self.moved = ("app",), {"app": (501,), "lib": (601,)}
        self.ledger(tp.ledger_line(), tp.ledger_line(repo="lib", issue=601, n=8))
        self.mirror(100501)
        self.gh.items["lib"] = [dict(self.gh.items["app"][0], number=100601)]
        doc = self.doc(state="", closed_rows=[self.finished(), dict(self.finished(), id=tp.uid(8), ref="ACME-8")])
        p = self.plan(doc)
        self.assertEqual([(a["repo"], a["issue"]) for a in self.of(p, "close_mirror")], [("lib", 100601)])
        self.assertIn("app: could not list issues", " ".join(p["warnings"]))
        for state in ("started", "backlog"):
            p = self.plan(self.doc(state))
            self.assertEqual((self.updates(p), [a for a in self.filed(p) if a["repo"] == "app"]), ([], []), "never taken for closed")

    def test_a_second_repository_goes_the_same_way(self):
        self.moved = {"app": (501,), "lib": (501,)}
        self.ledger(tp.ledger_line(), tp.ledger_line(repo="lib", n=8))
        self.mirror(100501)
        self.gh.items["lib"] = [dict(self.gh.items["app"][0])]
        p = self.plan(self.doc(state="", closed_rows=[self.finished(), dict(self.finished(), id=tp.uid(8), ref="ACME-8")]))
        self.assertEqual(sorted((a["repo"], a["issue"]) for a in self.of(p, "close_mirror")), [("app", 100501), ("lib", 100501)])


class HandOffs(unittest.TestCase):
    """An item keeps the key it was filed with, `builder/app/501`; who reads a ticket out of it asks for its number now."""

    def planner(self, **over):
        p = planner._Planner.__new__(planner._Planner)
        p.__dict__.update({"moved_now": {"app": {501: 100501}}, "ticket_lines": {"plane": []}, "docs": {}, "tracker_lines": [], "_builder_filed": set(), **over})
        return p

    def test_the_key_as_it_was_filed_and_as_it_is_read(self):
        p = self.planner()
        self.assertEqual([p.key_now(k) for k in ("builder/app/501", "unstick/app/501/follow2", "builder/app/502", "builder/lib/501", "stall/app/501/x", None)],
                         ["builder/app/100501", "unstick/app/100501/follow2", "builder/app/502", "builder/lib/501", "stall/app/501/x", ""])
        self.assertEqual(p.ticket_keys("app", 100501), ["builder/app/100501", "builder/app/501"])
        self.assertEqual(p.ticket_keys("app", 502), ["builder/app/502"])

    def test_no_second_item_for_a_ticket_that_has_one(self):
        with mock.patch.object(planner._Planner, "open_keys", lambda _p: {"builder/app/501": "ACME"}):
            self.assertEqual(self.planner().builder_item("app", 100501), "builder/app/501", "the key the tracker knows it by")

    def test_what_a_ticket_left_over_keeps_the_key_it_was_filed_with(self):
        with mock.patch.object(planner._Planner, "open_keys", lambda _p: {"unstick/app/501/follow": "ACME"}):
            p = self.planner()
            self.assertEqual(p.key_filed("unstick/app/100501/follow"), "unstick/app/501/follow")
            self.assertEqual(p.key_filed("unstick/app/100501/follow2"), "unstick/app/100501/follow2", "nothing was filed so: a new one")

    def test_a_handoff_waits_for_the_moved_ticket(self):
        ticket = dict(fx.issue(100501, ["agent-builder"], user=BOT), state="open", body="Do it.")
        p = self.planner(open_issues={"app": {100501: ticket}}, handoff_reads=0, handoff_first={}, cfg=fx.cfg(), ghost_policy={}, lead={},
                         gh=mock.Mock(issue=mock.Mock(side_effect=AssertionError("it is listed: nothing is read"))), org="acme")
        row = {"id": tp.uid(9), "project_id": "p", "key": "builder/app/501", "created_at": fx.ago(hours=3)}
        self.assertIsNone(stallplan.Stalls.handoff_ticket(p, row, "", "group:completed"))
        ticket["labels"] = [{"name": "agent-ready"}]
        self.assertEqual(stallplan.Stalls.handoff_ticket(p, row, "", "group:completed")["wait"]["line"], "issue app#100501 closed")

    def test_a_finished_handoff_closes_the_moved_ticket(self):
        acts = []
        ticket = fx.issue(100501, ["agent-builder"], user=BOT)
        p = self.planner(open_issues={"app": {100501: ticket}}, unlisted=set(), cfg=fx.cfg(), merged_lines=[{"repo": "app", "issue": 100600, "pr": 9}],
                         act=lambda kind, why, **more: acts.append((kind, more["repo"], more["issue"])))
        p.close_first({"key": "builder/app/501", "group": "completed", "ref": "ACME-9"}, {"repo": "app", "issue": 100600, "item": tp.uid(9)})
        self.assertEqual(acts, [("close_mirror", "app", 100501)])


class Starts(unittest.TestCase):
    """The day of the move 161 of 308 tickets were held as labelled by someone who may not start work, and 20 parts' wholes were sorted anew."""
    MOVED = {"app": {7: 100007}}

    def planner(self, **over):
        p = planner._Planner.__new__(planner._Planner)
        item = dict(fx.issue(100007, ["agent-ready"], user=BOT), state="open", body="Do it.")
        p.__dict__.update({"moved_now": self.MOVED, "ticket_lines": {"plane": []}, "docs": {}, "choices": [], "cfg": fx.cfg(), "org": "acme", "control": CONTROL, "now": NOW,
                           "open_issues": {"app": {100007: item}}, "_hold_lines": None, "gh": FakeGitHub(), "_tickets": {},
                           **{name: [] for name in ("lead_lines", "ghost_lines", "choice_lines", "split_lines", "unstick_lines", "triage_lines", "run_lines")}, **over})
        p.lead_line_ok = lambda _line: True
        p.run_ok = lambda *_args, **_kwargs: True
        return p

    def read(self, title, reader, comment):
        return reader(ledgerread.renumbered(title, [comment], self.MOVED), ACTIONS_BOT)

    def test_the_bots_label_counts_by_every_line_from_before_the_move(self):
        self.assertFalse(self.planner().label_counts("app", 100007)(BOT), "nothing says who started it")
        copy = tsc.split_line("size/app/7/20261127T193000Z", outcome="duplicate", rule="duplicate", of=9)
        for what in ({"lead_lines": self.read("Lead", leadtickets.lines, tlt.line(issue=7))},
                     {"ticket_lines": {"plane": self.read("Plane", trackers.SOURCES[0].lines, tp.ledger_line(issue=7))}},
                     {"ghost_lines": self.read("Ghost tickets", ghosttickets.lines, tgt.ghost_line("ghost/1/author/1", issue=7, outcome="start", rule="start_alone.fix"))},
                     {"choice_lines": self.read("Choices", choices.lines, tct.line(issue=7))},
                     {"split_lines": self.read("Split", sizecheck.lines, copy)},
                     {"unstick_lines": self.read("Unstick", unstick.lines, tl.line("app#7", "again", fx.ago(hours=2)))}):
            (name, lines), = what.items()
            self.assertTrue(lines["plane"] if name == "ticket_lines" else lines, name)
            self.assertTrue(self.planner(**what).label_counts("app", 100007)(BOT), name)
            self.assertFalse(self.planner(**what).label_counts("app", 100007)("stranger"), name)

    def test_and_by_the_digest_of_the_job_that_filed_it(self):
        gh = FakeGitHub()
        gh.add_repo(CONTROL)
        gh.digest(40, "ci-doctor", body=f"Tickets: {markers.ticket_marker('app', 7, 5)} {markers.ticket_marker('app', 100300, 6)}")
        p = self.planner(gh=gh, _tickets=None)
        self.assertEqual(p.filed_tickets(), {("app", 100007): 5, ("app", 100300): 6})
        self.assertTrue(p.label_counts("app", 100007)(BOT))

    def test_a_split_ticket_is_its_parts_still_and_is_not_sorted_again(self):
        (line,) = self.read("Split", sizecheck.lines, tsc.split_line("size/app/7/20261127T193000Z"))
        self.assertEqual((line["repo"], line["issue"], line["outcome"]), ("app", 100007, "split"))

    def ladder(self, done=(), noes=(), starts=(), whole=True):
        acts, waits = [], []
        lines = [found for comment in done for found in self.read("Unstick", unstick.lines, comment)]
        no = mock.Mock(verdict="request_changes", error="", risk="low", run=1, at=None, writer="claude")
        p = self.planner(unstick_lines=lines, run_lines=[{"repo": "app", "issue": 7, "kind": "start", "family": family} for family in starts], ghosts=None)
        p.act = lambda kind, why, **more: acts.append((kind, more.get("move"), more.get("writer")))
        p.wait = lambda *args: waits.append(args[2])
        p.verdicts = lambda _repo, number, scoped=True: [no] * dict(noes).get(number, 0)
        p.continued_runs = lambda *_args: set()
        p.whole, p.one_family, p.gpt_ready, p.findings = lambda *_args: whole, lambda *_args: "", lambda: "", lambda *_args: []
        with mock.patch.object(planner.ladder, "candidates", return_value=["claude", "gpt"]), mock.patch.object(planner.ladder, "LADDER_FROM", NOW - timedelta(days=1)):
            return p.ladder_step("app", 100007, 100007, "the reviewer turned it down 2 times", "0", None, "", "turned_down", stuck_already=True), acts, waits

    def test_the_ladder_goes_on_where_it_stood(self):
        narrowed = tl.line("app#7", "narrow", fx.ago(hours=9), klass="turned_down", request="a" * 32)
        anew = tl.line("app#100007", "again", fx.ago(minutes=30), klass="turned_down")
        self.assertEqual(self.ladder(noes=[(7, 2)], starts=["claude"])[0], "vector", "two noes before the move: not the same writer a third time")
        for done in ((narrowed,), (narrowed, anew)):
            rung, acts, _ = self.ladder(done, [(7, 2)], ["claude"])
            self.assertEqual((rung, acts), ("writer", [("unstick", "writer", "gpt")]), "a line of the new number sets nothing back")
        self.assertEqual(self.ladder((anew,), starts=["claude"])[1], [("unstick", "writer", "gpt")], "who tried it before the move is not asked again")

    def test_what_was_tried_before_and_cant_be_read_waits(self):
        self.assertEqual(self.ladder(whole=False), ("", [], ["queued"]))


class Runs(unittest.TestCase):
    """What a run is held to is as before the move, whichever line of the ticket's it finds first."""

    def setUp(self):
        self.control = FakeGitHub()
        self.control.add_repo(CONTROL)
        self.gh = at_home(self.control, app=(57,))
        self.inputs = {"repo": "app", "issue": 100057}

    def limits(self, *more):
        self.control.state_issue("Ghost tickets", 9, [tgt.ghost_line("ghost/1/author/1", issue=57, outcome="start", rule="start_alone.fix")])
        self.control.state_issue("Plane", tp.PLANE_ISSUE, list(more))
        issue = {"user": {"login": BOT}, "body": "why\n\n---\nKey: ghost/1/author/1\n", "labels": [{"name": "agent-ready"}]}
        self.control.events[("app", 100057)] = [fx.labeled("agent-ready", actor=BOT)]
        return work.lead_scope_of(self.gh, fx.cfg(), self.inputs, self.gh, issue)

    WANT = {"paths": [], "max_changed_lines": 30, "request": ghosttickets.request_id("ghost/1/author/1")}

    def test_a_moved_tickets_limits_are_its_own_still(self):
        self.assertEqual(json.loads(self.limits()), self.WANT)

    def test_and_after_its_card_took_it_up_again_with_a_line_of_the_new_number(self):
        self.assertEqual(json.loads(self.limits(tp.ledger_line(issue=100057, n=7))), self.WANT, "never `none`: that is no limits at all")

    def test_unreadable_origins_refuse_the_run(self):
        self.gh = at_home(self.control, away=("app",), app=(57,))
        with self.assertRaises(GitHubError):
            self.limits(tp.ledger_line(issue=100057, n=7))

    def test_a_job_without_a_client_by_home_asks_with_its_pass_or_refuses(self):
        lives = registry(app="forge", agents="github")
        with mock.patch.object(homes.projects, "load_homes", lambda *_a: lives), mock.patch.object(homes, "_TOLD", {}):
            with mock.patch.object(homes.brokerclient, "run_pass", lambda name: ""), self.assertRaises(GitHubError):
                homes.moved_tickets(self.control, fx.cfg(), "app")
            asked = []
            client = mock.Mock(moved_tickets=lambda repo: asked.append(repo) or {57: 100057})
            with mock.patch.object(homes.brokerclient, "run_pass", lambda name: "pass" if name == "FORGE_VERIFY_PASS_FILE" else ""), \
                    mock.patch.object(homes, "by_pass", lambda gh, cfg, name: client if name == "FORGE_VERIFY_PASS_FILE" else self.fail(name)):
                for _ in range(3):
                    self.assertEqual(homes.moved_tickets(self.control, fx.cfg(), "app"), {57: 100057})
                self.assertEqual(asked, ["app"], "once a step")
                self.assertEqual(homes.moved_tickets(self.control, fx.cfg(), "agents"), {})

    def test_the_tickets_item_and_what_it_follows(self):
        self.control.state_issue("Plane", tp.PLANE_ISSUE, [tp.ledger_line(issue=57, n=7)])
        cfg = tp.Base("setUp")
        cfg.setUp()
        found = trackers.trusted_line(self.gh, cfg.cfg, "app", 100057, NOW)
        self.assertEqual((found["ref"], found["issue"]), ("ACME-7", 100057))
        self.assertIsNone(trackers.trusted_line(self.gh, cfg.cfg, "app", 57, NOW), "GitHub's number is no ticket's any more")


class Narrowed(unittest.TestCase):
    """The lead's narrowing of a ticket holds for it after the move (agentlib/effectivescope.py, which reads through `matching`)."""

    def resolve(self, gh, issue, *comments):
        with mock.patch.object(effectivescope.runtime, "ledger_comments", return_value=list(comments)):
            return effectivescope.resolve(gh, tes.CFG, {**tes.INPUTS, "issue": issue})

    def client(self, away=()):
        lives = registry(app="forge", **{tes.CFG.control_repo: "github"})
        real = tes.GitHub()
        return homes.ByHome(real, There(real, {"app": (7,)}, away), lives, tes.CFG.org)

    def test_a_narrowing_from_before_the_move(self):
        before = self.resolve(tes.GitHub(), 7, tes.decision())
        after = self.resolve(self.client(), 100007, tes.decision())
        self.assertEqual((after.why, after.done_when), (before.why, before.done_when))
        self.assertEqual(after.done_when, "Exact path matches pass")

    def test_the_newest_of_both_numbers_counts(self):
        later = tes.decision(at="2026-12-03T20:59:00Z")
        later["body"] = later["body"].replace("app#7", "app#100007").replace("Exact path matches pass", "Only the lookup")
        self.assertEqual(self.resolve(self.client(), 100007, tes.decision(), later).done_when, "Only the lookup")

    def test_unreadable_origins_are_never_no_narrowing(self):
        with self.assertRaises(GitHubError):
            self.resolve(self.client(away=("app",)), 100007, tes.decision())


if __name__ == "__main__":
    unittest.main()
