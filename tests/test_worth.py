"""What a ticket is worth for its size (agentlib/worth.py), the owner's order
of the goals behind it, and the trial beside each start."""

import unittest
from datetime import date
from unittest import mock

import fake_github as fx


from agentlib import config, goalkeeper, goals, goalsdraft, planner, worth, workorder as wo

import test_groom as tg
import test_plane as tp
import test_work_order_tick as tw

ORDERED = tw.GOALS.replace('reviewed: "2026-11-29"\n', 'reviewed: "2026-11-29"\norder: [O1, G1]\n')


class Score(unittest.TestCase):
    """The research's own example: "more visitors pay" is the first goal and off track."""

    def setUp(self):
        self.rows = {"T2": worth.Worth("O1", "big", "M", True), "T3": worth.Worth("O1", "little", "S"), "T4": worth.Worth("upkeep", "some", "M", True),
                     "T5": worth.Worth("upkeep", "little", "S")}
        self.line = worth.Line(self.rows, {"T3": ["T2"]}, ("O1",), {"O1": "off"})

    def test_the_worked_example(self):
        self.assertEqual({ref: (self.line.value(ref), self.line.score(ref)) for ref in self.rows}, {"T2": (54, 27), "T3": (54, 54), "T4": (3, 1.5), "T5": (0.5, 0.5)})
        self.assertEqual(self.line.arrange(["T5", "T4", "T3", "T2"]), ["T3", "T2", "T4", "T5"])

    def test_upkeep_has_one_start_in_five_and_neither_lane_leaves_a_place_empty(self):
        rows = {f"G{n}": worth.Worth("O1", "big", "S", True) for n in range(6)} | {f"U{n}": worth.Worth("upkeep", "little", "L") for n in range(2)}
        line = worth.Line(rows, {}, ("O1",))
        self.assertEqual([r[0] for r in line.arrange(list(rows))], list("GGGGUGGU"))
        self.assertEqual([r[0] for r in line.arrange(list(rows), since_upkeep=4)], list("UGGGGUGG"), "counted on from the starts before")
        self.assertEqual([r[0] for r in line.arrange(["U0", "U1"])], ["U", "U"])

    def test_unknown_facts_no_goal_and_a_loop(self):
        line = worth.Line({"A": worth.Worth(), "B": worth.Worth("none", "", "S"), "C": worth.Worth("O1", "some", "S")}, {"A": ["B"], "B": ["A"]}, ())
        self.assertEqual((line.value("A"), line.value("B"), line.value("C"), line.value("not read")), (0.5, 0.5, 1.5, 0.5))

    def test_the_labels(self):
        self.assertEqual(worth.facts_in(["goal:O3", "Impact:Big", "size:m", "repo:app"]), worth.Worth("O3", "big", "M"))
        self.assertEqual(worth.facts_in(["goal:O3", "goal:O4", "impact:huge"]), worth.Worth(), "two answers are none")
        self.assertEqual(worth.labels_of("none", "", "S"), ["goal:none", "size:S"])
        self.assertEqual(worth.labels_of("O3", "huge", "S"), [])

    def test_proof_is_a_record_code_can_open(self):
        self.assertTrue(worth.has_proof("finding/0123456789abcdef/20261217", ""))
        self.assertTrue(worth.has_proof("", "It failed: https://github.com/acme/app/actions/runs/123."))
        self.assertFalse(worth.has_proof("schedule/retro/1/1", "Evidence: src/app.py:12, https://example.com/post"))


class Shares(unittest.TestCase):
    def test_whose_turn_by_the_shares(self):
        self.assertIn("6 of the 10 Claude runs on the shared plans in the last 3 hours were this company's (60%, on a share of 50%); the next start is "
                      "another company's, when it has one ready.", worth.shares_line(6, 4))
        self.assertTrue(worth.shares_line(2, 4).endswith("the next start is this company's."))
        self.assertIn("its share is lent. The other companies have 0 tickets waiting", worth.shares_line(6, 4, 0.5, 0))
        self.assertIn("this one starts nothing new on the shared plans. The other companies have 3 tickets", worth.shares_line(6, 4, 0.5, 3, worth.ON))
        self.assertIn("no Claude run", worth.shares_line(0, 0))

    def test_it_yields_only_over_its_share_and_only_to_work_waiting(self):
        self.assertTrue(worth.yields(6, 4, 0.5, 2))
        self.assertFalse(worth.yields(6, 4, 0.5, 0), "nobody waits: the share is lent")
        self.assertFalse(worth.yields(6, 4, 0.5, None), "a broker from before the counts")
        self.assertFalse(worth.yields(6, 4, 0.7, 2), "within its share")


