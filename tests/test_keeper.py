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

from agentlib import config, feed, keeper, planner, policy as policies, sessions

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
                    dict(request(), repo="app"), dict(request(), key="keep/app#12/today"), dict(request(), agreement="split")):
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

    def plan(self, requests=(), policy=None, doc=None, pulls=None):
        policy = policy or pol()
        with mock.patch.object(planner._Planner, "keep_evidence_pulls", return_value=self.pulls if pulls is None else pulls):
            return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc, ghost_policy={"policy": policy, "autostart": True},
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
        self.assertEqual((entry["card"], entry["source"], entry["lane"], entry["key"]), ("app#12", "github", "proposed", "keep/app#12/20261127T18"))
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
        p = self.plan([request(verdict="agent", lane="lead", body="A routine proposal the lead can accept or decline.")])
        (action,) = self.kept(p)
        self.assertEqual((action["verdict"], action["lane"]), ("agent", "lead"))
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
        actor.keep({"card": {"card": "ACME-9", "source": "plane", "item": tp.uid(9), "project": "p" * 8, "intake": True}, "verdict": "done", "by": "lead",
                    "evidence": "site#40", "lane": "", "line": "Shipped in site#40.", "request_id": "e" * 32, "lead": "vector"})
        (update,) = actor.ticket_updates["plane"]
        self.assertEqual((update["item"], update["state"], update["intake"], update["lane"]), (tp.uid(9), "group:completed", "accept", "none"))
        self.assertTrue(update["text"].startswith("Settled by site#40"))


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
