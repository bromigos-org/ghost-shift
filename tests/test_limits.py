"""The fleet's limits, each kept only while it earns its place (policy.yml,
business.yml; docs/lead.md, "The limits on self-starts"): self-starts follow the
work slots, the merge-share guard slows them and never stops them, no ticket
is dropped for a count, one that was is decided once more, a reserved path
still asks, and fix rounds go on only while the findings shrink."""

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, BOT, NOW
from test_ghost_tickets import POLICY, Planning, ghost_line, items, proposal, request_line

from agentlib import config, ghosttickets, leadtickets, mergeshare, planner, policy as policies, reviewcap, storesources
from agentlib.markers import ReviewEntry

RULES = {"floor_pct": 10, "days": 3, "lag_hours": 6, "min_starts": 30}
T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def runs(count, hours, issue=1, kind="start"):
    return [{"repo": "app", "issue": issue, "kind": kind, "at": T0 - timedelta(hours=hours)} for _ in range(count)]


class MergeShare(unittest.TestCase):
    def test_under_the_floor_it_slows_in_proportion_and_never_stops(self):
        share = mergeshare.measure(runs(100, 10), runs(5, 1), set(), T0, RULES)
        self.assertEqual((share.starts, share.merges, share.low, share.own), (100, 5, True, False))
        self.assertEqual(mergeshare.slots(24, share), 12, "half the floor, half the slots")
        none = mergeshare.measure(runs(100, 10), [], set(), T0, RULES)
        self.assertEqual(mergeshare.slots(24, none), 1, "never none: there is always work to measure by")
        self.assertEqual(mergeshare.slots(0, none), 0, "and never a slot that is not there")

    def test_it_lets_go_by_itself(self):
        self.assertFalse(mergeshare.measure(runs(100, 10), runs(10, 1), set(), T0, RULES).low, "at the floor")
        self.assertFalse(mergeshare.measure(runs(100, 100), [], set(), T0, RULES).low, "the bad days have slid out of the window")
        few = mergeshare.measure(runs(29, 10), [], set(), T0, RULES)
        self.assertEqual((few.judged, mergeshare.slots(6, few), mergeshare.words(6, few)), (False, 6, ""))

    def test_starts_too_young_to_have_merged_do_not_count(self):
        self.assertEqual(mergeshare.measure(runs(50, 10) + runs(500, 2), runs(5, 1), set(), T0, RULES).starts, 50)

    def test_what_was_taken_back_is_no_start(self):
        self.assertEqual(mergeshare.measure(runs(50, 10) + runs(10, 10, kind="cancel") + runs(5, 10, kind="refund"), [], set(), T0, RULES).starts, 35)

    def test_the_systems_own_tickets_once_they_are_enough(self):
        own = mergeshare.measure(runs(100, 10) + runs(30, 10, issue=2), runs(50, 1), {("app", 2)}, T0, RULES)
        self.assertEqual((own.own, own.starts, own.merges, own.low), (True, 30, 0, True))
        self.assertIn("the system's own tickets ended in a merge (0%), under the floor of 10%", mergeshare.words(24, own))
        self.assertIn("1 work slots instead of 24", mergeshare.words(24, own))


