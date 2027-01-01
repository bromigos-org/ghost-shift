"""Assignment as a start signal (docs/plane.md, "Ghosts in Plane";
docs/linear.md, "Delegating an issue to the ghosts"): business.yml's
`tickets.plane.ghosts`, ghosts.yml's `work_roles`, what the planner takes
from an assignment and from whom, the ghost a person named running the work,
the assignee updates on pickup and when the item comes back, act.py's
ledger line, the fetch step's request, and a ghost's proposal going to
Plane's intake as that ghost.

The broker's side is tested in broker/tests/test_assignment.py."""

import json
import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, FakeGitHub

import act
import test_plane as tp
import tickets_tick
from agentlib import config, ghosts, markers, planetickets, planner, trackeritems, trackers
from agentlib.github import ACTIONS_BOT

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = ghosts.load(ROOT).ghosts
FANDROID, SHARED, VECTOR, CHIMERA = ("99999999-9999-4999-8999-99999999999" + c for c in "abcd")
GHOSTS = """    ghosts:
      ghosts: bot_ghosts_acme@bots.invalid
      builder: bot_ghost_fandroid_acme@bots.invalid
      vector: bot_ghost_vector_acme@bots.invalid
      triage: bot_ghost_chimera_acme@bots.invalid
"""
ACCOUNTS = {"ghosts": SHARED, "builder": FANDROID, "vector": VECTOR, "triage": CHIMERA}


def registry(text: str = "") -> ghosts.Registry:
    """The public index with ghosts.yml's defaults (or `text`): the same in
    any business's copy."""
    return ghosts.Registry({"identity_version": "a" * 40, "ghosts": INDEX}, config.parse_ghosts(text, INDEX))


def cfg(extra: str = ""):
    return tp.cfg(tp.PLANE.replace("    per_tick: 2\n", "    per_tick: 2\n" + GHOSTS + extra))


def assigned(ghost="builder", by=tp.MEMBER, role=20, bot=False, at=None, **changes) -> dict:
    """An item assigned to a ghost's account, without the ready label."""
    member = {"builder": FANDROID, "ghosts": SHARED, "vector": VECTOR, "triage": CHIMERA}[ghost]
    base = tp.item(labels=["repo:app"], ready_by=None, assignees=[{"id": member, "ghost": ghost, "bot": True}],
                   assigned_by={"id": by, "name": "nick" if by == tp.MEMBER else "someone", "role": role, "bot": bot, "at": at or fx.ago(minutes=5),
                                "ghost": ghost})
    base.update(changes)
    return base


def document(*items) -> dict:
    """What a broker that takes assignment answers."""
    return dict(tp.document(*items), accounts=ACCOUNTS, assignment=True)


