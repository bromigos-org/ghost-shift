"""A ready patch for a file a person closed for the ticket: its wait says who
closed it, and the owner is told once, in the day's one question
(agentlib/ownermerge.py; docs/how-it-works.md, "A ready patch for a part a
ghost may not change"). Before 2026-12-25 it said VECTOR would open the file,
which it may not, and nobody was told. No network."""

import unittest
from unittest import mock

import fake_github as fx
import test_owner_merge as om
import test_patch_goes_on as pg
from agentlib import feed, ownermerge, planner, trackeritems

TRACKED = pg.BUSINESS + pg.TRACKER_BUSINESS[pg.TRACKER_BUSINESS.index("tickets:"):]
FILE, LINE = pg.CLOSED, f"agent-may-not-edit: {pg.CLOSED}"
PATTERN = f"agent-may-not-edit: {pg.CLOSED[:-4]}*"          # a line may close more than one file


class Told(unittest.TestCase):
    def tick(self, said=(LINE,), author=fx.OWNER, days=None, **kw):
        """`Goes.tick` with a person's comments on the ticket, and the question filed `days` ago."""
        real = pg.lead_plan

        def plan(gh, *args, **more):
            gh.items["control"][-1]["comments"] = len(said)
            gh.opt_comments[("control", 7)] = [fx.opt_comment(text, author=author) for text in said]
            if days is not None:
                made = trackeritems.item(ownermerge.key_of((fx.NOW - fx.timedelta(days=days)).date()), "BROMI", "x", self.text, ["needs-owner"])
                gh.state_issue("Tracker", 8, [fx.comment(trackeritems.comment("plane", "coordinator:stall", fx.TICK_RUN, made, "filed"), user=fx.ACTIONS_BOT, at=fx.ago(hours=1))])
            return real(gh, *args, **more)
        t = self.t = pg.Goes()
        with mock.patch.object(pg, "lead_plan", plan):
            t.tick(left=(FILE,), text=TRACKED, **kw)
        return t

    def asked(self):
        return [a["item"] for a in self.t.p["actions"] if a["type"] == "file_tracker_item" and ownermerge.is_question(a["item"]["key"])]

    def test_its_wait_says_who_and_the_owner_is_told(self):
        ((kind, why),) = self.tick().waits()
        self.assertEqual(kind, "needs-file")
        self.assertIn(f"{FILE}: {fx.OWNER} closed it for this ticket", why)
        self.assertIn("the owner is told once", why)
        self.assertNotIn("VECTOR opens", why)
        (item,) = self.asked()
        self.assertEqual(item["labels"], ["needs-owner"])
        self.assertTrue(item["title"].startswith(f"{fx.OWNER} closed a file this change needs: "), item["title"])
        self.assertIn(f"`{LINE}`", item["text"])
        self.assertIn("no file is opened by it", item["text"])
        self.assertEqual(ownermerge.files_in(item["text"]), [("control", 7, 12, FILE)])
        self.assertEqual(self.t.kinds("work", "review", "merge"), [], "nothing starts, and nothing is reviewed by halves")

    def test_a_pattern_closes_each_file_it_matches(self):
        ((_kind, why),) = self.tick(said=(PATTERN,)).waits()
        self.assertIn(f"{FILE}: {fx.OWNER} closed it for this ticket", why)
        self.assertEqual(ownermerge.files_in(self.asked()[0]["text"]), [("control", 7, 12, FILE)], "the file it waits for, not the pattern")

    def test_once_for_each_ticket_and_file(self):
        self.tick()
        self.text = self.asked()[0]["text"]
        for days in (0, 3):
            ((_kind, why),) = self.tick(days=days).waits()
            self.assertEqual(self.asked(), [], days)
            self.assertIn("the owner is told once", why)
        self.text = self.text.replace(" issue 7 ", " issue 8 ")
        self.tick(days=0)
        self.assertEqual(self.asked(), [], "today's question is asked: it goes into tomorrow's")
        self.tick(days=3)
        self.assertEqual(len(self.asked()), 1)

    def test_nobody_closed_it(self):
        for kw in ({"said": ()}, {"author": "stranger"}, {"said": ("agent-may-not-edit: docs/other.md",)}):
            with self.subTest(kw):
                ((_kind, why),) = self.tick(**kw).waits()
                self.assertIn("VECTOR opens the file", why)
                self.assertEqual((self.asked(), [c["open_path"] for c in self.t.p["unstick_queue"]]), ([], [FILE]))