class Values(unittest.TestCase):
    def test_the_words_none_and_slots(self):
        found = policies.parse(POLICY + "limits:\n  starts_per_day: none\n  open_at_once: slots\n  slots_share_pct: 50\nghost_filed:\n  per_day: none\n")
        self.assertEqual((found.starts_per_day, found.ghost_limit("per_day")), (policies.NO_LIMIT, policies.NO_LIMIT))
        self.assertEqual((found.open_follows_slots, found.slots_share_pct), (True, 50))
        for bad in ("limits:\n  starts_per_day: slots\n", "limits:\n  slots_share_pct: none\n", "limits:\n  open_at_once: all\n", "split:\n  max_children: none\n",
                    "merge_share:\n  floor_pct: 10\n"):
            with self.assertRaises(policies.PolicyError, msg=bad):
                policies.parse(POLICY + bad)

    def test_the_leads_readings_a_day_may_be_none(self):
        for section in ("keep", "unstick"):
            found = getattr(policies.parse(POLICY + f"{section}:\n  enabled: true\n  per_day: none\n"), section)
            self.assertEqual(found.per_day, policies.NO_LIMIT)
            with self.assertRaises(policies.PolicyError, msg="how many one tick can hold is a number"):
                policies.parse(POLICY + f"{section}:\n  enabled: true\n  per_tick: none\n")
        self.assertEqual((policies.said(policies.NO_LIMIT), policies.said(8)), ("no limit", "8"))

    def test_no_date_is_said_and_never_assumed(self):
        text = POLICY.replace('review_by: "2099-01-01"', "review_by: none")
        self.assertIsNone(policies.parse(text).review_by)
        self.assertFalse(policies.parse(text).expired(NOW.date()))
        self.assertTrue(policies.parse(text).expired(None), "a day that is not known counts as past")
        with self.assertRaises(policies.PolicyError):
            policies.parse(text.replace("  review_by: none\n", ""))

    def test_slots_with_no_count_of_them_start_nothing(self):
        own = policies.parse(POLICY + "limits:\n  open_at_once: slots\n  per_repo_at_once: none\n  starts_per_day: none\n")
        request = ghosttickets.as_request(items(proposal(paths=["src/parser.py"]))[0], "ghost/1/author/1", ("app", 7), "acme", fx.ago(minutes=1))
        counters = dict(autostart=True, today=NOW.date(), repo_in_scope=True, repo_has_checks=True, repo_private=True)
        self.assertEqual(policies.check(request, fx.cfg(), own, policies.Counters(**counters)), ("propose", "limit.open_at_once"))
        self.assertEqual(policies.check(request, fx.cfg(), own, policies.Counters(open=1, open_limit=2, **counters))[0], "start")
        self.assertEqual(policies.check(request, fx.cfg(), own, policies.Counters(open=2, open_limit=2, **counters))[1], "limit.open_at_once")


class ReservedPaths(unittest.TestCase):
    """What people decide asks by its path, whether or not business.yml lists it as high-risk."""
    LISTED = SimpleNamespace(high_risk=lambda path: "auth" in path or "session" in path)
    UNLISTED = SimpleNamespace(high_risk=lambda path: False)

    def test_a_reserved_path_asks_even_where_the_business_lists_none(self):
        for path in ("src/payments/charge.py", "app/billing/plan.ts", "lib/stripe_client.py", "src/secrets.py", "deploy/vault-config.yml", "helm/x/policies/a.yml",
                     "infra/iam/roles.tf", "infra/iam.tf", "helm/app/templates/rbac.yaml", "ansible/roles/vault/tasks/main.yml", "app/permissions/table.py", "db/migrations/001.py",
                     "db/schema.sql", "firestore.rules", ".github/workflows/ci.yml", ".github/CODEOWNERS", "CODEOWNERS", "LICENSE", "config/credentials.py", "net/acl.json",
                     "ansible/group_vars/passwords.yml", "deploy/id_rsa", "src/server.key", "deploy/.env.prod", "infra/network.tf", "deploy/main.tf.json", "env/prod.tfvars",
                     "src/access_policy.py"):
            self.assertTrue(policies.ask_path(self.UNLISTED, path), path)
        for path in ("src/oracle.py", "src/controller.py", "src/parser.py"):
            self.assertFalse(policies.ask_path(self.UNLISTED, path), path)

    def test_a_listed_path_asks_as_before(self):
        self.assertTrue(policies.ask_path(self.LISTED, "src/auth/login.py"))
        self.assertTrue(policies.ask_glob(self.LISTED, "sessions/*.py"))
        self.assertFalse(policies.ask_path(self.LISTED, "src/parser.py"))

    def test_the_run_is_held_to_the_same_paths(self):
        scope = {"paths": ("**",), "max_changed_lines": 400}
        self.assertEqual(leadtickets.scope_refusal(scope, self.UNLISTED, ["src/parser.py"], 10), "")
        for path in ("src/payments/charge.py", "config/credentials.py"):
            self.assertIn("may never change alone", leadtickets.scope_refusal(scope, self.UNLISTED, [path], 10))
        self.assertIn("may never change alone", leadtickets.scope_refusal(scope, self.LISTED, ["src/auth/login.py"], 10))