class Config(unittest.TestCase):
    def test_the_accounts_by_roster_id(self):
        plane = cfg().plane
        self.assertEqual(plane.ghosts["builder"], "bot_ghost_fandroid_acme@bots.invalid")
        self.assertEqual((plane.proposals, tp.cfg().plane.ghosts), ("items", {}), "the defaults")
        self.assertEqual(cfg("    proposals: intake\n").plane.proposals, "intake")

    def test_checked_at_load(self):
        roster = set(INDEX)
        config.parse(fx.BUSINESS + cfg_text(), roster=roster)
        for name, text in {
            "a ghost that is not on the roster": cfg_text().replace("builder:", "nobody_here:"),
            "one account for two ghosts": cfg_text().replace("bot_ghost_vector_acme", "bot_ghost_fandroid_acme"),
            "an address out of shape": cfg_text().replace("bot_ghost_vector_acme@bots.invalid", "vector"),
            "a callsign with capitals": cfg_text().replace("builder:", "Builder · Max:"),
            "another place for proposals": cfg_text() + "    proposals: inbox\n",
        }.items():
            with self.assertRaises(config.ConfigError, msg=name):
                config.parse(fx.BUSINESS + text, roster=roster)
        with self.assertRaises(config.ConfigError, msg="Linear has no ghost accounts: the app is the one identity"):
            config.parse(fx.BUSINESS + "\ntickets:\n  linear:\n    workspace: acme\n    teams:\n      ENG: {}\n    ghosts:\n      ghosts: x@bots.invalid\n")

    def test_load_reads_the_roster_beside_business_yml(self):
        self.assertEqual(config.roster_ids(ROOT), set(INDEX))
        self.assertIsNone(config.roster_ids(os.path.join(ROOT, "no-such-directory")))

    def test_work_roles(self):
        reg = registry()
        self.assertEqual(reg.settings.work_roles, tuple(dict.fromkeys([*config.GHOST_WORK_ROLES, *config.GHOST_KIND_ROLES.values()])),
                         "a role a ticket's need maps to writes code too")
        self.assertTrue(reg.works("writer"), "Writer · Paige writes the docs' pull requests")
        self.assertTrue(reg.works("builder"))
        self.assertFalse(reg.works("vector"), "VECTOR runs the shift")
        self.assertFalse(reg.works("triage"), "a triage ghost writes no code")
        self.assertFalse(reg.works("nobody"))
        widened = registry("work_roles: [coder, triage]\nkind_roles:\n  docs: scribe\n")
        self.assertEqual(widened.settings.work_roles[:3], ("coder", "triage", "scribe"), "a role the lead's kinds map to writes code too")
        self.assertTrue(widened.works("triage"))
        for bad in ("work_roles: []\n", "work_roles: [lead]\n", "work_roles: coder\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse_ghosts(bad, INDEX)


def cfg_text() -> str:
    return tp.PLANE.replace("    per_tick: 2\n", "    per_tick: 2\n" + GHOSTS)


class Ledger(unittest.TestCase):
    def test_the_line_keeps_who_handed_it_over_and_the_ghost(self):
        ghost = {"id": "builder", "assigned_by": "pin"}
        body = planetickets.comment("app", 12, tp.uid(7), tp.PROJECT, "ACME-7", 1001, tp.MEMBER, ghost)
        self.assertIn(f"run=1001 by={tp.MEMBER} ghost=builder ghostby=pin -->", body.split("\n")[0])
        (line,) = planetickets.lines([fx.comment(body, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((line["by"], line["ghost"]), (tp.MEMBER, ghost))
        (old,) = planetickets.lines([fx.comment(planetickets.comment("app", 12, tp.uid(7), tp.PROJECT, "ACME-7", 1001), user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((old["by"], old["ghost"]), ("", None), "a line from before reads as it did")
        with self.assertRaises(ValueError):
            planetickets.marker("app", 12, tp.uid(7), tp.PROJECT, "ACME-7", 1, "nick")
        with self.assertRaises(ValueError):
            planetickets.marker("app", 12, tp.uid(7), tp.PROJECT, "ACME-7", 1, "", {"id": "builder", "assigned_by": "luck"})

    def test_what_the_broker_sent_is_checked(self):
        (one,), _ = planetickets.parse_items(document(assigned()), cfg().plane)
        self.assertEqual(one["assignees"], [{"id": FANDROID, "ghost": "builder", "bot": True}])
        self.assertEqual((one["assigned_by"]["ghost"], one["assigned_by"]["bot"]), ("builder", False))
        (bad,), _ = planetickets.parse_items(document(assigned(assigned_by={"id": tp.MEMBER, "role": 20, "ghost": "<b>"})), cfg().plane)
        self.assertIsNone(bad["assigned_by"])
        (older,), _ = planetickets.parse_items(document(tp.item()), cfg().plane)
        self.assertEqual((older["assignees"], older["assigned_by"], older["ready_by"]["bot"]), ([], None, False), "a broker from before")
        self.assertIsNone(older["state_by"], "a broker from before says nothing of who moved its state")
        moved = dict(tp.item(), state_by={"id": tp.MEMBER, "name": "Alice", "role": 20, "bot": False, "at": "2026-11-27T19:00:00Z"})
        (one,), _ = planetickets.parse_items(document(moved), cfg().plane)
        self.assertEqual(one["state_by"], {"id": tp.MEMBER, "name": "Alice", "role": 20, "bot": False, "at": "2026-11-27T19:00:00Z"})
        (bad,), _ = planetickets.parse_items(document(dict(tp.item(), state_by={"id": "not-an-id", "role": 20})), cfg().plane)
        self.assertIsNone(bad["state_by"], "out of shape: nothing")


class Base(tp.Base):
    def setUp(self):
        super().setUp()
        self.cfg = cfg()
        self.reg = registry()

    def plan(self, *items, doc=None, cfg_=None):
        plane = doc if doc is not None else (document(*items) if items else None)
        return planner.build_plan(cfg_ or self.cfg, self.gh, NOW, 2, (), plane=plane, ghosts=self.reg)


class Takes(Base):
    def test_assigned_to_a_named_ghost_by_a_member_that_ghost_runs_it(self):
        p = self.plan(assigned())
        (action,) = self.filed(p)
        self.assertEqual((action["ghost"], action["callsign"], action["assignee"], action["how"], action["by_id"]),
                         ({"id": "builder", "roster": "public", "assigned_by": "pin", "identity_version": "a" * 40}, "Builder · Max", FANDROID, "assignment",
                          tp.MEMBER))

    def test_assigned_to_the_shared_account_the_wheel_picks(self):
        (action,) = self.filed(self.plan(assigned("ghosts")))
        self.assertIn(action["ghost"]["assigned_by"], ("role", "registry", "rotation"))
        self.assertTrue(self.reg.works(action["ghost"]["id"]), "a ghost that writes code")
        self.assertEqual(action["assignee"], FANDROID if action["ghost"]["id"] == "builder" else SHARED,
                         "its own account, else the shared one")
        (none,) = self.filed(self.plan(doc=dict(document(assigned("ghosts")), accounts={})))
        self.assertEqual(none["assignee"], "", "no account resolved: no change")

    def test_a_bots_or_an_integrations_assignment_never_counts_and_is_not_said(self):
        p = self.plan(assigned(by=FANDROID, role=15, bot=True))
        self.assertEqual((self.filed(p), p["plane_updates"]), ([], []))
        self.assertIn("bot account", p["plane_notes"][0]["why"])

    def test_a_guests_assignment_is_refused_on_the_item(self):
        p = self.plan(assigned(by=tp.GUEST, role=5))
        self.assertEqual(self.filed(p), [])
        (update,) = p["plane_updates"]
        self.assertTrue(update["key"].startswith("refused/assigned-by-guest/"))

    def test_who_assigned_it_cannot_be_told_yet_waits(self):
        p = self.plan(assigned(assigned_by=None))
        self.assertEqual((self.filed(p), p["plane_updates"]), ([], []))
        self.assertIn("cannot be told yet", p["plane_notes"][0]["why"])

    def test_vector_or_a_ghost_that_writes_no_code_never_starts(self):
        for ghost in ("vector", "triage"):
            p = self.plan(assigned(ghost))
            self.assertEqual((self.filed(p), p["plane_updates"]), ([], []), ghost)
            self.assertIn("never starts a work run", p["plane_notes"][0]["why"])

    def test_the_label_path_keeps_working_and_a_persons_assignment_names_the_ghost(self):
        (plain,) = self.filed(self.plan(tp.item()))
        self.assertEqual((plain["how"], plain["by_id"]), ("label", tp.MEMBER))
        self.assertNotEqual(plain["ghost"]["assigned_by"], "pin")
        both = tp.item(assignees=[{"id": FANDROID, "ghost": "builder", "bot": True}],
                       assigned_by={"id": tp.MEMBER, "name": "nick", "role": 20, "bot": False, "at": fx.ago(minutes=5), "ghost": "builder"})
        (named,) = self.filed(self.plan(both))
        self.assertEqual((named["how"], named["ghost"]["id"], named["ghost"]["assigned_by"]), ("label", "builder", "pin"))
        # The engine's own reassignment (a bot's) names nothing.
        engine = dict(both, assigned_by=dict(both["assigned_by"], id=SHARED, bot=True))
        (wheel,) = self.filed(self.plan(engine))
        self.assertNotEqual(wheel["ghost"]["assigned_by"], "pin")

    def test_a_bots_ready_label_never_counts(self):
        p = self.plan(tp.item(ready_by={"id": SHARED, "name": "ghosts", "role": 15, "bot": True, "at": fx.ago(minutes=5)}))
        self.assertEqual((self.filed(p), p["plane_updates"]), ([], []))

    def test_a_closed_issue_is_taken_again_only_if_assigned_again_after(self):
        self.ledger(tp.ledger_line())
        self.gh.items["app"] = []
        closed = {"number": 501, "state": "closed", "closed_at": fx.ago(minutes=30), "labels": [], "body": ""}
        with mock.patch.object(self.gh, "issue", lambda owner, name, number: closed):
            self.assertEqual(self.filed(self.plan(assigned(at=fx.ago(hours=1)))), [])
            self.assertEqual(len(self.filed(self.plan(assigned(at=fx.ago(minutes=10))))), 1)

    def test_the_ghost_on_the_line_wears_the_work(self):
        """The next tick's dispatch: the ghost the item was told is the one
        on the start line, whatever the wheel would say now."""
        ghost = {"id": "builder", "assigned_by": "pin"}
        self.ledger(fx.comment(planetickets.comment("app", 501, tp.uid(7), tp.PROJECT, "ACME-7", fx.TICK_RUN, tp.MEMBER, ghost), user=ACTIONS_BOT,
                               at=fx.ago(hours=2)))
        self.mirror()
        (work,) = [a for a in self.plan()["actions"] if a["type"] == "work"]
        self.assertEqual((work["ghost"]["id"], work["ghost"]["assigned_by"]), ("builder", "pin"))


class FollowsBack(Base):
    def line(self):
        return fx.comment(planetickets.comment("app", 501, tp.uid(7), tp.PROJECT, "ACME-7", fx.TICK_RUN, tp.MEMBER, {"id": "builder", "assigned_by": "pin"}),
                          user=ACTIONS_BOT, at=fx.ago(hours=2))

    def test_picked_names_the_ghost_and_sets_its_account(self):
        self.ledger(self.line())
        self.mirror()
        (update,) = self.plan(doc=document())["plane_updates"]
        self.assertTrue(update["text"].startswith("Builder · Max picked this up"))
        self.assertEqual(update["assignee"], FANDROID)

    def test_stuck_or_blocked_goes_back_to_whoever_handed_it_over(self):
        self.ledger(self.line())
        self.mirror(labels=("agent-filed", "agent-plane", "agent-blocked"))
        self.gh.comment_map[("app", 501)] = [fx.comment("The agent stopped.\n\nNeeds a person: the task is not possible as asked.")]
        (update,) = self.plan(doc=document())["plane_updates"]
        self.assertEqual((update["key"], update["assignee"]), ("needs/app/501/0", tp.MEMBER))
        self.assertIn("needs a person", update["text"])
        self.assertIn("assigned back to the person who handed it", update["text"])

    def test_merged_keeps_the_ghost_closed_hands_it_back(self):
        self.ledger(self.line())
        self.gh.closed_pull_map["app"] = [dict(fx.pull(13, 501), state="closed", merged_at=fx.ago(minutes=5))]
        (merged,) = self.plan(doc=document())["plane_updates"]
        self.assertEqual((merged["key"], merged["state"]), ("merged/app/13", ""))  # shipping, not done
        self.assertNotIn("assignee", merged)
        self.gh.closed_pull_map["app"] = [dict(fx.pull(13, 501), state="closed", merged_at=None)]
        (closed,) = self.plan(doc=document())["plane_updates"]
        self.assertEqual((closed["key"], closed["assignee"]), ("closed/app/501", tp.MEMBER))

    def test_a_line_from_before_changes_no_assignee(self):
        self.ledger(tp.ledger_line())
        self.mirror(labels=("agent-filed", "agent-plane", "agent-stuck"))
        (update,) = self.plan(doc=document())["plane_updates"]
        self.assertNotIn("assignee", update)

    def test_a_broker_from_before_assignment_is_sent_no_assignee(self):
        self.ledger(self.line())
        self.mirror(labels=("agent-filed", "agent-plane", "agent-stuck"))
        for doc in (None, tp.document()):
            (update,) = self.plan(doc=doc)["plane_updates"]
            self.assertNotIn("assignee", update, doc)
            self.assertNotIn("assigned back", update["text"])


class Identity(Base):
    """Per-ghost identity on tracker writes: each update says which ghost
    writes it, from the tick's ledgers (the item's line, else the session's
    first start line), never from a run; only to a broker that takes it."""

    def line(self, ghost=None):
        return fx.comment(planetickets.comment("app", 501, tp.uid(7), tp.PROJECT, "ACME-7", fx.TICK_RUN, tp.MEMBER, ghost), user=ACTIONS_BOT,
                          at=fx.ago(hours=2))

    def test_the_items_ghost_writes_its_updates(self):
        self.ledger(self.line({"id": "builder", "assigned_by": "pin"}))
        self.mirror()
        (update,) = self.plan(doc=document())["plane_updates"]
        self.assertEqual(update["as"], "builder")
        self.gh.closed_pull_map["app"] = [dict(fx.pull(13, 501), state="closed", merged_at=fx.ago(minutes=5))]
        self.gh.items["app"] = []
        (merged,) = self.plan(doc=document())["plane_updates"]
        self.assertEqual((merged["key"], merged["as"]), ("merged/app/13", "builder"))

    def test_a_line_from_before_the_field_uses_the_sessions_ghost(self):
        self.ledger(self.line())
        self.mirror()
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 501, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN,
                                                         ghost={"id": "tester", "assigned_by": "rotation"}), user=ACTIONS_BOT, at=fx.ago(hours=1)))
        (update,) = self.plan(doc=document())["plane_updates"]
        self.assertEqual(update["as"], "tester")

    def test_nothing_says_who_to_a_broker_from_before_or_for_a_refusal(self):
        self.ledger(self.line({"id": "builder", "assigned_by": "pin"}))
        self.mirror()
        (update,) = self.plan(doc=tp.document())["plane_updates"]
        self.assertNotIn("as", update)
        (refusal,) = self.plan(tp.item(n=8, labels=["ghost-ready"]), doc=document(tp.item(n=8, labels=["ghost-ready"])))["plane_updates"][-1:]
        self.assertTrue(refusal["key"].startswith("refused/"))
        self.assertNotIn("as", refusal)

    def test_the_pickup_is_written_by_the_ghost_doing_it(self):
        (action,) = self.filed(self.plan(assigned()))
        self.assertEqual(action["writer"], "builder")
        (older,) = self.filed(self.plan(doc=tp.document(tp.item())))
        self.assertEqual(older["writer"], "")


class Files(tp.Files):
    def test_the_line_and_the_pickup_carry_the_ghost_and_who_handed_it_over(self):
        ghost = {"id": "builder", "roster": "public", "assigned_by": "pin", "identity_version": "a" * 40}
        self.actor.run({"actions": [self.action(by_id=tp.MEMBER, ghost=ghost, callsign="Builder · Max", how="assignment", assignee=FANDROID)]})
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.gh.did("comment")]
        (line,) = planetickets.lines(comments, ACTIONS_BOT)
        self.assertEqual((line["by"], line["ghost"]), (tp.MEMBER, {"id": "builder", "assigned_by": "pin"}))
        (update,) = self.actor.plane_updates
        self.assertEqual(update["assignee"], FANDROID)
        self.assertTrue(update["text"].startswith("Builder · Max picked this up"))
        self.assertIn("Assigned to Builder · Max by nick.", update["text"])
        self.assertNotIn("as", update, "no writer in the action: none in the update")
        self.actor.plane_updates.clear()
        self.gh.log.clear()
        self.actor.run({"actions": [self.action(issue=31, by_id=tp.MEMBER, ghost=ghost, callsign="Builder · Max", how="assignment", writer="builder")]})
        self.assertEqual(self.actor.plane_updates[0]["as"], "builder")


class Fetch(unittest.TestCase):
    def test_the_request_names_the_accounts_and_those_that_start_work(self):
        settings = cfg().plane
        with mock.patch.object(tickets_tick.ghosts_mod, "load", lambda root=None: registry()):
            body = tickets_tick.items_request(cfg(), trackers.PLANE, settings)
        self.assertEqual(body["accounts"], settings.ghosts)
        self.assertEqual(body["start"], ["builder", "ghosts"], "never VECTOR, never a ghost that writes no code")
        self.assertNotIn("intake", body)
        with mock.patch.object(tickets_tick.ghosts_mod, "load", lambda root=None: registry()):
            self.assertTrue(tickets_tick.items_request(cfg("    proposals: intake\n"), trackers.PLANE, cfg("    proposals: intake\n").plane)["intake"])
        self.assertEqual(tickets_tick.items_request(tp.cfg(), trackers.PLANE, tp.cfg().plane), {"projects": ["ACME", "OPS"], "label": "ghost-ready"})

    def test_without_the_roster_only_the_shared_account_starts_work(self):
        def broken(root=None):
            raise ghosts.RegistryError("x")
        with mock.patch.object(tickets_tick.ghosts_mod, "load", broken):
            self.assertEqual(tickets_tick.items_request(cfg(), trackers.PLANE, cfg().plane)["start"], ["ghosts"])

    def test_a_broker_from_before_assignment_is_asked_again_with_the_label_only(self):
        steps = tp.Steps("test_fetch_asks_for_the_configured_projects_and_leaves_the_file")
        steps.setUp()
        self.addCleanup(steps.doCleanups)
        steps.broker.queue(400, {"error": "bad request"})
        steps.broker.queue(200, tp.document(tp.item()))
        with mock.patch.object(tickets_tick.ghosts_mod, "load", lambda root=None: registry()):
            printed = steps.run_step("fetch", steps.file, business=cfg())
        self.assertIn("1 ready Plane item(s)", printed)
        first, second = [json.loads(seen["body"]) for seen in steps.broker.seen]
        self.assertIn("accounts", first)
        self.assertEqual(second, {"projects": ["ACME", "OPS"], "label": "ghost-ready"})

    def test_the_count_says_what_waits_for_planes_activity_log(self):
        # Two items the broker cannot tell yet (changed a moment ago) never count as handed over.
        steps = tp.Steps("test_fetch_asks_for_the_configured_projects_and_leaves_the_file")
        steps.setUp()
        self.addCleanup(steps.doCleanups)
        waiting = dict(tp.item(), assigned_by=None, waiting=True)
        steps.broker.queue(200, tp.document(tp.item(), dict(waiting, id="77777777-7777-4777-8777-000000000071"),
                                            dict(waiting, id="77777777-7777-4777-8777-000000000072")))
        with mock.patch.object(tickets_tick.ghosts_mod, "load", lambda root=None: registry()):
            printed = steps.run_step("fetch", steps.file, business=cfg())
        self.assertIn("1 ready Plane item(s) handed over, 2 waiting for Plane's activity log", printed)

    def test_the_report_step_passes_the_assignee(self):
        update = planetickets.update(tp.uid(7), tp.PROJECT, "picked/app/501", "x", assignee=FANDROID)
        self.assertEqual(tickets_tick._updates([update]), [update])
        self.assertNotIn("assignee", planetickets.update(tp.uid(7), tp.PROJECT, "picked/app/501", "x"))


class Proposals(unittest.TestCase):
    def setUp(self):
        import test_ghost_tickets as gt
        self.gt = gt
        gt.Planning.setUp(self)

    def plan(self, business, doc=None):
        reg = registry()
        return planner.build_plan(config.parse(business), self.gh, NOW, 2, (), ghosts=reg, plane=doc)

    def test_with_proposals_intake_a_ghosts_ticket_goes_to_the_intake_as_that_ghost(self):
        gt = self.gt
        self.gh.state_issue("Reviews", 4, [gt.request_line(gt.items(gt.proposal()))])
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN,
                                                         ghost={"id": "builder", "assigned_by": "rotation"}), user=ACTIONS_BOT, at=fx.ago(hours=1)))
        business = gt.TRACKER_BUSINESS + "    proposals: intake\n"
        new = {"schema": 1, "workspace": "acme", "assignment": True, "projects": []}
        (found,) = [a for a in self.plan(business, new)["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual((found["outcome"], found["tracked"]["intake"]), ("propose", True))
        (older,) = [a for a in self.plan(business)["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertNotIn("intake", older["tracked"], "a broker from before it: an item, as before")
        self.assertNotIn("ghost", older["tracked"])
        (item,) = [a for a in self.plan(gt.TRACKER_BUSINESS, new)["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual((item["tracked"].get("intake"), item["tracked"]["ghost"]), (None, "builder"), "an item, made as the ghost")
        self.assertEqual((found["tracked"]["ghost"], found["who"]["ghost"]), ("builder", "builder"), "the ghost on the session it came from")
        (plain,) = [a for a in self.plan(gt.TRACKER_BUSINESS)["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertNotIn("intake", plain["tracked"], "items, the default")

    def test_a_proposal_pending_in_the_intake_is_a_duplicate(self):
        gt = self.gt
        self.gh.state_issue("Reviews", 4, [gt.request_line(gt.items(gt.proposal()))])
        doc = {"schema": 1, "workspace": "acme", "projects": [{"identifier": "OPS", "id": tp.PROJECT, "label": True, "items": [], "more": 0,
                                                              "intake": ["The parser drops the last line of a file"]}]}
        doc["assignment"] = True
        (found,) = [a for a in self.plan(gt.TRACKER_BUSINESS + "    proposals: intake\n", doc)["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual((found["outcome"], found["rule"]), ("never", "duplicate"))

    def test_an_intake_item_keeps_the_ghost_in_the_ledger(self):
        made = trackeritems.item("ghost/9100/author/1", "ACME", "Add a test", "Why.", intake=True, ghost="builder")
        self.assertEqual((made["intake"], made["ghost"]), (True, "builder"))
        (line,) = trackeritems.lines([fx.comment(trackeritems.comment("plane", "ghost", 1001, made, "x"), user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(line["item"], made)
        rich = trackeritems.item("ghost/9100/author/2", "ACME", "Add a test", "Why.", fields={"estimate": "S"}, intake=True, ghost="builder")
        (line,) = trackeritems.lines([fx.comment(trackeritems.comment("plane", "ghost", 1001, rich, "x"), user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(line["item"], rich, "a line with fields reads back too")
        plain = trackeritems.item("ghost/9100/author/1", "ACME", "Add a test", "Why.")
        self.assertNotIn("intake", plain)
        self.assertIsNone(trackeritems.item("ghost/9100/author/1", "ACME", "Add a test", "Why.", ghost="Builder · Max"))


if __name__ == "__main__":
    unittest.main()
