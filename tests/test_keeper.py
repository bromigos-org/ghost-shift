"""The card keeper (docs/lead.md, "Keeping the cards true"; agentlib/keeper.py
decides, agentlib/keepplan.py checks in the planner, act.py carries out):
the Keeper ledger, policy.yml's `keep:`, the owner's cards and their queue,
the lead's readings checked by code, the facts read with no model, what act
does, and what the status feed says on the card."""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

from agentlib import ghosttickets, config, feed, keeper, markers, planner, runtime, policy as policies, sessions

import test_plane as tp
import test_triage as tt

KEEP = """
keep:
  enabled: true
  every_hours: 6
  per_tick: 2
  per_day: 5
  stale_days: 7
"""
TITLE = "Choose the parser's error page wording for empty uploads"


def pol(triage: bool = True, extra: str = KEEP):
    return tt.policy(lead=True, extra=extra) if triage else policies.parse(tt.POLICY + extra)


def line(card="app#12", verdict="owner", by="lead", evidence="", lane="", request="", at=None, text="Open the Plane app and pick one wording; the page waits on it.",
         run=fx.TICK_RUN, id=1):
    return fx.comment(keeper.comment(card, verdict, by, evidence, lane, request, run, text), user=ACTIONS_BOT, at=at or fx.ago(hours=1), id=id)


def request(card="app#12", verdict="owner", body="Open the Plane app's Pages screen and pick one wording; the upload page waits on it.", evidence="",
            lane="", request_id="d" * 32, when=None):
    return {"request_id": request_id, "business": "acme", "kind": "keep", "repo": "", "title": f"Card {card}: {TITLE}", "body": body, "paths": [],
            "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_keep", "quote": f"Card {card}"}, "agreement": "agreed",
            "decided_at": "2026-11-27T19:00:00Z", "target": "keep", "key": keeper.key(card, when or keeper.window(NOW, 6)), "decision": verdict,
            "evidence": evidence, "lane": lane}


class Ledger(unittest.TestCase):
    def test_a_line_reads_back(self):
        text = keeper.comment("app#12", "done", "lead", "site#40", "", "a" * 32, 7, "The new page shipped in site#40.")
        found = keeper.lines([{"user": {"login": ACTIONS_BOT}, "body": text, "created_at": fx.ago(hours=1)}], ACTIONS_BOT)
        self.assertEqual([(f["card"], f["verdict"], f["by"], f["evidence"], f["lane"], f["request"], f["run"]) for f in found],
                         [("app#12", "done", "lead", "site#40", "", "a" * 32, 7)])
        self.assertEqual(found[0]["line"], "The new page shipped in site#40.")

    def test_a_bad_line_is_never_written(self):
        for args in (("app 12", "done", "lead", "site#4", "", "", 1, "x"), ("app#1", "maybe", "lead", "", "", "", 1, "x"),
                     ("app#1", "done", "lead", "", "", "", 1, "no evidence"), ("app#1", "agent", "lead", "", "", "", 1, "no lane"),
                     ("app#1", "owner", "lead", "", "lead", "", 1, "a lane on owner")):
            with self.assertRaises(ValueError, msg=args):
                keeper.comment(*args)

    def test_others_lines_and_edited_lines_do_not_count(self):
        text = keeper.comment("ACME-3", "not_yet", "lead", "", "", "", 7, "Waits for the sign-in page first.")
        found = keeper.lines([{"user": {"login": "someone"}, "body": text, "created_at": fx.ago(hours=1)},
                              {"user": {"login": ACTIONS_BOT}, "body": text, "created_at": fx.ago(hours=2), "updated_at": fx.ago(hours=1)}], ACTIONS_BOT)
        self.assertEqual(found, [])

    def test_the_window(self):
        self.assertEqual(keeper.window(NOW, 6), "20261127T18")
        self.assertEqual(keeper.window(NOW.replace(hour=5), 6), "20261127T00")

    def test_what_a_model_wrote_is_checked(self):
        self.assertEqual(keeper.line_shape("owner", "Open Settings > Billing in the Plane app and pick the paid plan; the import waits on it."), "")
        self.assertIn("no action", keeper.line_shape("owner", "It is the owner's decision really, nobody else's."))
        self.assertIn("waits", keeper.line_shape("not_yet", "Somebody should look at this soon enough."))
        self.assertIn("address", keeper.line_shape("owner", "Open https://plane.example and click the button on the page."))
        self.assertIn("one line", keeper.line_shape("owner", "short"))


class Policy(unittest.TestCase):
    def test_off_unless_switched_on(self):
        self.assertIsNone(policies.parse(tt.POLICY).keep)
        self.assertIsNone(policies.parse(tt.POLICY + "keep:\n  enabled: false\n  every_hours: 6\n").keep)
        self.assertEqual(pol().keep, policies.Keep(every_hours=6, per_tick=2, per_day=5, stale_days=7))

    def test_strict(self):
        for bad in ("keep:\n  enabled: true\n  every_hours: 0\n", "keep:\n  enabled: true\n  per_day: 500\n", "keep:\n  enabled: true\n  take: yes\n"):
            with self.assertRaises(policies.PolicyError, msg=bad):
                policies.parse(tt.POLICY + bad)

    def test_the_request(self):
        self.assertEqual(policies.parse_request(request())["decision"], "owner")
        policies.parse_request(request(verdict="done", evidence="site#40"))
        policies.parse_request(request(verdict="agent", lane="coordinator"))
        for bad in (request(verdict="done"), request(evidence="site#40"), request(verdict="agent"), request(lane="lead"),
                    dict(request(), repo="app"), dict(request(), key="keep/app#12/today"), dict(request(), agreement="maybe"),
                    request(verdict="split"), request(verdict="unread")):
            with self.assertRaises(policies.RequestError, msg=bad):
                policies.parse_request(bad)