class Order(unittest.TestCase):
    def test_goals_md_puts_the_goals_in_order_and_keeps_it(self):
        held = goals.parse(ORDERED)
        self.assertEqual((held.order, worth.weights(held.order)), (("O1", "G1"), {"O1": 4, "G1": 3}))
        self.assertEqual(goals.parse(goals.render(held)).order, ("O1", "G1"))
        self.assertEqual(goals.parse(tw.GOALS).order, (), "optional")
        for bad in ("[O9]", "[O1, O1]", "O1", "[N1]"):
            with self.assertRaises(goals.GoalsError, msg=bad):
                goals.parse(ORDERED.replace("[O1, G1]", bad))

    def test_the_owners_words_are_kept_and_a_drafted_change_clears_them(self):
        said = ORDERED.replace("order: [O1, G1]\n", 'order: [O1, G1]\ndecision: "2026-12-17, the owner: \\"goals in this order\\""\n')
        held = goals.parse(said)
        self.assertEqual(held.decision, '2026-12-17, the owner: "goals in this order"')
        self.assertEqual(goals.parse(goals.render(held)), held)
        made = goals.parse(goalsdraft.apply(goalsdraft.parse_edit('{"goals_edit": 1, "action": "order", "order": ["G1", "O1"]}'), said, date(2026, 12, 18)))
        self.assertEqual(made.decision, "", "a new yes: the words of the one before do not stand for it")
        with self.assertRaises(goals.GoalsError):
            goals.parse(said.replace('decision: "', 'decision: "' + "x" * 300))

    def test_the_owner_puts_them_in_order_by_a_drafted_change(self):
        edit = goalsdraft.parse_edit('{"goals_edit": 1, "action": "order", "order": ["G1", "O1"]}')
        made = goals.parse(goalsdraft.apply(edit, tw.GOALS, date(2026, 12, 18)))
        self.assertEqual((made.order, made.status), (("G1", "O1"), "approved"))
        self.assertIn("**Put the goals in order**, first one first: G1 `A company sees", goalsdraft.preview(edit, made))
        for bad in ('["N1"]', "[]", '"O1"', '["O1", "O1"]'):
            with self.assertRaises(goalsdraft.DraftError, msg=bad):
                goalsdraft.parse_edit('{"goals_edit": 1, "action": "order", "order": %s}' % bad)
        with self.assertRaises(goalsdraft.DraftError):
            goalsdraft.apply(goalsdraft.parse_edit('{"goals_edit": 1, "action": "order", "order": ["O7"]}'), tw.GOALS, date(2026, 12, 18))

    def test_the_goal_keepers_numbers_say_each_goals_state(self):
        today = {"objectives": [{"id": f"O{n}", "text": "x", "value": value, "target": 10, "gap": gap} for n, value, gap in ((1, 10, 0), (2, 9.5, 0.05), (3, 2, 0.8))]
                 + [{"id": "O4", "text": "x", "value": None, "why": "no number"}], "target": "", "why": "x"}
        self.assertEqual(goalkeeper.states("Digest\n\n" + goalkeeper.render(today)), {"O1": "met", "O2": "on", "O3": "off"})
        self.assertEqual(goalkeeper.states("| O1: x | 1 | met | 0 |"), {}, "only a goal keeper's digest")

    def test_the_switch(self):
        self.assertEqual(config.parse(fx.BUSINESS).worth, "unused")
        for said, held in (("trial", "trial"), ("decides", "decides"), ("true", "decides"), ("false", "unused")):
            self.assertEqual(config.parse(fx.BUSINESS + f"worth: {said}\n").worth, held)
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "worth: maybe\n")
        held = config.parse(fx.BUSINESS + "shares: decides\nshare: 60\n")
        self.assertEqual((held.shares, held.share_pct, config.parse(fx.BUSINESS).shares), ("decides", 60, "unused"))
        for bad in ("share: 0\n", "share: 100\n", "shares: maybe\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(fx.BUSINESS + bad)


class Trial(tw.StartLine):
    ready = tw.StartLine.ready

    def tick(self, worth_=None, text=tw.GOALS):
        self.cfg = tp.cfg(tp.PLANE + (f"\nworth: {worth_}\n" if worth_ else ""))
        self.ready(7, 8, 9)
        rows = [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None, labels=labels)
                for n, labels in ((7, ["goal:upkeep", "impact:little", "size:S"]), (8, ["goal:O1", "impact:some", "size:S"]), (9, ["goal:O1", "impact:big", "size:S"]))]
        with mock.patch.object(goals, "load", return_value=goals.parse(text)), mock.patch.object(planner._Planner, "recent_digests", lambda self: []):
            p = self.plan(*rows)
        return p, [a for a in p["actions"] if a["type"] == "work"]

    def test_the_trial_decides_nothing_and_says_what_it_would_have_started(self):
        plain = [a["issue"] for a in self.tick()[1]]
        self.setUp()
        p, works = self.tick("trial")
        self.assertEqual([a["issue"] for a in works], plain, "the same starts")
        self.assertEqual(works[0]["worth"], "Worth trial: started ACME-7 (0.5), by worth ACME-9 (4.5).")
        self.assertTrue(any(line.startswith("Worth trial: ") for line in p["groom_report"]), p["groom_report"])

    def test_over_its_share_with_work_waiting_elsewhere_it_starts_nothing_on_the_shared_plans(self):
        found, plain = {}, planner.build_plan
        for waiting in (3, 0):
            self.setUp()
            self.cfg = tp.cfg(tp.PLANE + "\nshares: decides\n")
            self.ready(7, 8)
            rows = [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None) for n in (7, 8)]
            with mock.patch.object(planner._Planner, "share_counts", lambda self_: (9, 2)), \
                    mock.patch.object(planner, "build_plan", lambda *a, **k: plain(*a, **{**k, "others_ready": waiting})):
                p = self.plan(*rows)
            found[waiting] = p
        works = lambda p: [a for a in p["actions"] if a["type"] == "work" and (a.get("family") or "claude") == "claude"]  # noqa: E731
        self.assertEqual(works(found[3]), [], "another company waits: no new start on the shared Claude plans")
        self.assertTrue(any("starts nothing new on the shared plans" in line for line in found[3]["groom_report"]), found[3]["groom_report"])
        self.assertTrue(works(found[0]), "nobody else waits: its share is lent")
        self.assertGreaterEqual(found[3]["ready_waiting"], 1)

    def test_deciding_without_the_owners_order_it_stays_a_trial(self):
        _p, works = self.tick("decides")
        self.assertEqual(works[0]["issue"], 507)
        self.assertIn("worth", works[0])

    def test_deciding_with_the_goals_in_order_it_decides(self):
        _p, works = self.tick("decides", ORDERED)
        self.assertEqual([a["issue"] for a in works], [509, 508, 507][:len(works)])
        self.assertNotIn("worth", works[0])
        self.assertTrue(works[0]["why_next"].startswith("Next because it is worth the most for its size of what is ready."))

    def test_deciding_it_says_for_a_while_what_the_order_before_it_would_have_started(self):
        self.cfg = tp.cfg(tp.PLANE + '\nworth: decides\nworth_compare_until: "2099-01-01"\n')
        self.ready(7, 8, 9)
        rows = [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None, labels=labels)
                for n, labels in ((7, ["goal:upkeep", "impact:little", "size:S"]), (8, ["goal:O1", "impact:some", "size:S"]), (9, ["goal:O1", "impact:big", "size:S"]))]
        with mock.patch.object(goals, "load", return_value=goals.parse(ORDERED)), mock.patch.object(planner._Planner, "recent_digests", lambda self: []):
            p = self.plan(*rows)
        works = [a for a in p["actions"] if a["type"] == "work"]
        self.assertEqual(works[0]["issue"], 509)
        self.assertEqual(works[0]["worth"], "Worth decides: started ACME-9 (18); the order before worth: ACME-7 (0.5).")
        self.assertTrue(any(line.startswith("Worth decides: ") for line in p["groom_report"]), p["groom_report"])
        self.cfg = tp.cfg(tp.PLANE + '\nworth: decides\nworth_compare_until: "2020-01-01"\n')
        with mock.patch.object(goals, "load", return_value=goals.parse(ORDERED)), mock.patch.object(planner._Planner, "recent_digests", lambda self: []):
            p = self.plan(*rows)
        self.assertNotIn("worth", [a for a in p["actions"] if a["type"] == "work"][0], "after the day, no comparison")

    def test_digests_that_cannot_be_read_never_leave_the_order_half_built(self):
        # 2026-12-19 20:39 UTC (run 50534698285): the goal keeper's digests could not be read in a phase that goes
        # on past its errors; the order was kept without its worth and start_new_work crashed the whole Plan.
        from agentlib.github import GitHubError

        def unreadable(self_):
            raise GitHubError(502, "GET", "issues", "Bad Gateway")

        self.cfg = tp.cfg(tp.PLANE + "\nworth: decides\n")
        self.ready(7, 8, 9)
        rows = [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None, labels=labels)
                for n, labels in ((7, ["goal:upkeep", "impact:little", "size:S"]), (8, ["goal:O1", "impact:some", "size:S"]), (9, ["goal:O1", "impact:big", "size:S"]))]
        with mock.patch.object(goals, "load", return_value=goals.parse(ORDERED)), mock.patch.object(planner._Planner, "recent_digests", unreadable):
            p = self.plan(*rows)
        works = [a for a in p["actions"] if a["type"] == "work"]
        self.assertTrue(works, "work starts")
        self.assertEqual(works[0]["issue"], 509, "by worth, the goals weighed by the owner's order alone")
        self.assertEqual([a["issue"] for a in works], [509, 508, 507][:len(works)])
        self.assertTrue(any("goal keeper's digests could not be read (502)" in w for w in p["warnings"]), p["warnings"])

    def test_an_order_is_kept_only_whole(self):
        # One error part way through building the order (not GitHub's: nothing catches it there) keeps nothing;
        # the next ask on the same planner builds it again, whole, with its worth.
        self.cfg = tp.cfg(tp.PLANE + "\nworth: decides\n")
        self.ready(7, 8, 9)
        rows = [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None, labels=labels)
                for n, labels in ((7, ["goal:upkeep", "impact:little", "size:S"]), (8, ["goal:O1", "impact:some", "size:S"]), (9, ["goal:O1", "impact:big", "size:S"]))]
        kept, real_run = [], planner._Planner.run

        def run(self_, *args, **kwargs):
            kept.append(self_)
            return real_run(self_, *args, **kwargs)

        with mock.patch.object(goals, "load", return_value=goals.parse(ORDERED)), mock.patch.object(planner._Planner, "recent_digests", lambda self_: []), \
                mock.patch.object(planner._Planner, "run", run):
            self.plan(*rows)
            (made,) = kept
            for name in ("_work_order", "_worth", "_worth_order", "_plain_order"):
                made.__dict__.pop(name, None)
            real_line, calls = worth.Line, []

            def once(*args, **kwargs):
                calls.append(1)
                if len(calls) == 1:
                    raise ValueError("a goal the keeper's digest names twice")
                return real_line(*args, **kwargs)

            with mock.patch.object(planner.worth_mod, "Line", once):
                with self.assertRaises(ValueError):
                    made.work_order()
                self.assertFalse("_work_order" in made.__dict__, "nothing kept half-built")
                self.assertFalse("_worth" in made.__dict__, "no worth from the attempt that failed")
                order = made.work_order()
            self.assertIs(made.work_order(), order, "kept once it is whole")
            self.assertTrue("_worth" in made.__dict__, "kept with its worth")
            facts = {(f"r{n}", n): fact for n, fact in enumerate(order.facts.values())}
            self.assertEqual(sorted(made.by_worth(order, facts)), sorted(facts), "by_worth reads the worth it was kept with")

    def test_a_persons_urgent_still_goes_before_worth_and_their_low_after(self):
        rows = {f.ref: f for f in (wo.Facts("A-1", priority="urgent"), wo.Facts("A-2"), wo.Facts("A-3", priority="high"), wo.Facts("A-4", priority="low"))}
        made = wo.Order("2026-12-17", rows, {}, score={"A-1": 0.5, "A-2": 9, "A-3": 1, "A-4": 99}.get)
        self.assertEqual(sorted(rows, key=lambda r: made.key(rows[r])), ["A-1", "A-2", "A-3", "A-4"])