class NothingIsDropped(unittest.TestCase):
    setUp, plan, reviews, filed = Planning.setUp, Planning.plan, Planning.reviews, Planning.filed

    def ten(self):
        return [ghost_line(f"ghost/{n}/author/1", issue=60 + n, origin=("app", 100 + n), title=f"Unrelated earlier {n} words") for n in range(10)]

    def writable(self, plan):
        """Act writes each decision as a ledger line, and the next tick reads it back: a rule it could not write would come again for ever."""
        for a in self.filed(plan):
            block = {"kind": "fix", "max_changed_lines": 30, "paths": [], "size": 30, "title": a["item"]["title"], "source": "author", "ghost": "", "role": "",
                     "session": "", "where": a["where"]}
            text = ghosttickets.comment(a["key"], a["repo"], 0, a["outcome"], a["rule"], (a["origin"]["repo"], a["origin"]["issue"]), a["depth"], fx.TICK_RUN, block, "x")
            (line,) = ghosttickets.lines([fx.comment(text, user=ACTIONS_BOT)], ACTIONS_BOT)
            self.assertEqual((line["key"], line["rule"]), (a["key"], a["rule"]))

    def test_one_that_waited_too_long_is_a_proposal_before_its_request_is_too_old(self):
        self.reviews(request_line(items(proposal()), run=self.run, at=fx.ago(days=planner.GHOST_WAIT_DAYS, hours=1)))
        fx.RUN_INFOS[self.run]["created_at"] = fx.ago(days=planner.GHOST_WAIT_DAYS, hours=2)
        self.gh.state_issue("Ghost tickets", 9, self.ten())
        plan = self.plan()
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.filed(plan)], [("propose", "ghost.proposed")])
        self.writable(plan)

    def test_past_the_days_count_it_waits_and_is_filed_when_there_is_room(self):
        self.reviews(request_line(items(proposal())))
        self.gh.state_issue("Ghost tickets", 9, self.ten())
        p = self.plan()
        self.assertEqual(self.filed(p), [], "nothing is written down, so a later tick decides it")
        self.assertTrue(any("waits; 10 were filed in 24 hours" in note for note in p["ghost_notes"]), p["ghost_notes"])
        self.gh.state_issue("Ghost tickets", 9, self.ten()[1:])
        self.assertEqual([a["outcome"] for a in self.filed(self.plan())], ["propose"])

    def test_one_refused_for_a_count_is_decided_once_more_for_the_lead(self):
        self.reviews(request_line(items(proposal(paths=["src/parser.py"]))))
        made = f"ghost/{self.run}/author/1"
        refused = ghost_line(made, issue=0, outcome="never", rule="ghost.per_day", title="Parser drops the last line of a file", at=fx.ago(days=3))
        self.gh.state_issue("Ghost tickets", 9, [refused])
        # A ticket that would start by itself today, were it new.
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}
        (found,) = self.filed(planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": policies.parse(POLICY), "autostart": True}))
        self.assertEqual((found["key"], found["outcome"], found["rule"]), (made, "propose", "recovered.ghost.per_day"), "a proposal, never a start")
        self.writable({"actions": [found]})
        again = ghost_line(made, issue=0, outcome="propose", rule="recovered.ghost.per_day", title="Parser drops the last line of a file")
        self.gh.state_issue("Ghost tickets", 9, [refused, again])
        self.assertEqual(self.filed(self.plan()), [], "once")

    def test_a_recovered_ticket_someone_filed_meanwhile_is_no_second_one(self):
        self.gh.add_issue("app", 70, labels=(), user=BOT)
        self.gh.items["app"][-1]["title"] = "Parser drops the last line of a file"
        self.reviews(request_line(items(proposal())))
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(f"ghost/{self.run}/author/1", issue=0, outcome="never", rule="ghost.per_day",
                                                            title="Parser drops the last line of a file", at=fx.ago(days=3))])
        self.assertEqual([a["outcome"] for a in self.filed(self.plan())], ["never"])

    def test_recovery_reads_no_more_runs_than_it_can_file(self):
        lines, refused = [], []
        for n in range(planner.GHOST_PER_TICK + 4):
            title = f"Number{n} alpha{n} beta{n} gamma{n}"
            run = fx.work_run("app", 200 + n)
            lines.append(request_line(items(proposal(title)), issue=200 + n, run=run, at=fx.ago(days=2)))
            refused.append(ghost_line(f"ghost/{run}/author/1", issue=0, outcome="never", rule="ghost.per_day", origin=("app", 200 + n), title=title, at=fx.ago(days=2)))
        self.reviews(*lines)
        self.gh.state_issue("Ghost tickets", 9, refused)
        asked = []
        with mock.patch.object(planner._Planner, "ghost_request_ok", autospec=True, side_effect=lambda me, entry: asked.append(entry["run"]) or True):
            p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, ())
        self.assertEqual((len(self.filed(p)), len(set(asked))), (planner.GHOST_PER_TICK, planner.GHOST_PER_TICK))
        self.assertTrue(any(note.startswith("4 ticket(s) refused for a count earlier wait") for note in p["ghost_notes"]), p["ghost_notes"])

    def test_a_recovered_ticket_is_held_to_what_any_ticket_is(self):
        """Being filed late opens nothing: no public issue for a proposal, no ticket of a kind that is never filed."""
        self.gh.add_repo("open", public=True)
        own = policies.parse(POLICY.replace("start_alone:\n", "start_alone:\n  public_repos: true\n"))
        self.reviews(request_line(items(proposal(repo="open", paths=["src/parser.py"]))))
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(f"ghost/{self.run}/author/1", repo="open", issue=0, outcome="never", rule="ghost.per_day",
                                                            title="Parser drops the last line of a file", at=fx.ago(days=3))])
        plan = planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": own, "autostart": True})
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.filed(plan)], [("never", "repo-public.public.outsider-origin")])
        self.writable(plan)

    def test_a_start_the_lead_made_this_tick_takes_a_place_from_the_ghosts(self):
        """One tick decides both; each could otherwise fill the room by itself."""
        from test_lead_tick import request as asked
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}
        self.reviews(request_line(items(proposal(paths=["src/parser.py"]))))
        own = policies.parse(POLICY + "limits:\n  open_at_once: 1\n  per_repo_at_once: none\n")

        def plan(*requests):
            lead = {"requests": list(requests), "policy": own, "policy_error": "", "autostart": True} if requests else None
            return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), lead=lead, ghost_policy={"policy": own, "autostart": True})
        self.assertEqual([a["outcome"] for a in self.filed(plan())], ["start"], "alone, there is room")
        both = plan(asked())
        self.assertEqual([a["outcome"] for a in both["actions"] if a["type"] == "file_lead_ticket"], ["start"])
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.filed(both)], [("propose", "limit.open_at_once")])

    def test_new_tickets_come_before_recovered_ones(self):
        old, new = fx.work_run("app", 8), self.run
        self.reviews(request_line(items(proposal()), issue=8, run=old, at=fx.ago(days=3)), request_line(items(proposal("A new thing seen today in the parser")), run=new))
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(f"ghost/{old}/author/1", issue=0, outcome="never", rule="ghost.per_day", origin=("app", 8),
                                                            title="Parser drops the last line of a file", at=fx.ago(days=3))])
        self.assertEqual([a["key"] for a in self.filed(self.plan())], [f"ghost/{new}/author/1", f"ghost/{old}/author/1"])

    def test_the_ledger_takes_one_recovery_and_no_other_never_line_is_replaced(self):
        made = "ghost/2000001/author/1"
        def line(rule, outcome, hours, issue=0):
            return ghost_line(made, issue=issue, outcome=outcome, rule=rule, at=fx.ago(hours=hours))
        (kept,) = ghosttickets.lines([line("ghost.per_day", "never", 9), line("recovered.ghost.per_day", "propose", 5), line("recovered.ghost.per_day", "propose", 1, 80)], ACTIONS_BOT)
        self.assertEqual((kept["outcome"], kept["issue"]), ("propose", 0))
        self.assertFalse(ghosttickets.dropped(kept))
        (kept,) = ghosttickets.lines([line("never.money", "never", 9), line("recovered.never.money", "propose", 5)], ACTIONS_BOT)
        self.assertEqual(kept["outcome"], "never", "a refusal for what it is stands")
        (kept,) = ghosttickets.lines([line("ghost.per_day", "never", 9), line("cannot-file", "never", 5)], ACTIONS_BOT)
        self.assertEqual((kept["rule"], ghosttickets.dropped(kept)), ("cannot-file", False), "GitHub refused it: not tried again every tick")
        (kept,) = ghosttickets.lines([line("ghost.per_day", "never", 9), line("start_alone.fix", "start", 5, 80)], ACTIONS_BOT)
        self.assertEqual(kept["outcome"], "never", "recovery never starts one")

    def starting(self, text=POLICY):
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}
        return self.filed(planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": policies.parse(text), "autostart": True}))

    def test_a_recovered_ticket_keeps_the_rule_its_lane_follows_from(self):
        made = f"ghost/{self.run}/author/1"
        self.reviews(request_line(items(proposal(paths=["db/schema.sql"])), run=self.run, at=fx.ago(days=2)))
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(made, issue=0, outcome="never", rule="ghost.per_day", title="Parser drops the last line of a file", at=fx.ago(days=2))])
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.starting()], [("propose", "path-always-ask")])

    def test_two_counts_at_once_do_not_hide_it_either(self):
        """A day's count on starts answers before the paths are looked at."""
        earlier = [ghost_line(f"ghost/1/author/{n}", issue=50 + n, outcome="start", rule="start_alone.fix", title=f"Earlier ticket {n} of app seven") for n in (1, 2, 3)]
        self.gh.state_issue("Ghost tickets", 9, earlier)
        self.reviews(request_line(items(proposal(paths=[".github/workflows/ci.yml"]))))
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.starting(POLICY + "ghost_filed:\n  starts_per_day: 3\n")], [("propose", "path-always-ask")])

    def test_what_a_tick_cannot_file_costs_no_reading_at_github(self):
        lines = []
        for n in range(planner.GHOST_PER_TICK + 5):
            lines.append(request_line(items(proposal(f"Number{n} alpha{n} beta{n} gamma{n}")), issue=400 + n, run=fx.work_run("app", 400 + n)))
        self.reviews(*lines)
        asked = []
        with mock.patch.object(planner._Planner, "ghost_request_ok", autospec=True, side_effect=lambda me, entry: asked.append(entry["run"]) or True):
            p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, ())
        self.assertEqual((len(self.filed(p)), len(set(asked))), (planner.GHOST_PER_TICK, planner.GHOST_PER_TICK))
        self.assertEqual(sum("waits for the next tick" in note for note in p["ghost_notes"]), 5, "each of the rest is named")

    def test_the_depth_of_a_chain_is_always_a_number(self):
        with self.assertRaises(policies.PolicyError):
            policies.parse(POLICY + "ghost_filed:\n  max_depth: none\n")

    def test_a_count_never_hides_what_a_ticket_is(self):
        """The lane follows the rule: a reserved path past a count is still that path's lane, a plain fix is the count's."""
        earlier = [ghost_line(f"ghost/1/author/{n}", issue=50 + n, title=f"Earlier ticket {n} of app seven") for n in (1, 2, 3)]
        self.gh.state_issue("Ghost tickets", 9, earlier)
        self.reviews(request_line(items(proposal(paths=["src/parser.py"]), proposal("Another thing in the CI set-up", paths=[".github/workflows/ci.yml"]))))
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.starting()], [("propose", "ghost.per_origin"), ("propose", "path-always-ask")])

    def test_one_refused_for_a_count_does_not_run_out_while_it_waits_its_turn(self):
        """A request is read for 14 days; one that was refused for a count, for as long as that line is."""
        for days, filed in ((planner.GHOST_REQUEST_DAYS + 3, 1), (planner.LEDGER_WINDOW_DAYS + 1, 0)):
            fx.RUN_INFOS[self.run]["created_at"] = fx.ago(days=days, hours=2)
            self.reviews(request_line(items(proposal()), run=self.run, at=fx.ago(days=days)))
            self.gh.state_issue("Ghost tickets", 9, [ghost_line(f"ghost/{self.run}/author/1", issue=0, outcome="never", rule="ghost.per_day",
                                                                title="Parser drops the last line of a file", at=fx.ago(days=days))])
            fx.RUN_INFOS[self.run]["created_at"] = fx.ago(days=days, hours=2)
            self.assertEqual(len(self.filed(self.plan())), filed, days)
        # Its neighbour in the same request, which was never decided, stays unread at that age: it would start by itself, weeks late.
        days = planner.GHOST_REQUEST_DAYS + 3
        fx.RUN_INFOS[self.run]["created_at"] = fx.ago(days=days, hours=2)
        self.reviews(request_line(items(proposal(), proposal("Another new thing to look at")), run=self.run, at=fx.ago(days=days)))
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(f"ghost/{self.run}/author/1", issue=0, outcome="never", rule="ghost.per_day",
                                                            title="Parser drops the last line of a file", at=fx.ago(days=days))])
        self.assertEqual([a["key"] for a in self.filed(self.plan())], [f"ghost/{self.run}/author/1"])
        # Decided, it leaves nothing to ask GitHub about: the neighbour is not one to file.
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(f"ghost/{self.run}/author/1", issue=0, outcome="propose", rule="recovered.ghost.per_day",
                                                            title="Parser drops the last line of a file", at=fx.ago(hours=1))])
        with mock.patch.object(planner._Planner, "ghost_request_ok", side_effect=AssertionError("a run was read for nothing")):
            self.assertEqual(self.filed(self.plan()), [])
        # A new one that old is not read, as before.
        self.gh.state_issue("Ghost tickets", 9, [])
        self.reviews(request_line(items(proposal()), run=self.run, at=fx.ago(days=planner.GHOST_REQUEST_DAYS + 3)))
        self.assertEqual(self.filed(self.plan()), [])

    def test_new_tickets_never_crowd_out_the_recovered_ones(self):
        lines, refused = [], []
        for n in range(planner.GHOST_PER_TICK + 3):
            title, old = f"Number{n} alpha{n} beta{n} gamma{n}", n < 3
            run = fx.work_run("app", 300 + n)
            lines.append(request_line(items(proposal(title)), issue=300 + n, run=run, at=fx.ago(days=2) if old else fx.ago(minutes=20)))
            if old:
                refused.append(ghost_line(f"ghost/{run}/author/1", issue=0, outcome="never", rule="ghost.per_day", origin=("app", 300 + n), title=title, at=fx.ago(days=2)))
        self.reviews(*lines)
        self.gh.state_issue("Ghost tickets", 9, refused)
        old = [a["origin"]["issue"] < 303 for a in self.filed(self.plan())]
        self.assertEqual((len(old), sum(old)), (planner.GHOST_PER_TICK, planner.GHOST_RECOVERED_PER_TICK))