class Planned(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("site")
        self.cfg = fx.cfg()
        self.pulls = [{"repo": "site", "number": 40, "title": "Error page wording for empty uploads", "body": "Adds the wording of the error page.",
                       "merged_at": fx.ago(hours=3)}]
        self.found = []
        self.gh.get = lambda path, **query: {"items": list(self.found)}

    def card(self, number=12, labels=("agent-filed",), title=TITLE, created=None, updated=None, assignees=(), body="The upload page needs words."):
        self.gh.items.setdefault("app", []).append(dict(fx.issue(number, labels, user=fx.BOT, title=title), body=body,
                                                        created_at=created or fx.ago(days=2), updated_at=updated or fx.ago(days=1),
                                                        assignees=[{"login": a} for a in assignees]))

    def keeper_ledger(self, *lines):
        self.gh.state_issue("Keeper", 77, lines)

    def plan(self, requests=(), policy=None, doc=None, pulls=None, now=NOW):
        policy = policy or pol()
        with mock.patch.object(planner._Planner, "keep_evidence_pulls", return_value=self.pulls if pulls is None else pulls):
            return planner.build_plan(self.cfg, self.gh, now, 2, (), plane=doc, ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": list(requests), "policy": policy, "autostart": True})

    def kept(self, p):
        return [a for a in p["actions"] if a["type"] == "keep"]

    def results(self, p):
        return {r["rule"] for r in p["lead_results"]}

    # -- the queue

    def test_an_owner_card_is_queued_with_its_evidence(self):
        self.card()
        p = self.plan()
        (entry,) = p["keeper_queue"]
        self.assertEqual((entry["card"], entry["source"], entry["lane"], entry["key"]), ("app#12", "github", "proposed", "keep/app#12/20261127T20"))
        self.assertEqual([e["ref"] for e in entry["evidence"]], ["site#40"])
        self.assertTrue(entry["may_take"])

    def test_not_queued_off_read_lately_or_someone_elses(self):
        self.card()
        self.assertEqual(self.plan(policy=policies.parse(tt.POLICY))["keeper_queue"], [], "off")
        self.keeper_ledger(line(at=fx.ago(hours=2)))
        self.assertEqual(self.plan()["keeper_queue"], [], "read two hours ago and unchanged since")
        self.keeper_ledger(line(at=fx.ago(hours=7)))
        self.assertEqual(len(self.plan()["keeper_queue"]), 1, "read seven hours ago: due again")
        gh = self.gh
        gh.items["app"] = []
        self.card(labels=("agent-filed", "for:coordinator"))
        self.assertEqual(self.plan()["keeper_queue"], [], "the coordinator's")

    def test_an_untouched_card_is_read_first(self):
        self.card(12, updated=fx.ago(days=1))
        self.card(13, updated=fx.ago(days=9))
        p = self.plan()
        self.assertEqual([e["card"] for e in p["keeper_queue"]], ["app#13", "app#12"])
        self.assertTrue(p["keeper_queue"][0]["untouched"])

    # -- every reading written down (2026-12-22)

    def read(self, card="app#12", outcome="split", at=None, id=50, text="The lab's model: owner, x; the frontier: done, y", **changes):
        words = keeper.words_read({"title": TITLE, "text": "The upload page needs words.", "lane_now": "proposed", **changes})
        return fx.comment(keeper.read_comment(card, outcome, words, "", fx.TICK_RUN, text), user=ACTIONS_BOT, at=at or fx.ago(hours=1), id=id)

    def day(self):
        return pol(extra=KEEP.replace("every_hours: 6", "every_hours: 24"))

    def test_a_reading_that_changes_nothing_is_written_down_and_holds_for_the_day(self):
        self.card()
        for sent, outcome, rule in ((request(verdict="split", body="The lab's model: owner, x; the frontier: done, y"), "split", "split"),
                                    (request(verdict="unread", body="The lab's model: no answer that can be used"), "unread", "unread"),
                                    (request(body="It is the owner's decision, nobody else's at all."), "refused", "refused")):
            if sent["decision"] in policies.KEEP_READ:
                sent["agreement"] = "split"
            p = self.plan([sent], policy=self.day())
            (action,) = [a for a in p["actions"] if a["type"] == "keep_read"]
            self.assertEqual((action["card"], action["outcome"], action["repo"], action["request_id"]), ("app#12", outcome, fx.CONTROL, "d" * 32))
            self.assertRegex(action["read"], r"\A[0-9a-f]{16}\Z")
            self.assertEqual((self.kept(p), self.results(p), p["keeper_queue"], p["write_repos"]), ([], {f"keep.{rule}"}, [], []))
        self.keeper_ledger(self.read(at=fx.ago(hours=23)))
        self.assertEqual(self.plan(policy=self.day())["keeper_queue"], [], "read today, and unchanged")
        self.keeper_ledger(self.read(at=fx.ago(hours=23), text="x" * 12, title="Another title"))
        self.assertEqual(len(self.plan(policy=self.day())["keeper_queue"]), 1, "its words changed since")

    def test_a_card_the_models_differ_on_gets_an_outcome_and_then_rest(self):
        """ticket 29, read 47 times from 15 to 22 December with nothing changed."""
        self.card()
        self.keeper_ledger(self.read(at=fx.ago(hours=25)))
        (entry,) = self.plan(policy=self.day())["keeper_queue"]
        self.assertEqual(entry["settle"], "any", "they differed on these words before")
        third = request(verdict="not_yet", body="Waits for one fact: does site#40 cover empty uploads too?")
        third.update(agreement="split", sided="neither", read="0" * 16)
        p = self.plan([dict(third)], policy=self.day())
        (stale,) = [a for a in p["actions"] if a["type"] == "keep_read"]
        self.assertEqual((self.kept(p), stale["outcome"], stale["read"]), ([], "split", ""), "the card's words changed after it was read: read again")
        third["read"] = entry["read"]
        p = self.plan([third], policy=self.day())
        (action,) = self.kept(p)
        self.assertEqual(action["sided"], "neither")
        self.assertEqual(action["settled"], entry["read"])
        self.assertEqual((action["verdict"], action["settled"], p["write_repos"]), ("not_yet", keeper.words_read({"title": TITLE, "text":
                         "The upload page needs words.", "lane_now": "proposed"}), ["app"]))
        written = fx.comment(keeper.comment("app#12", "not_yet", "lead", "", "", "d" * 32, fx.TICK_RUN, third["body"], action["settled"], action["sided"]),
                             user=ACTIONS_BOT, at=fx.ago(days=2), id=60)
        self.keeper_ledger(self.read(at=fx.ago(days=2, hours=1)), written)
        p = self.plan(policy=self.day())
        self.assertEqual((p["keeper_queue"], p["keeper_readings"]["sided"]), ([], {"neither": 1}), "decided: not again tomorrow, and which side it took is counted")
        self.assertEqual(self.state(days=8, settled=True), (True, False), "a week later it is read again, never to be settled twice")
        self.assertEqual(self.state(days=8, settled=True, splits=(24 * 2,)), (False, False))
        self.assertEqual(self.state(days=2, settled=True, text="Another text"), (True, False), "its words changed")
        self.assertEqual(self.state(days=8, settled=True, splits=(30,), text="Another text"), (True, True), "new words, differed on once")

    def state(self, days, settled, splits=(), text="y", updated=None):
        """(due, settle) of an item decided `days` ago and read so many hours ago since."""
        planned = planner._Planner.__new__(planner._Planner)
        planned.now, planned.ghost_policy, planned.lead = NOW, {"policy": self.day()}, None
        card = {"card": "ACME-9", "source": "plane", "title": "x", "text": text, "lane_now": "proposed", "updated_at": updated}
        last = {"at": NOW - timedelta(days=days), "verdict": "owner", "settled": keeper.words_read(dict(card, text="y")) if settled else ""}
        found = planned.keep_state(card, last, [{"at": NOW - timedelta(hours=h), "outcome": "split", "read": keeper.words_read(card)} for h in splits])
        return found["due"], found["settle"]

    def test_one_model_decides_nothing_before_they_differed_on_these_words(self):
        self.card()
        lone = request(verdict="agent", lane="coordinator", body="An engineer can pick the words.")
        lone["agreement"] = "split"
        lone["read"] = keeper.words_read({"title": TITLE, "text": "The upload page needs words.", "lane_now": "proposed"})
        old = dict(request(verdict="split", body="The lab's model: owner, x; the frontier: done, y"), agreement="split", read="0" * 16)
        (kept,) = [a for a in self.plan([old], policy=self.day())["actions"] if a["type"] == "keep_read"]
        self.assertEqual(kept["read"], "", "they differed on words the card no longer has: that counts for nothing")
        p = self.plan([lone], policy=self.day())
        self.assertEqual((self.kept(p), [a["outcome"] for a in p["actions"] if a["type"] == "keep_read"]), ([], ["split"]))

    def test_readings_that_settle_nothing_end_in_one_a_week(self):
        self.card()
        self.keeper_ledger(*[self.read(at=fx.ago(hours=25 + 15 * n), id=70 + n) for n in range(3)])
        self.assertEqual(self.plan(policy=self.day())["keeper_queue"], [])
        self.keeper_ledger(*[self.read(outcome="unread", at=fx.ago(hours=h), id=70 + h) for h in (2, 4)])
        self.assertEqual(len(self.plan(policy=self.day())["keeper_queue"]), 1, "no answer twice: again after two hours")
        self.keeper_ledger(*[self.read(outcome="unread", at=fx.ago(hours=h), id=70 + h) for h in (2, 4, 6)])
        self.assertEqual(self.plan(policy=self.day())["keeper_queue"], [], "three times: after four")
        self.keeper_ledger(self.read(at=fx.ago(hours=30)), self.read(outcome="unread", at=fx.ago(hours=2), id=51))
        (entry,) = self.plan(policy=self.day())["keeper_queue"]
        self.assertEqual(entry["settle"], "any", "the best model had not had its say: asked again within the hour")

    def test_a_reading_that_waits_is_not_asked_for_again(self):
        for n in (12, 13, 14):
            self.card(n)
        p = self.plan([request(f"app#{n}", request_id=f"{n:032x}") for n in (12, 13, 14)])
        self.assertEqual((len(self.kept(p)), p["keeper_queue"]), (2, []), "the third is decided by a later tick")

    def test_the_keepers_own_comment_on_an_item_is_no_change(self):
        for minutes, due in ((100, False), (60, True)):
            self.assertEqual(self.state(days=1 / 12, settled=False, updated=fx.ago(minutes=minutes))[0], due, minutes)

    def test_a_trackers_question_is_sent_again_until_it_is_there(self):
        planned = planner._Planner.__new__(planner._Planner)
        question = "Waits for one fact: does site#40 cover empty uploads too?"
        planned.now = NOW
        for hours, updated, words, sent in ((1, 30, question, 1), (1, 0.5, question, 1), (7, 30, question, 0), (1, 30, "Waits for the sign-in page first.", 0)):
            planned.ticket_updates = {"plane": []}
            at = NOW - timedelta(hours=hours)
            planned.keep_cards = lambda updated=updated: [{"card": "ACME-9", "source": "plane", "item": "i", "project": "p", "updated_at": fx.ago(hours=updated)}]
            planned.keep_latest = lambda at=at, words=words: {"ACME-9": {"verdict": "not_yet", "line": words, "at": at}}
            planned.keep_ask_again()
            found = planned.ticket_updates["plane"]
            self.assertEqual(len(found), sent, (hours, updated, words))
            if sent:
                self.assertEqual((found[0]["key"], question[-38:] in found[0]["text"]), (keeper.item_key("not_yet", at), True))

    def test_the_week_is_told(self):
        self.card()
        self.keeper_ledger(line(at=fx.ago(days=2), id=1), self.read(at=fx.ago(days=1), id=2), self.read(at=fx.ago(hours=1), id=3))
        found = self.plan(policy=self.day())["keeper_readings"]
        self.assertEqual(sorted((name, n) for day in found["days"].values() for name, n in day.items()), [("owner", 1), ("split", 1), ("split", 1)])
        self.assertEqual([(e["card"], e["times"]) for e in found["undecided"]], [("app#12", 2)])

    # -- the lead's readings

    def test_done_closes_with_the_merged_pull_request(self):
        self.card()
        self.gh.pulls[("site", 40)] = dict(fx.pull(40, 3, "site"), merged_at=fx.ago(hours=3))
        p = self.plan([request(verdict="done", evidence="site#40", body="The error page wording shipped in site#40.")])
        (action,) = self.kept(p)
        self.assertEqual((action["verdict"], action["by"], action["evidence"], action["card"]["card"]), ("done", "lead", "site#40", "app#12"))
        self.assertIn("keep.done", self.results(p))
        self.assertEqual(p["keeper_queue"], [], "a card moved this tick is not read again")
        self.assertIn("app", p["write_repos"])

    def test_done_needs_a_merge_newer_than_the_card(self):
        self.card(created=fx.ago(days=2))
        self.gh.pulls[("site", 40)] = dict(fx.pull(40, 3, "site"), merged_at=None)
        p = self.plan([request(verdict="done", evidence="site#40", body="The error page wording shipped in site#40.")])
        self.assertEqual((self.kept(p), self.results(p)), ([], {"keep.unproven"}))
        self.gh.pulls[("site", 40)]["merged_at"] = fx.ago(days=5)
        p = self.plan([request(verdict="done", evidence="site#40", body="The error page wording shipped in site#40.")])
        self.assertEqual(self.results(p), {"keep.unproven"}, "merged before the card was made")
        p = self.plan([request(verdict="done", evidence="elsewhere#4", body="Done somewhere we do not work in.")])
        self.assertEqual(self.results(p), {"keep.unproven"})

    def test_never_kinds_and_reserved_words_are_moved_only_by_facts(self):
        self.card(title="Choose the pricing page's prices for the paid plan")
        self.gh.pulls[("site", 40)] = dict(fx.pull(40, 3, "site"), merged_at=fx.ago(hours=3))
        for r in (request(verdict="done", evidence="site#40", body="Shipped in site#40."), request(verdict="agent", lane="coordinator", body="An engineer can do it."),
                  request(verdict="not_yet", body="Waits for the plan names first.")):
            p = self.plan([r])
            self.assertEqual((self.kept(p), self.results(p)), ([], {"keep.never-kind"}), r["decision"])
        p = self.plan([request(body="Open the pricing screen in the admin console and type the prices; the launch waits on it.")])
        self.assertEqual([a["verdict"] for a in self.kept(p)], ["owner"], "its words may still be made exact")

    def test_agent_only_when_policy_does_not_make_it_the_owners(self):
        self.card()
        def sent():
            return request(verdict="agent", lane="lead", body="A routine proposal the lead can accept or decline.")
        (action,) = self.kept(self.plan([sent()]))
        self.assertEqual((action["verdict"], action["lane"]), ("agent", "coordinator"),
                         "a GitHub issue outside the lead's triage feed: the lead could never decide it (2026-12-15, 43 parked on its lane)")
        with mock.patch.object(planner._Planner, "lead_decides_issue", return_value=True):
            (action,) = self.kept(self.plan([sent()]))
        self.assertEqual((action["verdict"], action["lane"]), ("agent", "lead"), "a ghost's proposal in the lead's triage feed")
        p = self.plan([request(verdict="agent", lane="coordinator", body="An engineer can pick the words.")], policy=pol(triage=False))
        self.assertEqual((self.kept(p), self.results(p)), ([], {"keep.owners"}), "no one else is set up")

    def test_an_owner_line_must_say_what_and_where(self):
        self.card()
        p = self.plan([request(body="It is the owner's decision, nobody else's at all.")])
        self.assertEqual((self.kept(p), self.results(p)), ([], {"keep.refused"}))
        p = self.plan([request()])
        (action,) = self.kept(p)
        self.assertEqual(action["line"], "Open the Plane app's Pages screen and pick one wording; the upload page waits on it.")

    def test_a_card_no_longer_the_owners_and_the_caps(self):
        p = self.plan([request()])
        self.assertEqual(self.results(p), {"keep.gone"})
        for n in (12, 13, 14):
            self.card(n)
        p = self.plan([request(f"app#{n}", request_id=f"{n:032x}") for n in (12, 13, 14)])
        self.assertEqual(len(self.kept(p)), 2, "per_tick")
        self.assertEqual(len(p["lead_results"]), 2, "the third waits, unanswered")
        self.keeper_ledger(*[line(f"app#{n}", at=fx.ago(hours=n), id=n) for n in range(10, 15)])
        p = self.plan([request()])
        self.assertEqual(self.kept(p), [], "per_day")
        # Readings that changed nothing count too, once they are written down.
        self.keeper_ledger(*[self.read(at=fx.ago(hours=n), id=n) for n in range(10, 15)])
        self.assertEqual(self.kept(self.plan([request()])), [], "per_day")

    # -- the facts

    def test_a_person_who_took_it(self):
        self.card(assignees=("carol",))
        (action,) = self.kept(self.plan())
        self.assertEqual((action["verdict"], action["by"], action["lane"]), ("agent", "fact", "person"))
        self.assertIn("carol has it", action["line"])
        self.gh.items["app"] = []
        self.card(assignees=("alice",))
        self.assertEqual(self.kept(self.plan()), [], "the owner himself")

    def test_its_tracker_item_closed(self):
        self.card(title="Choose the pricing page's prices")       # a never kind's words: a fact moves it all the same
        self.gh.state_issue("Plane", tp.PLANE_ISSUE, [tp.ledger_line(issue=12, n=7)])
        doc = tp.document()
        doc["keep"] = True
        doc["projects"][0]["keep"] = {"cards": [], "closed": [{"id": tp.uid(7), "ref": "ACME-7", "group": "completed", "updated_at": fx.ago(hours=1)}]}
        (action,) = self.kept(self.plan(doc=doc))
        self.assertEqual((action["verdict"], action["by"], action["evidence"]), ("done", "fact", "ACME-7"))

    def test_a_tracker_card(self):
        doc = tp.document()
        doc["keep"] = True
        doc["projects"][0]["keep"] = {"cards": [{"id": tp.uid(9), "ref": "ACME-9", "name": TITLE, "labels": ["needs-owner"], "group": "unstarted",
                                                 "intake": False, "created_at": fx.ago(days=3), "updated_at": fx.ago(days=2), "assignees": [],
                                                 "description_html": "<h3>What this is</h3><p>The upload page needs words.</p>"}], "closed": []}
        p = self.plan(doc=doc)
        (entry,) = p["keeper_queue"]
        self.assertEqual((entry["card"], entry["source"], entry["text"]), ("ACME-9", "plane", "The upload page needs words."))
        p = self.plan([request("ACME-9", verdict="not_yet", body="Waits for the new upload page to ship first.")], doc=doc)
        (action,) = self.kept(p)
        self.assertEqual((action["card"]["item"], action["verdict"]), (tp.uid(9), "not_yet"))


    # -- the lead's lane (2026-12-15: 43 GitHub issues waited there, up to 15 days, that it could not decide)

    def test_a_builders_ticket_is_no_ones_yes(self):
        self.card(labels=("agent-filed", "agent-builder"))
        p = self.plan()
        self.assertEqual((p["keeper_queue"], self.kept(p)), ([], []), "its builder's ticket waits on the coordinator's lane")

    def test_a_github_issue_on_the_leads_lane_moves_to_the_coordinator_once(self):
        self.card(labels=("agent-filed", "for:lead"))
        (action,) = self.kept(self.plan())
        self.assertEqual((action["card"]["card"], action["verdict"], action["by"], action["lane"], action["was"]),
                         ("app#12", "agent", "rule", "coordinator", "lead"))
        self.assertIn("this issue is not one", action["line"])
        self.keeper_ledger(line(verdict="agent", by="rule", lane="coordinator", text=action["line"]))
        self.assertEqual(self.kept(self.plan()), [], "moved already")
        self.keeper_ledger()
        with mock.patch.object(planner._Planner, "lead_decides_issue", return_value=True):
            self.assertEqual(self.kept(self.plan()), [], "a ghost's proposal in the lead's triage feed stays the lead's")

    def test_an_intake_proposal_whose_request_is_gone_is_decided_from_its_own_text(self):
        """Triage decides a ghost's proposal again only while it has its request's fields; the owner's
        rule left every one of the last 14 days to it, so one with the fields gone waited until day 14."""
        import test_ghost_tickets as gt
        import test_triage_lead as tl
        key = "ghost/2000001/author/1"
        self.gh.state_issue("Ghost tickets", 9, [tl.lead_line(key, lane="owner", at=fx.ago(days=3))])
        doc = tp.document()
        doc.update(keep=True)
        doc["projects"][0].update(intake_refs={key: "ACME-9"}, keep={"closed": [], "cards": [
            {"id": tp.uid(9), "ref": "ACME-9", "key": key, "name": TITLE, "labels": ["needs-owner"], "group": "triage", "intake": True, "created_at": fx.ago(days=3),
             "updated_at": fx.ago(days=2), "assignees": [], "description_html": "<h3>What this is</h3><p>The upload page needs words.</p>"}]})
        rules = pol(extra=KEEP + "owner_lane:\n  enabled: true\n")
        moved = lambda: [(a["card"]["card"], a["by"]) for a in self.kept(self.plan(policy=rules, doc=doc))]  # noqa: E731
        self.assertEqual(moved(), [("ACME-9", "rule")], "its request is gone: this rule takes it, from its own text")
        asked = gt.request_line(gt.items(gt.proposal("Speed up the parser's reads", size=900, paths=["src/parser.py"])))
        self.gh.state_issue("Reviews", 4, [asked])
        found = next(e for e in ghosttickets.request_entries([asked], fx.ACTIONS_BOT))
        self.gh.state_issue("Ghost tickets", 9, [tl.lead_line(ghosttickets.key(found["run"], found["source"], 1), lane="owner", at=fx.ago(days=3))])
        doc["projects"][0]["intake_refs"] = {ghosttickets.key(found["run"], found["source"], 1): "ACME-9"}
        self.assertEqual(moved(), [], "its request is here: triage decides it again")
        doc["projects"][0]["keep"]["cards"][0]["description_html"] = "<p>Why you: only you can approve this purchase.</p>"
        doc["projects"][0]["intake_refs"] = {}
        self.assertEqual(moved(), [], "a reserved reason in its text keeps it his")

    def test_a_part_only_the_owner_may_let_start_stays_on_their_list(self):
        """What a run handed over about money (splitparts.owners_parts): no rule and no reading of the lead's takes it off, whatever its words say."""
        from agentlib import splitparts, trackeritems
        row = {"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "Show it", "priority": "none"}
        part = {"title": TITLE, "what": "The upload page needs words.", "why": "People guess.", "acceptance": "a test shows them.", "repo": "app"}
        (made,) = splitparts.size_items(row, [part], "site", 12, {1: ("the owner", "it is about money")})
        doc, self.cfg = tp.document(), tp.cfg()
        doc.update(keep=True)
        card = {"id": tp.uid(9), "ref": "ACME-9", "name": TITLE, "labels": ["needs-owner"], "group": "backlog", "intake": False,
                "created_at": fx.ago(days=3), "updated_at": fx.ago(days=2), "assignees": []}
        rules, ordinary = pol(extra=KEEP + "owner_lane:\n  enabled: true\n"), splitparts.size_key(tp.uid(21), 1)
        words = "<p>The upload page needs words.</p>"
        said = words + "<ul><li><strong>Waits for the owner&#x27;s yes:</strong> It is about money.</li></ul>"
        filed = [fx.comment(trackeritems.comment("plane", "size:parts", fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(days=2))]
        self.gh.state_issue("Tracker", 990, filed)
        for name, key, text, days, theirs in (("filed this month", made["key"], words, 0, True),
                                              ("filed longer ago than the ledger is read back", made["key"], words, 75, True),
                                              ("filed before its key said it, by its own words", ordinary, said, 75, True),
                                              ("an ordinary part", ordinary, words, 75, False)):
            with self.subTest(name):
                now = NOW + timedelta(days=days)
                doc["projects"][0]["keep"] = {"closed": [], "cards": [dict(card, key=key, description_html=text)]}
                ask = dict(request("ACME-9", verdict="agent", lane="coordinator", body="An engineer can do it.", when=keeper.window(now, 6)),
                           decided_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
                self.assertEqual([a["by"] for a in self.kept(self.plan(policy=rules, doc=doc, now=now))], [] if theirs else ["rule"])
                self.assertEqual(self.results(self.plan([ask], policy=pol(), doc=doc, now=now)), {"keep.never-kind" if theirs else "keep.agent"})

    def test_the_owners_rule_hands_a_github_proposal_to_the_coordinator(self):
        self.card(body="Who can start it: the owner.")
        p = self.plan(policy=pol(extra=KEEP + "owner_lane:\n  enabled: true\n"))
        (action,) = [a for a in self.kept(p) if a["by"] == "rule"]
        self.assertEqual((action["card"]["card"], action["lane"]), ("app#12", "coordinator"), "never the lead's: it could not decide it")


class Settles(Planned):
    """A ghost's receipt says "Also settles: repo#n" (docs/lead.md, "Also
    settles"): the claim is checked after the merge, by code."""

    def merged(self, number=50, body="Adds the wording.\n\n**Also settles:** app#12\n\nCloses #3", title="Error page wording for empty uploads",
               user=fx.BOT, merged=None, repo="site"):
        self.found.append({"repository_url": f"https://api.github.com/repos/acme/{repo}", "number": number, "title": title, "body": body,
                           "user": {"login": user}, "pull_request": {"merged_at": merged or fx.ago(hours=2)}})

    def test_a_claim_that_holds_settles_the_card(self):
        self.card()
        self.merged()
        (action,) = self.kept(self.plan())
        self.assertEqual((action["verdict"], action["by"], action["evidence"], action["card"]["card"]), ("done", "settles", "site#50", "app#12"))

    def test_what_plausibly_covers_means(self):
        self.card(title="Fix the parser crash on short files", body="It stops with a trace.")
        self.merged(title="Error page wording for empty uploads")
        self.assertEqual(self.kept(self.plan()), [], "too few shared words, no file named")
        self.gh.files[("site", 50)] = [{"filename": "src/parser.py"}]
        self.gh.items["app"] = []
        self.card(title="Fix the crash in src/parser.py", body="It stops with a trace.")
        self.assertEqual(len(self.kept(self.plan())), 1, "it changed the file the card names")

    def test_claims_that_never_settle(self):
        self.card()
        self.merged(body="**Also settles:** app#12", merged=fx.ago(days=5))
        self.gh.items["app"][0]["created_at"] = fx.ago(days=1)
        self.assertEqual(self.kept(self.plan()), [], "merged before the card was made")
        self.found = []
        self.merged(user="someone")
        self.assertEqual(self.kept(self.plan()), [], "not the ghosts' pull request")
        self.found = []
        self.merged(body="**Also settles:** app#12\n\nCloses #12", repo="app")
        self.assertEqual(self.kept(self.plan()), [], "its own ticket closes by its merge")
        self.found = []
        self.gh.items["app"] = []
        self.card(title="Choose the pricing page wording for empty uploads")
        self.merged()
        self.assertEqual(self.kept(self.plan()), [], "a never kind's card: only a fact moves it")

    def test_a_claim_settles_an_item_on_the_coordinators_lane(self):
        """"Also settles" (agents #309) reaches the coordinator's lane too: a
        tracker item there that a ghost's merged pull request says it also
        settles is closed with the link, once code checked the claim."""
        doc = tp.document()
        doc["groom"] = True
        doc["projects"][0]["backlog"] = [{"id": tp.uid(9), "sequence_id": 9, "name": TITLE, "labels": ["for:coordinator"],
                                          "state": {"name": "Todo", "group": "unstarted"}, "priority": "none", "created_at": fx.ago(days=3),
                                          "updated_at": fx.ago(days=2), "assignees": [], "system": False,
                                          "description_html": "<h3>What this is</h3><p>The upload page needs words.</p>"}]
        self.merged(body="Adds the wording.\n\n**Also settles:** ACME-9\n\nCloses #3")
        (action,) = self.kept(self.plan(doc=doc))
        self.assertEqual((action["verdict"], action["by"], action["evidence"], action["card"]["card"], action["card"]["source"]),
                         ("done", "settles", "site#50", "ACME-9", "plane"))

    def test_the_receipt_carries_the_claim(self):
        from agentlib import receipt
        agent, problem = receipt.parse_agent('{"delivered": "x", "also_settles": ["app#12", "not a ref", "ACME-3", "app#12", "a#1", "b#2"]}')
        self.assertEqual((agent["also_settles"], problem), (["app#12", "ACME-3", "a#1"], ""))
        text = receipt.render(agent, "", [], [], "Look.")
        self.assertIn("**Also settles:** app#12, ACME-3, a#1", text)
        self.assertEqual(keeper.settles_refs(text), ["app#12", "ACME-3", "a#1"])


class Acted(unittest.TestCase):
    def actor(self):
        import act
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.state_issue("Keeper", 77, [])
        return act.Actor(fx.cfg(), gh, gh, "main"), gh

    def test_done_is_written_down_then_closed(self):
        actor, gh = self.actor()
        gh.items["app"] = [fx.issue(12, ("agent-filed",), user=fx.BOT)]
        actor.keep({"card": {"card": "app#12", "source": "github", "repo": "app", "issue": 12}, "verdict": "done", "by": "lead", "evidence": "site#40",
                    "lane": "", "line": "The wording shipped in site#40.", "request_id": "d" * 32})
        kinds = [entry[0] for entry in gh.log]
        self.assertLess(kinds.index("comment"), kinds.index("close_issue"))
        (written,) = keeper.lines([{"user": {"login": ACTIONS_BOT}, "body": e[3], "created_at": fx.ago(minutes=1)} for e in gh.log
                                   if e[0] == "comment" and e[1] == fx.CONTROL], ACTIONS_BOT)
        self.assertEqual((written["card"], written["verdict"], written["evidence"]), ("app#12", "done", "site#40"))
        said = [e[3] for e in gh.log if e[0] == "comment" and e[1] == "app"]
        self.assertTrue(any(body.startswith("Settled by site#40") for body in said))

    def test_agent_is_labelled_and_a_tracker_item_told(self):
        actor, gh = self.actor()
        gh.items["app"] = [fx.issue(12, ("agent-filed",), user=fx.BOT)]
        actor.keep({"card": {"card": "app#12", "source": "github", "repo": "app", "issue": 12}, "verdict": "agent", "by": "lead", "evidence": "",
                    "lane": "coordinator", "line": "An engineer can choose this.", "request_id": "d" * 32})
        self.assertIn(("add_labels", "app", 12, ("for:coordinator",)), [entry[:4] for entry in gh.log])
        self.assertNotIn("remove_label", [entry[0] for entry in gh.log], "from the owner's list: no lane label to take off")
        actor.keep({"card": {"card": "app#12", "source": "github", "repo": "app", "issue": 12}, "verdict": "agent", "by": "rule", "evidence": "",
                    "lane": "coordinator", "was": "lead", "line": "The lead could not decide it.", "request_id": ""})
        self.assertIn(("remove_label", "app", 12, "for:lead"), gh.log)
        said = [e[3] for e in gh.log if e[0] == "comment" and e[1] == "app"]
        self.assertTrue(said[-1].startswith("Moved off the lead's lane to the coordinator: The lead could not decide it."), said[-1])
        actor.keep({"card": {"card": "ACME-9", "source": "plane", "item": tp.uid(9), "project": "p" * 8, "intake": True}, "verdict": "done", "by": "lead",
                    "evidence": "site#40", "lane": "", "line": "Shipped in site#40.", "request_id": "e" * 32, "lead": "vector"})
        (update,) = actor.ticket_updates["plane"]
        self.assertEqual((update["item"], update["state"], update["intake"], update["lane"]), (tp.uid(9), "group:completed", "accept", "none"))
        self.assertTrue(update["text"].startswith("Settled by site#40"))


    def test_a_reading_is_one_ledger_line_and_one_fact_is_asked_on_the_ticket(self):
        actor, gh = self.actor()
        gh.items["app"] = [fx.issue(12, ("agent-filed",), user=fx.BOT)]
        actor.keep_read({"card": "app#12", "outcome": "split", "read": "a" * 16, "request_id": "d" * 32, "line": "The lab's model: owner; the frontier: done"})
        self.assertEqual([e[1] for e in gh.log if e[0] == "comment"], [fx.CONTROL], "nothing on the ticket")
        (written,) = keeper.reads([{"user": {"login": ACTIONS_BOT}, "body": e[3], "created_at": fx.ago(minutes=1)} for e in gh.log if e[0] == "comment"], ACTIONS_BOT)
        self.assertEqual((written["card"], written["outcome"], written["read"], written["request"]), ("app#12", "split", "a" * 16, "d" * 32))
        gh.log.clear()
        actor.keep({"card": {"card": "app#12", "source": "github", "repo": "app", "issue": 12}, "verdict": "not_yet", "by": "lead", "evidence": "", "lane": "",
                    "line": "Waits for one fact: does site#40 cover empty uploads too?", "request_id": "d" * 32, "settled": "b" * 16})
        ticket, ledger = [e for e in gh.log if e[0] == "comment"]
        (kept,) = keeper.lines([{"user": {"login": ACTIONS_BOT}, "body": ledger[3], "created_at": fx.ago(minutes=1)}], ACTIONS_BOT)
        self.assertEqual((kept["verdict"], kept["settled"], kept["line"]), ("not_yet", "b" * 16, "Waits for one fact: does site#40 cover empty uploads too?"))
        self.assertEqual(kept["sided"], "", "a line without it still reads")
        said = keeper.comment("app#12", "not_yet", "lead", "", "", "d" * 32, 7, "Waits for one fact: which?", "b" * 16, "own")
        (kept,) = keeper.lines([fx.comment(said, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((kept["settled"], kept["sided"]), ("b" * 16, "own"))
        with self.assertRaises(ValueError):
            keeper.comment("app#12", "not_yet", "lead", "", "", "d" * 32, 7, "Waits for one fact: which?", "", "own")
        self.assertEqual((ticket[1], ticket[3]), ("app", "Not yet: waits for one fact: does site#40 cover empty uploads too?"))

    def test_a_question_whose_ledger_line_failed_is_not_asked_twice(self):
        actor, gh = self.actor()
        question = "Not yet: waits for one fact: does site#40 cover empty uploads too?"
        for user, asked in ((self.bot(actor), 0), ("someone", 1)):
            gh.log.clear()
            gh.comment_map[("app", 12)] = [fx.comment(question, user=user, at=markers.iso(runtime.now()))]
            actor.keep({"card": {"card": "app#12", "source": "github", "repo": "app", "issue": 12}, "verdict": "not_yet", "by": "lead", "evidence": "", "lane": "",
                        "line": "Waits for one fact: does site#40 cover empty uploads too?", "request_id": "d" * 32, "settled": "b" * 16})
            self.assertEqual(len([e for e in gh.log if e[:2] == ("comment", "app")]), asked, user)

    @staticmethod
    def bot(actor):
        return actor.cfg.bot_login

    def test_a_question_that_could_not_be_posted_is_not_written_down_as_asked(self):
        actor, gh = self.actor()
        actor.need_write = mock.Mock(side_effect=RuntimeError("GitHub did not take it"))
        with self.assertRaises(RuntimeError):
            actor.keep({"card": {"card": "app#12", "source": "github", "repo": "app", "issue": 12}, "verdict": "not_yet", "by": "lead", "evidence": "", "lane": "",
                        "line": "Waits for one fact: does site#40 cover empty uploads too?", "request_id": "d" * 32, "settled": "b" * 16})
        self.assertEqual([e for e in gh.log if e[0] == "comment"], [], "so the next tick asks it")


class Fed(unittest.TestCase):
    def build(self, kept: dict):
        plan = {"keeper": kept, "keeper_queue": [{"key": "keep/app#12/20261127T18", "card": "app#12", "source": "github", "lane": "proposed",
                                                   "title": TITLE, "text": "x" * 5000, "evidence": [{"ref": "site#40", "title": "t", "merged_at": fx.ago(hours=1),
                                                                                                     "body": "b"}, {"ref": "not a ref"}]}]}
        f = feed._Feed.__new__(feed._Feed)
        f.plan = plan
        return f

    def entry(self, **over):
        base = {"repo": "app", "issue": 12, "plain": "Waiting for your yes.", "filed_at": fx.ago(days=2), "owner_level": True}
        base.update(over)
        return base

    def test_the_cards_words(self):
        at = fx.ago(hours=1)
        f = self.build({"app#12": {"verdict": "owner", "line": "Open the Plane app and pick one; the page waits on it.", "by": "lead", "at": at}})
        entry = self.entry()
        f.kept([entry])
        self.assertEqual(entry["plain"], "Open the Plane app and pick one; the page waits on it.")
        f = self.build({"app#12": {"verdict": "not_yet", "line": "Waits for the sign-in page first.", "by": "lead", "at": at}})
        entry = self.entry()
        f.kept([entry])
        self.assertEqual((entry["plain"], entry["waiting_on"], entry["not_yet"]), ("Not yet: waits for the sign-in page first.", "other", True))
        f = self.build({"app#12": {"verdict": "agent", "line": "An engineer can.", "lane": "coordinator", "by": "lead", "at": at}})
        entry = self.entry()
        f.kept([entry])
        self.assertIs(entry["owner_level"], False)
        entry = self.entry(since=fx.ago(minutes=5))
        f.kept([entry])
        self.assertIs(entry["owner_level"], True, "it changed after the reading: its own state holds")

    def test_for_keeper_is_cleaned(self):
        (entry,) = self.build({}).for_keeper()
        self.assertEqual(len(entry["text"]), 1200)
        self.assertEqual([e["ref"] for e in entry["evidence"]], ["site#40"])


class Closed(unittest.TestCase):
    def test_a_settled_cards_session_says_what_settled_it(self):
        ctx = sessions.Context.__new__(sessions.Context)
        with mock.patch.object(sessions.Context, "session", return_value={"id": "ses_x", "anchor": "github:1#12"}), \
                mock.patch.object(sessions.Context, "common", return_value={}), mock.patch.object(sessions.Context, "issue_url", return_value="https://x"):
            (event,) = sessions.closed_events(ctx, [{"repo": "app", "issue": 12, "at": fx.ago(hours=1), "reason": "completed", "by": "acme-agent"}], {},
                                              {"app#12": {"verdict": "done", "evidence": "site#40", "by": "lead"}})
        self.assertEqual(event["payload"]["plain"], "Closed on GitHub as done by site#40, found by the card keeper. Nothing waits on anyone.")


class ToTheStore(unittest.TestCase):
    """The tick's side of part 4: each Keeper line a `keeper.verdict` in its
    card's session (or `keeper:cards`), and a parked card in its own lane."""

    def test_keeper_events(self):
        ctx = sessions.Context.__new__(sessions.Context)
        ctx.tenant = "bromigos"
        lines = [{"card": "app#12", "verdict": "done", "by": "lead", "evidence": "site#40", "lane": "", "line": "Shipped.", "run": 7, "at": fx.ago(hours=1)},
                 {"card": "ACME-9", "verdict": "not_yet", "by": "lead", "evidence": "", "lane": "", "line": "Waits for X.", "run": 7, "at": fx.ago(hours=1)},
                 {"card": "not a card", "verdict": "done", "run": 7, "at": fx.ago(hours=1)}]
        with mock.patch.object(sessions.Context, "session", return_value={"id": "ses_x", "anchor": "github:1#12", "kind": "fleet_task"}), \
                mock.patch.object(sessions.Context, "common", return_value={"repo": "app", "issue": 12}):
            first, second = sessions.keeper_events(ctx, lines)
        self.assertEqual((first["type"], first["session"]["anchor"], first["source"]["adapter"], first["payload"]["evidence"]),
                         ("keeper.verdict", "github:1#12", "keeper", "site#40"))
        self.assertTrue(first["source"]["key"].startswith("keeper/app#12/7/"))
        self.assertEqual((second["session"]["anchor"], second["session"]["kind"], second["payload"]["source"]), ("keeper:cards", "keeper", "plane"))
        self.assertNotIn("lane", first["payload"], "an empty lane is left out")

    def test_the_leads_decisions_for_the_digest(self):
        ctx = sessions.Context.__new__(sessions.Context)
        ctx.tenant = "bromigos"
        (event,) = sessions.lead_decision_events(ctx, [{"card": "ACME-21", "decision": "accept", "reason": "Small and clear.", "title": "Fix the export",
                                                   "who": "VECTOR", "run": 9, "at": fx.ago(hours=1)}, {"card": "ACME-22", "decision": "owner"}])
        self.assertEqual((event["session"]["anchor"], event["payload"]["decision"], event["payload"]["who"], event["payload"]["line"]),
                         ("keeper:cards", "accept", "VECTOR", "Accepted: Small and clear."))

    def test_a_parked_card_has_its_own_lane(self):
        ctx = sessions.Context.__new__(sessions.Context)
        feed_doc = {"generated_at": fx.ago(minutes=1), "proposed": [{"repo": "app", "issue": 12, "lane": "proposed", "phrase": "Proposed",
                                                                        "plain": "Not yet: waits for X.", "waiting_on": "other", "not_yet": True,
                                                                        "owner_level": True}]}
        with mock.patch.object(sessions.Context, "session", return_value={"id": "ses_x", "anchor": "github:1#12"}), \
                mock.patch.object(sessions.Context, "common", return_value={}):
            (event,) = sessions.feed_events(ctx, feed_doc)
        self.assertEqual((event["payload"]["lane"], event["payload"]["next_actor"]), ("not_yet", "nobody"))


if __name__ == "__main__":
    unittest.main()
