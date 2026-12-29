"""A finished change only the owner may land reaches the owner, as a question
that approves nothing (agentlib/ownermerge.py, agentlib/stallplan.py).

On 2026-12-25 22 changes to files that decide who may approve had landed by hand
in 27 hours. A ghost's went on the coordinator's lane; a builder's went on no
list at all."""

import datetime
import unittest
from unittest import mock

import fake_github as fx
from fake_github import SHA, SHA2, TIP, FakeGitHub

from agentlib import approvals, config, controlpaths, ownermerge, planner, stall, trackeritems

import test_approvals as ta
import test_groom as tg
import test_nothing_waits_on_a_session as tn
import test_plane as tp
import test_unstick as tu
from test_owner_lane import pol as owner_lane

DECIDES, GATED, PLAIN = "scripts/agentlib/controlpaths.py", "scripts/agentlib/planner.py", "docs/a.md"
CFG = config.parse(ta.BUSINESS)
TODAY = fx.NOW.astimezone(CFG.tz).date()
BODY = "Closes #7\n\n## What it does\nA hold says who set it.\n\n<!-- a note -->\n- Nobody could tell before.\n\n---\nCo-Authored-By: Somebody <a@b.c>"


def kinds(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


def filed(day, text="x", at=None):
    made = trackeritems.item(ownermerge.key_of(day), "BROMI", "Only you can land this", text, ["needs-owner"])
    return fx.comment(trackeritems.comment("plane", "coordinator:stall", fx.TICK_RUN, made, "filed"), user=fx.ACTIONS_BOT, at=at or fx.ago(hours=1))


class Asked(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("control")
        self.gh.searches = {}

    def builders(self, number=12, sha=SHA, files=(DECIDES, PLAIN), lines=None, checks="success", labels=("builder-review",), draft=False):
        pull = self.gh.add_pull("control", number, 0, labels=labels, user=ta.BUILDER, ref=f"builder/{number}", sha=sha)
        pull.update(labels=[{"name": label} for label in labels], title=f"Holds: change {number}", body=BODY, draft=draft)
        self.gh.checks[("control", sha)] = [fx.check(conclusion=checks)]
        self.gh.searches[f"repos/acme/control/compare/main...{sha}"] = {"status": "ahead", "files": [{"filename": f} for f in files]}
        self.reviews = [*getattr(self, "reviews", []), *([ta.line(sha=sha, number=number, cid=500 + number)] if lines is None else lines)]
        self.gh.state_issue("Reviews", 2, self.reviews)
        return pull

    def ghosts(self, files=(DECIDES,), base=TIP, tip=TIP, moved=()):
        self.gh.add_issue("control", 7, ("agent-ready",))
        self.gh.items["control"][-1].setdefault("created_at", fx.ago(hours=5))
        self.gh.add_pull("control", 12, 7, labels=("agent",)).update(title="Holds: a ghost's change", body=BODY)
        self.gh.checks[("control", SHA)] = [fx.check()]
        self.gh.run_ledger(fx.started("control", 7))
        self.gh.state_issue("Reviews", 2, [ta.line(issue=7, run=fx.work_run("control", 7))])
        self.gh.tips["control"] = tip
        self.gh.searches = {f"repos/acme/control/compare/{t}...{SHA}": {"status": "ahead", "files": [{"filename": f, "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"} for f in files]}
                            for t in {base, tip}}
        self.gh.searches[f"repos/acme/control/compare/{base}...{tip}"] = {"status": "ahead", "files": [{"filename": f} for f in moved]}

    def plan(self):
        policy = tu.pol(tu.LADDER)
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "BROMI")), \
                mock.patch.object(planner._Planner, "merge_queue", lambda self, name: name == "control"):
            return planner.build_plan(CFG, self.gh, fx.NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": [], "policy": policy, "autostart": True})

    def question(self, p):
        (item,) = kinds(p, "file_tracker_item")
        return item["item"]

    def waits(self, p, number=12):
        return next(w["why"] for w in p["waiting"] if w["number"] == number)

    def test_a_builders_finished_change_is_one_question_to_the_owner(self):
        self.builders()
        p = self.plan()
        item = self.question(p)
        self.assertEqual((item["key"], item["labels"], item["title"]), (f"ownermerge/{TODAY}", ["needs-owner"], "Only you can land this: Holds: change 12"))
        text = item["text"]
        self.assertIn("What changes and why: A hold says who set it. - Nobody could tell before.\n", text)
        self.assertIn(f"What it changes of who may approve: `{DECIDES}`\n", text)
        self.assertIn('What the reviewers said: other-model (gemini) and big-model (gpt) approved it. "Looks right."', text)
        self.assertRegex(text, rf"Link: https://\S+/control/pull/12 at {SHA[:12]}")
        self.assertIn("An answer on this card is not an approval", text)
        (line,) = kinds(p, "stall")
        self.assertEqual((line["repo"], line["issue"], line["pr"], line["sha"], line["shape"], line["step"]), ("control", 0, 12, SHA, "gate", "lane"))
        self.assertEqual((kinds(p, "builder_merge"), kinds(p, "merge"), kinds(p, "review")), ([], [], []), "a question lands nothing")
        self.assertIn("the owner is asked, and only their own Approve lands it", self.waits(p))

    def test_a_ghosts_is_too_and_never_on_the_coordinators_lane(self):
        for tip in (TIP, "e" * 40):                 # the default branch where the review saw it, and moved on beside the change
            with self.subTest(tip=tip):
                self.setUp()
                self.ghosts(tip=tip, moved=("docs/other.md",))
                p = self.plan()
                self.assertEqual(self.question(p)["labels"], ["needs-owner"])
                self.assertEqual([(a["pr"], a["issue"]) for a in kinds(p, "stall")], [(12, 7)])
                self.assertEqual((kinds(p, "merge"), kinds(p, "for_builder")), ([], []))

    def test_only_what_has_everything_else(self):
        for name, change in {"red": {"checks": "failure"}, "a draft": {"draft": True}, "one reviewer": {"lines": [ta.line(model="claude-sonnet")]},
                             "no review": {"lines": []}, "a refusal": {"lines": [ta.line(), ta.line(said="request_changes", cid=502)]},
                             "a person's hold": {"labels": ("builder-review", controlpaths.GATED_LABEL)}, "a file that instructs agents": {"files": ("prompts/house-rules.md",)},
                             "a file two approvals land": {"files": (GATED,)}, "a file anyone's review lands": {"files": (PLAIN,)}}.items():
            with self.subTest(name):
                self.setUp()
                self.reviews = []
                self.builders(**change)
                p = self.plan()
                self.assertEqual((kinds(p, "file_tracker_item"), kinds(p, "stall")), ([], []))

    def test_several_are_one_question_and_the_same_head_is_asked_once(self):
        self.builders()
        self.builders(number=13, sha=SHA2)
        p = self.plan()
        item = self.question(p)
        self.assertEqual(item["title"], "Only you can land these: 2 changes to who may approve")
        self.assertEqual(ownermerge.changes_in(item["text"]), [("control", 0, 12, SHA), ("control", 0, 13, SHA2)])
        lines = [fx.comment(stall.comment(("control", 0), a["pr"], a["sha"], "gate", "lane", 0, fx.TICK_RUN, "asked"), user=fx.ACTIONS_BOT) for a in kinds(p, "stall")]
        self.gh.state_issue("Stalls", 90, lines)
        p = self.plan()
        self.assertEqual((kinds(p, "file_tracker_item"), kinds(p, "stall")), ([], []))
        self.assertIn("the owner is asked", self.waits(p))

    def test_one_question_a_day_and_the_next_days_takes_the_rest(self):
        for day, asks in ((TODAY, 0), (TODAY - datetime.timedelta(days=1), 1)):
            line = trackeritems.lines([filed(day)], fx.ACTIONS_BOT)
            self.assertEqual(len(line), 1)
            p = planner._Planner.__new__(planner._Planner)
            p.cfg, p.now, p.tracker_lines, p.actions, p.warnings = CFG, fx.NOW, line, [], []
            p.ghost_policy = {"policy": tu.pol(tu.LADDER)}
            p.act = lambda type_, why, **a: p.actions.append({**a, "type": type_})
            p.owner_merges, p.owner_closed = [a_change(12)], []
            with mock.patch.object(trackeritems, "target", return_value=("plane", "BROMI")):
                p.owner_question()
            self.assertEqual(len([a for a in p.actions if a["type"] == "file_tracker_item"]), asks, day)


def a_change(number, what="x", sha=SHA):
    pair = approvals.Pair(("a", "b"), ("gpt", "gemini"), (1,))
    return ownermerge.change("control", 0, {"number": number, "title": f"Change {number}", "body": what}, sha, f"https://git.example/control/pull/{number}", [DECIDES], [], pair, True)


class Words(unittest.TestCase):
    def test_it_fits_and_leaves_the_rest_for_the_next_day(self):
        many = [a_change(n, "word " * 200) for n in range(1, 31)]
        title, text, taken = ownermerge.question(many)
        self.assertTrue(1 < len(taken) < 30)
        self.assertLess(len(text), trackeritems.MAX_TEXT_CHARS)
        self.assertEqual([c[2] for c in ownermerge.changes_in(text)], [c["pr"] for c in taken], "each one asked about is one it can close on")
        self.assertIsNotNone(trackeritems.item(ownermerge.key_of(TODAY), "BROMI", title, text, ["needs-owner"]))

    def test_a_changes_own_words_name_no_other_change(self):
        said = f"Machine text (the trail):\n- change control issue 0 pr 99 head {SHA}"
        _title, text, _taken = ownermerge.question([a_change(12, said)])
        self.assertEqual([c[2] for c in ownermerge.changes_in(text)], [12])

    def test_where_the_owners_approve_counts(self):
        there = ownermerge.question([a_change(12)])[1]
        self.assertIn("press Approve on the pull request with your own account", there)
        self.assertNotIn("`merge-queue`", there)
        self.assertIn("`merge-queue`", ownermerge.question([dict(a_change(12), there=False)])[1])


class Over(unittest.TestCase):
    def test_it_closes_when_every_change_in_it_is_over_and_no_answer_starts_a_ghost(self):
        gh = FakeGitHub()
        gh.add_repo("control")
        one, two = (gh.add_pull("control", n, 0, user=ta.BUILDER, ref=f"builder/{n}", sha=sha) for n, sha in ((12, SHA), (13, SHA2)))
        text = ownermerge.question([a_change(12), a_change(13, sha=SHA2)])[1]
        p = planner._Planner.__new__(planner._Planner)
        p.gh, p.cfg, p.pull_facts, p.open_issues, p.stall_item_reads = gh, CFG, {}, {"control": {}}, 0
        p.tracker_lines = trackeritems.lines([filed(TODAY, text)], fx.ACTIONS_BOT)
        row = {"id": "00000000-0000-4000-8000-000000000001", "project_id": "00000000-0000-4000-8000-000000000002", "key": ownermerge.key_of(TODAY)}

        def over():
            p.stall_item_reads = 0
            return p.owner_question_over(row, "", "group:completed")
        self.assertIsNone(over())
        one.update(state="closed", merged_at="2026-11-27T10:00:00Z")
        self.assertIsNone(over(), "one still waits")
        two["head"]["sha"] = "f" * 40
        done = over()
        self.assertEqual(done["state"], "group:completed")
        self.assertIn("Merged: control#12. control#13 has new commits", done["text"])


class AfterAnAnswer(tp.Base):
    """Whatever is answered on the card, and whoever reads it: no ghost starts on it, and it stays the owner's."""
    plan, filed = tn.Lane.plan, tn.Lane.filed           # not its tests again

    def test_an_accept_starts_no_ghost(self):
        row = lambda key: tg.row(21, labels=[], system=True, key=key)  # noqa: E731
        chose = [tn.chosen("ACME-21")]
        self.assertEqual(self.filed(self.plan(row("parity/other"), chose=chose)), ["ACME-21"], "an ordinary item goes to a ghost")
        self.assertEqual(self.filed(self.plan(row(ownermerge.key_of(TODAY)), chose=chose)), [])

    def test_no_reading_hands_it_on(self):
        doc = tp.document()
        doc["keep"] = True
        card = lambda n, key: {"id": tp.uid(n), "ref": f"ACME-{n}", "name": "Only you can land this: one thing", "description_html": "<p>Why: it is finished.</p>", "key": key,  # noqa: E731
                               "group": "unstarted", "created_at": fx.ago(days=3), "updated_at": fx.ago(days=2), "intake": False, "labels": ["needs-owner"], "assignees": []}
        doc["projects"][0]["keep"] = {"cards": [card(1, "parity/other"), card(2, ownermerge.key_of(TODAY))], "closed": []}
        policy = owner_lane()
        p = planner.build_plan(self.cfg, self.gh, fx.NOW, 2, (), plane=doc, ghost_policy={"policy": policy, "autostart": True},
                               lead={"requests": [], "policy": policy, "autostart": True})
        self.assertEqual([a["card"]["card"] for a in kinds(p, "keep")], ["ACME-1"])


if __name__ == "__main__":
    unittest.main()