class SlotsAndTheGuard(unittest.TestCase):
    """The planner's room for self-started tickets."""

    def me(self, text, share=None, slots=24):
        made = policies.parse(text)
        me = SimpleNamespace(cfg=SimpleNamespace(limit=lambda key: {"max_parallel_work": slots}[key]), merge_share=lambda policy: share)
        me.self_start_room = lambda policy: planner._Planner.self_start_room(me, policy)
        return planner._Planner.self_start_limit(me, made)

    def test_the_room_follows_the_work_slots(self):
        text = POLICY + "limits:\n  open_at_once: slots\n  slots_share_pct: "
        self.assertEqual([self.me(text + f"{pct}\n") for pct in (25, 50, 100)], [6, 12, 24])
        self.assertEqual(self.me(text + "100\n", slots=8), 8, "fewer slots, less room")
        self.assertEqual(self.me(text + "1\n"), 1)

    def test_the_guard_takes_its_part_of_it(self):
        low = mergeshare.Share(100, 5, False, 10, 3, True)
        self.assertEqual(self.me(POLICY + "limits:\n  open_at_once: slots\n", low), 12)
        self.assertEqual(self.me(POLICY + "limits:\n  open_at_once: none\n", low), 12, "with no limit at all it still holds")
        self.assertEqual(self.me(POLICY + "limits:\n  open_at_once: 4\n", mergeshare.Share(100, 0, False, 10, 3, True)), 1)

    def test_what_the_owner_asks_for_has_every_slot(self):
        me = SimpleNamespace(cfg=SimpleNamespace(limit=lambda key: 24))
        own = policies.parse(POLICY + "limits:\n  open_at_once: slots\n  slots_share_pct: 25\n")
        self.assertEqual(planner._Planner.asked_start_limit(me, own), 24, "no share of them, no guard")
        self.assertIsNone(planner._Planner.asked_start_limit(me, policies.parse(POLICY)), "a business's own number stays")

    def test_the_ticks_reading_says_so_in_one_sentence(self):
        words = mergeshare.words(24, mergeshare.Share(100, 5, False, 10, 3, True))
        (event,) = storesources.fleet_events("acme", 7, NOW, {"self_starts": words}, "success", None)
        self.assertEqual(event["payload"]["self_starts"], words)
        (event,) = storesources.fleet_events("acme", 7, NOW, {"self_starts": ""}, "success", None)
        self.assertNotIn("self_starts", event["payload"])

    def test_an_older_store_still_gets_the_ticks_numbers(self):
        import session_tick
        (event,) = storesources.fleet_events("acme", 7, NOW, {"self_starts": "x", "fleet": {}}, "success", None)
        older = session_tick.older_store_copy(event, "payload_key_not_allowed:self_starts")
        self.assertNotIn("self_starts", older["payload"])
        self.assertEqual(older["source"]["key"], "wakes/tick/7/fleet", "its key names its tick, so it stays")
        self.assertIn("self_starts", session_tick.PLAN_KEYS)


