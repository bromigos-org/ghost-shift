"""A ticket filed by a run that had read the lab, or the company's words from outside its repository, gets no public copy
by itself (docs/security.md, "What may reach a public repository"): a list of private words can't catch a log's line."""

import dataclasses
import json
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

from agentlib import feed, generalwords, ghosttickets, groom, planner, policy as policies, splitparts, statetable, trackeritems, triage

import test_groom as tg
import test_plane as tp
import test_public_guard as pg
from test_ghost_tickets import ghost_line, items, proposal, request_line

RUN = fx.work_run("app", 7)
REVIEW = fx.review_run("app", 40, fx.SHA)
KEY = f"ghost/{RUN}/author/1"


def reads(lab=(), company=(), **more):
    return {"tickets": [], "closes": [], "private_reads": {"lab": [str(run) for run in lab], "company": [str(run) for run in company], **more}}


class Filed(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("site", public=True)
        for name in ("app", "site"):
            self.gh.checks[(name, fx.TIP)] = [fx.check()]
            self.gh.commits[(name, "main")] = {"sha": fx.TIP}
        self.gh.add_issue("app", 7)
        self.lines([self.line()])

    def lines(self, lines):
        self.gh.control_issues = []
        self.gh.state_issue("Reviews", 4, lines)

    def line(self, repo="site", **more):
        return request_line(items(proposal("Parser docs miss the empty case", kind="docs", paths=["docs/parser.md"], repo=repo)), **more)

    def plan(self, served, tracker=False):
        cfg = tp.cfg() if tracker else fx.cfg()
        return planner.build_plan(dataclasses.replace(cfg, public_terms=("lantern",)), self.gh, NOW, 2, (), plane=tp.document() if tracker else None,
                                  event_tickets=served, ghost_policy={"policy": policies.parse(pg.PUBLIC), "autostart": True})

    def filed(self, served, **more):
        return [(a["outcome"], a["rule"], a.get("read")) for a in self.plan(served, **more)["actions"] if a["type"] == "file_ghost_ticket"]

    def test_what_its_run_had_read_keeps_it_on_our_tracker(self):
        self.assertEqual(self.filed(reads(lab=[5], company=[6])), [("start", "start_alone.docs", None)], "other runs read it")
        for name, served, read in (("the lab", reads(lab=[RUN]), "lab"), ("the company's words", reads(company=[RUN]), "company"),
                                   ("both", reads(lab=[RUN], company=[RUN]), "lab"), ("the broker lost its list", reads(lost_at=NOW.timestamp()), "unknown")):
            with self.subTest(name):
                self.assertEqual(self.filed(served), [("never", "repo-public.public.private-reading", read)], "no tracker: nothing is filed at all")
                self.assertEqual(self.filed(served, tracker=True), [("propose", "public.private-reading", read)])

    def test_it_is_the_leads_to_decide(self):
        policy = policies.parse(pg.PUBLIC + "triage:\n  roles:\n    coordinator:\n      kinds: [ci-fix]\n  lead:\n    enabled: true\n")
        item = {"kind": "docs", "title": "Parser docs miss the empty case", "repo": "site", "paths": ["docs/parser.md"]}
        for would_start in (True, False):
            self.assertEqual(triage.proposal_lane(policy, item, ghosttickets.READ_RULE, would_start)[0], triage.LEAD, "never in the queue that starts by itself")

    def test_a_list_lost_long_before_says_nothing_of_it(self):
        self.assertEqual(self.filed(reads(lost_at=NOW.timestamp() - 86400))[0][0], "start")

    def test_another_run_of_the_same_ticket_had_read_it(self):
        """A review's own run reads what the writer's wrote."""
        written = fx.ledger("app", 7, fx.SHA, "approve", "low")
        self.lines([written, self.line(run=REVIEW, source="gate")])
        self.assertEqual(self.filed(reads(lab=[RUN]))[0][2], "lab")
        self.gh.add_issue("app", 8)
        self.lines([written, self.line(run=fx.work_run("app", 8), issue=8)])
        self.assertEqual(self.filed(reads(lab=[RUN]))[0][0], "start", "another ticket's run")

    def test_a_private_repositorys_ticket_starts_as_before_and_its_line_keeps_it(self):
        self.lines([self.line(repo="app")])
        self.assertEqual(self.filed(reads(lab=[RUN])), [("start", "start_alone.docs", "lab")])
        self.assertEqual(self.filed({"tickets": [], "closes": [], "private_reads": None}), [("start", "start_alone.docs", None)])

    def test_a_broker_that_could_not_be_asked_is_waited_for_and_an_older_one_is_not(self):
        p = self.plan({"tickets": [], "closes": [], "private_reads": None})
        self.assertEqual([a for a in p["actions"] if a["type"] == "file_ghost_ticket"], [])
        self.assertIn("could not be asked this tick", " ".join(str(note) for note in p["ghost_notes"]))
        for older in (None, {"tickets": [], "closes": []}):
            self.assertEqual(self.filed(older)[0][0], "start")

    def test_one_a_cap_held_before_does_not_start_when_the_window_is_free(self):
        held = ghost_line(KEY, repo="site", issue=0, outcome="propose", rule="ghost.starts_per_day", title="Parser docs miss the empty case", at=fx.ago(hours=30))
        self.gh.state_issue("Ghost tickets", 9, [held])
        self.assertEqual(self.filed(reads()), [("start", "queued.start_alone.docs", None)])
        p = self.plan(reads(lab=[RUN]))
        self.assertEqual([a for a in p["actions"] if a["type"] == "file_ghost_ticket"], [])
        self.assertIn("had read the lab", " ".join(str(note) for note in p["ghost_notes"]))

    def test_which_sources_it_is_asked_of(self):
        """What people asked for in a call becomes work as before; a part has its public ticket's words; an alert's never goes public."""
        planned = planner._Planner.__new__(planner._Planner)
        planned.review_lines = []
        for served in (reads(lab=[1]), {"private_reads": None}):
            planned.event_in = served
            said = {source: planned.private_reading({"source": source, "run": 1, "repo": "app", "issue": 7, "at": NOW}) for source in ghosttickets.SOURCES}
            self.assertEqual({source for source, read in said.items() if read}, {"author", "gate", "second", "schedule"})

    def test_act_holds_to_it_and_the_line_keeps_it(self):
        acting = pg.Acting("act")
        acting.setUp()
        acting.act(dict(acting.action(items(pg.docs_fix(repo="site"))[0]), read="lab"))
        self.assertEqual([entry for entry in acting.gh.log if entry[0] == "create_issue"], [])
        (line,) = ghosttickets.lines([fx.comment(entry[3], user=ACTIONS_BOT) for entry in acting.control.did("comment")], ACTIONS_BOT)
        self.assertEqual((line["outcome"], line["block"]["read"]), ("never", "lab"))
        self.assertIsNone(ghosttickets._block('{"kind":"fix","max_changed_lines":1,"paths":[],"size":1,"title":"x","source":"author","ghost":"","role":"","session":"","where":"","read":"x"}'))


class Groomed(unittest.TestCase):
    """The second way to a public copy: the lead promotes the item from the tracker."""

    TEXT = tg.GOOD.replace("Repository: app.", "Repository: site.")

    def setUp(self):
        backlog = tg.Planned("note")
        backlog.setUp()
        self.addCleanup(backlog.doCleanups)
        self.backlog, self.gh, self.filed, self.public = backlog, backlog.gh, backlog.filed, backlog.public

    def plan(self, *rows, policy, requests=()):
        with mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            return planner.build_plan(dataclasses.replace(self.backlog.cfg, public_terms=("lantern",)), self.gh, NOW, 2, (), plane=tg.document(*rows), ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": list(requests), "policy": policy, "autostart": True})

    def kept(self, read="lab", key=KEY):
        block = {"kind": "fix", "max_changed_lines": 30, "paths": [], "size": 30, "title": "x", "source": "author", "ghost": "", "role": "", "session": "",
                 "where": "plane", **({"read": read} if read else {})}
        line = fx.comment(ghosttickets.comment(key, "site", 0, "propose", "public.private-reading", ("app", 7), 1, fx.TICK_RUN, block, "a note"),
                          user=ACTIONS_BOT, at=fx.ago(hours=30))
        self.gh.control_issues = [i for i in self.gh.control_issues if i["number"] != 95]
        self.gh.state_issue("Ghost tickets", 95, [line])

    def said(self, p):
        return [u for u in p["plane_updates"] if u["key"].startswith("privateread/")]

    def test_such_an_item_gets_no_public_issue_and_says_why_once(self):
        for mode in ("start", "propose"):
            self.kept()
            p = self.plan(tg.row(description_html=self.TEXT, key=KEY), policy=self.public(mode))
            self.assertEqual(self.filed(p), [])
            (update,) = self.said(p)
            self.assertIn("It stays on our tracker: the run that filed it had read the lab", update["text"])
            self.assertNotIn("lane", update, "the lead writes its public ticket: nobody has to decide it first")
            self.assertEqual(update["state"], "", "it stays open")
        again = self.plan(tg.row(description_html=self.TEXT + "<p>More.</p>", key=KEY, labels=["other"]), policy=self.public("start"))
        self.assertEqual(self.said(again)[0]["key"], update["key"], "one key, so it is said once, whatever changes")

    def test_no_age_ends_it(self):
        state = statetable.GROOM["private-reading"]
        self.assertEqual(state.owner, "vector")
        self.assertNotEqual(state.on_timeout, "expire")

    NEW = {"title": "Keep the final line when a document has no closing newline", "what": "The reader stops too early and loses the end of a document. "
           "It should return everything that was written.", "done_when": "A test loads a document without a closing newline and gets its whole content."}

    def general(self, public="start", mode="start", **changes):
        """The policy with `groom.general_mode` set (left out: the default)."""

        found = self.public(public, **changes)
        return dataclasses.replace(found, groom=dataclasses.replace(found.groom, general_mode=mode))

    def request(self, new=None, request_id="d" * 32, at="2026-11-27T19:00:00Z"):
        return {"request_id": request_id, "business": "acme", "kind": "words", "repo": "", "title": "A public ticket for ACME-21",
                "body": json.dumps(self.NEW if new is None else new), "paths": [], "size": 1, "agreement": "agreed", "decided_at": at,
                "source": {"intake_id": "e" * 32, "provenance": "lead_words", "quote": "A public ticket for ACME-21"},
                "target": "words", "key": f"plane/{tp.uid(21)}", "decision": "general"}

    def answered(self, p):
        return [(r["request_id"][0], r["rule"]) for r in p["lead_results"]]

    def asked(self, p):
        return [entry["key"] for entry in p["groom_general"]]

    def test_the_lead_is_asked_for_a_public_ticket_in_general_words(self):
        self.kept()
        item = tg.row(description_html=self.TEXT, key=KEY)
        p = self.plan(item, policy=self.public("start"))
        (entry,) = p["groom_general"]
        self.assertEqual((entry["key"], entry["repo"], entry["title"]), (f"plane/{item['id']}", "site", item["name"]))
        built = feed._Feed(fx.cfg(), None, p, (), NOW, True)
        self.assertEqual(([e["key"] for e in built.for_general()], built.for_words()), ([entry["key"]], []))
        self.assertIn("for_general", feed.MIRROR_ONLY, "never on the Status issue")
        with mock.patch.object(planner.groom_mod, "private_subject", return_value="a security finding"):
            self.assertEqual(self.asked(self.plan(item, policy=self.public("start"))), [], "its subject itself is private")
        self.kept("")
        self.assertEqual(self.asked(self.plan(item, policy=self.public("start"))), [])

    def test_its_words_are_filed_and_the_held_ones_are_not(self):
        self.kept()
        item = tg.row(description_html=self.TEXT, key=KEY)
        older = self.request(dict(self.NEW, title="An older text that nobody files any more"), "c" * 32, "2026-11-27T18:00:00Z")
        p = self.plan(item, policy=self.general("start"), requests=[older, self.request()])
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["public"], action["title"]), ("site", True, self.NEW["title"]))
        said = json.dumps(action)
        self.assertIn(self.NEW["what"], said)
        for held in ("parser", "People lose data", item["name"]):
            self.assertNotIn(held, action["title"] + action["body"], "not a word of the held ticket")
        self.assertNotIn("ACME-21", action["body"], "the link to it is on our tracker alone")
        self.assertEqual(self.answered(p), [("c", "general.filed"), ("d", "general.filed")])
        (note,) = [u for u in p["plane_updates"] if u["key"].startswith("publicfiled/")]
        self.assertIn(f"Title: {self.NEW['title']}", note["text"])
        self.assertEqual((self.said(p), self.asked(p)), ([], []))

    def test_one_that_is_not_clean_is_refused_and_asked_for_again(self):
        self.kept()
        for bad in (dict(self.NEW, what="It lost the end of 14 documents, and it should keep everything written."), dict(self.NEW, more="x"), "words",
                    dict(self.NEW, done_when="Everyone is happy with how the reader treats a document."), dict(self.NEW, what=self.NEW["what"] + " Lantern runs it.")):
            p = self.plan(tg.row(description_html=self.TEXT, key=KEY), policy=self.general("start"), requests=[self.request(bad)])
            self.assertEqual((self.filed(p), self.answered(p), len(self.asked(p))), ([], [("d", "general.refused")], 1), bad)

    def test_one_nothing_holds_any_more_is_answered_and_one_without_a_place_waits(self):
        self.kept("")
        p = self.plan(tg.row(22, key=KEY), policy=self.general("start"), requests=[self.request()])
        self.assertEqual(self.answered(p), [("d", "general.gone")])
        self.kept()
        item = tg.row(description_html=self.TEXT, key=KEY)
        with mock.patch.object(planner.publicguard, "find", side_effect=["", *["a private term"] * 9]):
            p = self.plan(item, policy=self.general("start"), requests=[self.request()])
        self.assertEqual((self.filed(p), self.answered(p)), ([], [("d", "general.gone")]), "the whole public text is still held to the private terms")
        with mock.patch.object(planner.groom_mod, "private_subject", return_value="a security finding"):
            p = self.plan(item, policy=self.general("start"), requests=[self.request()])
        self.assertEqual((self.filed(p), self.answered(p)), ([], [("d", "general.gone")]), "nor does a private subject go public in other words")
        p = self.plan(item, policy=self.general("start", per_day=0), requests=[self.request()])
        self.assertEqual((self.filed(p), self.answered(p), self.asked(p)), ([], [], []), "no room today: kept for the next tick, not written again")

    def drafted(self, *drafts, tracked=()):
        """The ledgers with a public draft for each (ref number, hours ago), and the Tracker's items (key, hours ago)."""
        self.gh.control_issues = [i for i in self.gh.control_issues if i["number"] not in (96, 97)]
        self.gh.state_issue("Plane", 97, [fx.comment(groom.draft_comment(tp.uid(n), f"ACME-{n}", self.backlog.cfg.control_repo, "propose", fx.TICK_RUN),
                                                                user=ACTIONS_BOT, at=fx.ago(hours=hours)) for n, hours in drafts])
        self.gh.state_issue(trackeritems.TITLE, 96, [
            fx.comment(trackeritems.comment("plane", "coordinator:general", fx.TICK_RUN, trackeritems.item(key, "ACME", "A title", "A text.", ["for:coordinator"]), "x"),
                       user=ACTIONS_BOT, at=fx.ago(hours=hours)) for key, hours in tracked])

    def listed(self, p):
        return {a["item"]["key"]: a["item"] for a in p["actions"] if a["type"] == "file_tracker_item" and a["source"] == "coordinator:general"}

    def test_the_first_ones_are_drafts_on_the_coordinators_lane(self):
        self.kept()
        item = tg.row(description_html=self.TEXT, key=KEY)
        for policy in (self.public("start"), self.general("start", "propose"), self.general("propose", "start")):
            p = self.plan(item, policy=policy, requests=[self.request()])
            self.assertEqual((self.filed(p), self.answered(p), self.asked(p)), ([], [("d", "general.drafted")], []))
            (draft,) = [u for u in p["plane_updates"] if u["key"].startswith("public/")]
            self.assertEqual(draft["lane"], "for:coordinator")
            for words in (f"Title: {self.NEW['title']}", self.NEW["what"], "`draft:clean`", "`draft:private`"):
                self.assertIn(words, draft["text"])
            self.assertEqual([a["mode"] for a in p["actions"] if a["type"] == "groom_public"], ["propose"])
        self.kept("")
        (action,) = self.filed(self.plan(tg.row(description_html=self.TEXT, key=KEY), policy=self.public("start")))
        self.assertTrue(action["public"], "every other public ticket goes as `public_mode` says")

    def test_a_draft_waits_for_the_switch_and_one_that_held_something_for_good(self):
        self.kept()
        self.drafted((21, 5))
        for policy, label, asked in ((self.general("start", "propose"), "draft:clean", 0), (self.general(), "draft:clean", 1), (self.general(), "draft:private", 0),
                                     (self.general("start", "propose"), "draft:private", 0)):
            item = tg.row(description_html=self.TEXT, key=KEY, labels=["for:coordinator", label])
            p = self.plan(item, policy=policy)
            self.assertEqual((self.filed(p), len(self.asked(p))), ([], asked), (policy.groom.general_mode, label))
            self.assertEqual([u for u in p["plane_updates"] if u.get("lane")], [], "it stays on that lane")
        p = self.plan(item, policy=self.general(), requests=[self.request()])
        self.assertEqual(self.filed(p), [], "a text sent for it all the same is not filed")
        for policy in (self.general(), self.general("start", "propose")):
            for requests in ([], [self.request()]):
                p = self.plan(tg.row(description_html=self.TEXT, key=KEY, labels=["draft:private"]), policy=policy, requests=requests)
                self.assertEqual((self.filed(p), self.asked(p), [u for u in p["plane_updates"] if u["key"].startswith("public/")]), ([], [], []), "nor off that lane")
        p = self.plan(tg.row(description_html=self.TEXT, key=KEY, labels=["for:coordinator", "draft:clean"]), policy=self.general(), requests=[self.request()])
        (action,) = self.filed(p)
        self.assertEqual(action["title"], self.NEW["title"])
        (note,) = [u for u in p["plane_updates"] if u["key"].startswith("publicfiled/")]
        self.assertEqual(note["lane"], "none")
        self.assertIn("groom.general_mode: start", note["text"])

    def rows(self, private=(), n=10):
        return [tg.row(k, description_html=self.TEXT, key=KEY, labels=["for:coordinator", "draft:private" if k in private else "draft:clean"])
                for k in range(30, 30 + n)]

    def test_ten_read_clean_are_said_once(self):
        self.kept()
        drafts = [(k, 5) for k in range(30, 40)]
        self.drafted(*drafts)
        policy = self.general("start", "propose")
        self.assertEqual(self.listed(self.plan(*self.rows(n=9), policy=policy)), {})
        ((key, item),) = self.listed(self.plan(*self.rows(), policy=policy)).items()
        self.assertEqual((key, item["labels"]), ("draftread/ready/first", ["for:coordinator"]))
        self.assertIn("groom.general_mode: start", item["text"])
        self.assertEqual(self.listed(self.plan(*self.rows(), policy=self.general())), {}, "nothing to say once it is switched")
        self.drafted(*drafts, tracked=[(key, 1)])
        self.assertEqual(self.listed(self.plan(*self.rows(), policy=policy)), {}, "said once")
        self.drafted(*drafts[:9])
        self.assertEqual(self.listed(self.plan(*self.rows(), policy=policy)), {}, "a label on an item nobody drafted counts for nothing")
        self.drafted(*drafts)
        self.kept("")
        self.assertEqual(self.listed(self.plan(*self.rows(), policy=policy)), {}, "nor does a draft of the other kind")

    def test_one_that_held_something_is_said_and_the_count_begins_anew(self):
        self.kept()
        policy, drafts = self.general("start", "propose"), [(k, 5) for k in range(30, 41)]
        self.drafted(*drafts)
        ((key, item),) = self.listed(self.plan(*self.rows([33], 11), policy=policy)).items()
        self.assertEqual(key, "draftread/found/ACME-33", "ten others were clean, and it says only this")
        self.assertIn("ACME-33", item["title"])
        self.drafted(*drafts, tracked=[(key, 3)])
        self.assertEqual(self.listed(self.plan(*self.rows([33], 11), policy=policy)), {}, "said once, and the ones drafted before it no longer count")
        self.assertEqual(self.listed(self.plan(*self.rows((), 11), policy=policy)), {}, "also when its label or its item is gone")
        self.drafted((33, 5), *[(k, 2) for k in range(30, 41) if k != 33], tracked=[(key, 3)])
        (key,) = self.listed(self.plan(*self.rows([33], 11), policy=policy))
        self.assertRegex(key, r"\Adraftread/ready/[0-9]{12}\Z", "ten drafted since")

    def test_nor_does_a_part_cut_from_it(self):
        self.kept()
        parent = tg.row(22, key=KEY, name="The whole, split by repository")
        part = tg.row(description_html=self.TEXT, key=splitparts.key(parent["id"], "site"))
        self.assertEqual([a["item"]["ref"] for a in self.filed(self.plan(parent, part, policy=self.public("start"))) if a["public"]], [])

    def test_any_other_items_go_as_before(self):
        for read, key in (("", KEY), ("lab", "ghost/5/author/1")):
            self.kept(read, key)
            (action,) = self.filed(self.plan(tg.row(description_html=self.TEXT, key=KEY), policy=self.public("start")))
            self.assertIs(action["public"], True)

    def test_moved_to_a_private_repository_it_goes_on(self):
        self.kept()
        (action,) = self.filed(self.plan(tg.row(key=KEY), policy=self.public("start")))
        self.assertEqual((action["repo"], action["public"]), ("app", False))