class Question(unittest.TestCase):
    def file(self, pr=12, path=FILE):
        return ownermerge.closed_file("control", 7, {"number": pr, "title": f"Change {pr}"}, "https://git.example/control/issues/7", path, "somebody")

    def test_beside_the_changes_it_is_one_question(self):
        title, text, taken = ownermerge.question([om.a_change(13)], [self.file()])
        self.assertEqual((title, [c["pr"] for c in taken]), (ownermerge.question([om.a_change(13)])[0], [13]))
        self.assertEqual((ownermerge.changes_in(text), ownermerge.files_in(text)), ([("control", 0, 13, om.SHA)], [("control", 7, 12, FILE)]))
        self.assertIn("\n\n2. Change 12\n", text)
        self.assertEqual(ownermerge.files_in(ownermerge.question([om.a_change(13)])[1]), [])

    def test_as_many_as_fit_each_with_its_line(self):
        many = [self.file(n, "a/" * 140 + f"{n}.py") for n in range(1, 60)]
        for changes in ([], [om.a_change(99)]):
            _title, text, _taken = ownermerge.question(changes, many)
            told = ownermerge.files_in(text)
            self.assertEqual([t[2] for t in told], list(range(1, len(told) + 1)))
            self.assertEqual(text.count("What it waits for: "), len(told))
            self.assertTrue(1 < len(told) < 59, len(told))

    def test_it_is_over_with_the_line_or_the_pull_request(self):
        gh = fx.FakeGitHub()
        gh.add_repo("control")
        gh.add_issue("control", 7)
        pull = gh.add_pull("control", 12, 7)
        p = planner._Planner.__new__(planner._Planner)
        p.gh, p.cfg, p.open_issues, p.stall_item_reads, p.pull_facts = gh, om.CFG, {"control": {7: gh.items["control"][0]}}, 0, {}
        p.tracker_lines = trackeritems.lines([om.filed(om.TODAY, ownermerge.question([], [self.file()])[1])], fx.ACTIONS_BOT)
        row = {"id": "00000000-0000-4000-8000-000000000001", "project_id": "00000000-0000-4000-8000-000000000002", "key": ownermerge.key_of(om.TODAY)}
        for line in (LINE, PATTERN):
            gh.opt_comments[("control", 7)] = [fx.opt_comment(line)]
            self.assertIsNone(p.owner_question_over(row, "", "group:completed"), "it waits")
        gh.opt_comments[("control", 7)] = []
        self.assertIn("goes on by itself", p.owner_question_over(row, "", "group:completed")["text"])
        gh.opt_comments[("control", 7)] = [fx.opt_comment(LINE)]
        pull.update(state="closed")
        over = p.owner_question_over(row, "", "group:completed")
        self.assertEqual((over["state"], "closed without a merge" in over["text"]), ("group:cancelled", True))


class Elsewhere(unittest.TestCase):
    """What else says who has it: the stall report and the status feed."""

    def test_neither_says_vector_opens_it(self):
        ((_kind, why),) = Told().tick().waits()
        plan = planner._Planner.__new__(planner._Planner)
        plan.stall_seen, plan.active_work, plan.active_review = {}, set(), set()
        for wait, person in ((why, True), (f"{FILE}: it is a closed engine file", False)):
            by = plan.stall_mover("control", 7, 12, set(), {("control", 12): {"kind": "needs-file", "why": wait}})
            self.assertEqual("the person who closed" in by, person, by)
            f = feed._Feed.__new__(feed._Feed)
            f.plan, f.triage = {"unstick": {"day": {}}}, {}
            entry = {"repo": "control", "issue": 7, "kind": "needs-file", "why": wait, "plain": "Needs a file opened."}
            f.decider(entry)
            self.assertEqual((FILE in entry["plain"], "a person closed" in entry["plain"], "VECTOR opens" in entry["plain"]), (True, person, not person), entry["plain"])


if __name__ == "__main__":
    unittest.main()