class WhileFindingsShrink(unittest.TestCase):
    def back(self, count, n, engine="gate", error="", fixed=0):
        return ReviewEntry("app", 7, f"{n:040d}", "request_changes", "medium", error, [f"[new] finding {i}" for i in range(count)] + ["[fixed] x"] * fixed,
                           T0 + timedelta(hours=n), "", n, engine)

    def asked(self, *entries):
        return reviewcap.findings_rounds(list(entries), "app", 7, reviewcap.progress_since(list(entries), "app", 7))[0]

    def test_a_new_low_starts_the_count_again_and_the_same_count_does_not(self):
        self.assertEqual(self.asked(self.back(5, 1), self.back(3, 2)), 1, "fewer findings: the first round of a fresh count")
        self.assertEqual(self.asked(self.back(5, 1), self.back(3, 2), self.back(3, 3)), 2)
        self.assertEqual(self.asked(self.back(5, 1), self.back(5, 2)), 2, "no fewer: counted as before")
        self.assertEqual(self.asked(self.back(3, 1), self.back(6, 2), self.back(4, 3)), 3, "fewer than the last, not a new low")

    def test_it_ends(self):
        # The longest a ticket of five findings can go on: one fresh count for each new low.
        lows = [reviewcap.progress_since([self.back(c, n) for n, c in enumerate(range(5, 5 - k, -1), 1)], "app", 7) for k in range(1, 6)]
        self.assertEqual(len(set(lows)), 5)
        self.assertEqual(self.asked(*[self.back(1, n) for n in range(1, 9)]), 8, "at one finding there is no lower")

    def test_a_point_that_checks_out_is_no_finding(self):
        """The re-review's own word for fixed is `[ok]` (prompts/review-round.md)."""
        first = self.back(2, 1)
        for tag in ("[ok]", "[OK]", "- [ok]", "[pass]", "[fixed]", "[note]", "[follow-up]"):
            second = self.back(1, 2)
            second.reasons.append(f"{tag} the other one is right now")
            self.assertEqual(self.asked(first, second), 1, tag)

    def test_what_says_nothing_about_progress(self):
        self.assertIsNone(reviewcap.progress_since([self.back(5, 1), self.back(0, 2)], "app", 7), "a send-back with no finding")
        self.assertIsNone(reviewcap.progress_since([self.back(5, 1), self.back(1, 2, engine="tests", error="tests")], "app", 7), "red tests")
        self.assertIsNotNone(reviewcap.progress_since([self.back(5, 1), self.back(4, 2, fixed=3)], "app", 7), "findings marked fixed are not counted")
        since = T0 + timedelta(hours=1)
        self.assertEqual(reviewcap.progress_since([self.back(9, 1), self.back(5, 2)], "app", 7, since), since, "only what came after a reset is compared")

    def test_it_is_off_unless_a_business_turns_it_on(self):
        self.assertFalse(fx.cfg().fix_rounds_while_findings_shrink)


if __name__ == "__main__":
    unittest.main()