class GeneralWords(unittest.TestCase):
    HELD = "Orders on harbor-7 fail\nThe checkout at Brightwater timed out 14 times on 3 Dec; the log says `pool exhausted after wait`. Maria saw it first. Retries pile up when the pool is empty."
    NEW = {"title": "Give up cleanly when no connection is free", "what": "A request that finds every connection taken keeps trying and makes things worse. It should fail once, with a clear message.",
           "done_when": "A test takes every connection, sends one request, and sees one clear failure."}

    def test_what_code_finds(self):
        self.assertEqual(generalwords.problem(self.NEW, self.HELD, "site"), "")
        for more, why in (("It failed 9 times.", "a number"), ("It says 'x' in `code`.", "a quote"), ("See src/pool.", "a quote"), ("The pool.wait call.", "a quote"),
                          ("Brightwater saw it.", "a name"), ("A brightwater customer saw it.", "a name"), ("Ask Maria.", "a name"),
                          ("Then retries pile up when the caller waits.", "5 words in a row"), ("Retries  pile up, when the!", "5 words in a row")):
            self.assertIn(why, generalwords.problem(dict(self.NEW, what=self.NEW["what"] + " " + more), self.HELD, "site"), more)
        self.assertEqual(generalwords.problem(dict(self.NEW, title="Retries should pile up less in the API"), self.HELD), "", "four words, and no name")
        self.assertEqual(generalwords.problem(dict(self.NEW, title="Brightwater gives up cleanly"), self.HELD, "Brightwater"), "", "the public repository's own name")
        named = dict(self.NEW, title="What Maria saw gives up cleanly")
        self.assertNotIn("aria", generalwords.problem(named, self.HELD), "it never says the word")
        self.assertTrue(generalwords.problem(named, self.HELD, say=True).endswith(": maria"), "but to its writer")
        self.assertTrue(generalwords.problem(dict(self.NEW, title="Fewer retries pile up when the caller waits"), self.HELD, say=True).endswith(": retries pile up when the"))

    def test_the_shape(self):
        self.assertEqual(generalwords.parse(json.dumps(self.NEW)), self.NEW)
        for bad in (None, "[]", "{", {}, dict(self.NEW, x=""), dict(self.NEW, title=1), dict(self.NEW, title="Short"), dict(self.NEW, what="x" * 901), dict(self.NEW, title="Give up \u202ecleanly now"),
                    dict.fromkeys(generalwords.KEYS, "")):
            self.assertIsNone(generalwords.parse(bad), bad)


if __name__ == "__main__":
    unittest.main()