class NotReadYet(unittest.TestCase):
    """Worth decides before the lead has read every ticket: the marks people gave still count."""

    def order(self, worths):
        rows = {f.ref: f for f in (wo.Facts("A-1", number=1), wo.Facts("A-2", priority="high", number=2), wo.Facts("A-3", priority="medium", number=3),
                                   wo.Facts("A-4", number=4), wo.Facts("A-5", priority="low", number=5))}
        waits = {"A-2": ["A-4"]}
        line = worth.Line(worths, wo.Order("2026-12-18", rows, waits).waiting, ("O1",))
        made = wo.Order("2026-12-18", rows, waits, score=line.score, known=line.known)
        return rows, made, sorted(rows, key=lambda r: made.key(rows[r]))

    def test_with_no_worth_read_the_order_is_the_one_before(self):
        rows, made, got = self.order({})
        before = wo.Order("2026-12-18", rows, {"A-2": ["A-4"]})
        self.assertEqual(got, sorted(rows, key=lambda r: before.key(rows[r])))
        self.assertEqual(got, ["A-2", "A-4", "A-3", "A-1", "A-5"], "a blocker keeps its lift")
        self.assertIn("it is marked high", made.why(rows["A-2"]))

    def test_one_that_was_read_goes_by_its_worth(self):
        rows, made, got = self.order({"A-1": worth.Worth("O1", "big", "S", True)})
        self.assertEqual(got, ["A-1", "A-2", "A-4", "A-3", "A-5"])
        self.assertIn("worth the most for its size", made.why(rows["A-1"]))


for _name in [name for name in dir(tw.StartLine) if name.startswith("test_")]:
    if _name not in vars(Trial):
        setattr(Trial, _name, None)


if __name__ == "__main__":
    unittest.main()
