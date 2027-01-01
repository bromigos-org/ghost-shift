"""Nothing a scheduled run on the lab forge asks for is lost without a word
(agentlib/filingreceipt.py, filedplan.py; docs/schedules.md)."""
import os
import tempfile
import types
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import lead_tick
import plan
from agentlib import filingreceipt, markers, planner, schedules, trackeritems
from agentlib.github import GitHubError
from test_tracker_items import SCHEDULE, cfg

ENGINE, HERE, THERE = "example-engine", 100431, 77


def chain(receipt, run=812, name="brief", over=timedelta(hours=2), start="st-" + "1" * 32, state="over"):
    ended = markers.iso(NOW - over) if over is not None else None
    return {"start": start, "kind": "schedule", "name": f"schedule {name}", "state": state, "created_at": markers.iso(NOW - timedelta(hours=3)), "over_at": ended,
            "steps": [{"step": "prepare", "run": "810", "why": None}, {"step": "file", "run": str(run), "why": receipt}]}


class Side:
    def __init__(self, *issues):
        self.issues, self.asked = {issue["number"]: issue for issue in issues}, []

    def issue(self, owner, repo, number):
        self.asked.append(number)
        if number not in self.issues:
            raise GitHubError(404, "GET", f"issue {number}", "Not Found")
        return self.issues[number]


class TheTick(unittest.TestCase):
    """A tick on the forge. `FakeGitHub` stands for the client it reads its own side with."""
    def setUp(self):
        self.gh = FakeGitHub()
        self.brief = schedules.parse("brief", SCHEDULE.format(may_file=10))

    def digest(self, number, n=1, run=812, user=ENGINE, created=None):
        wanted = [{"title": f"{word} needs a look", "text": "Plain text.", "labels": [], "assignee": ""}
                  for word in ("Pricing page", "Backup of the store", "Login screen", "Search index", "Video player", "Mail relay", "Phone widget", "Release notes",
                               "Billing export", "Map tiles", "Voice sample", "Family calendar")[:n]]
        return {"number": number, "user": {"login": user}, "body": "The brief.\n\n---\n" + trackeritems.block("brief", run, wanted), "labels": [{"name": "digest"}],
                "created_at": created or markers.iso(NOW - timedelta(hours=2)), "state": "closed"}

    def listed(self, *issues):
        for issue in issues:
            self.gh.digest(issue["number"], "brief", body=issue["body"], user=issue["user"]["login"], created=issue["created_at"])

    def plan(self, chains, forge=Side(), github=Side(), **more):
        filed = filingreceipt.Filed(chains, {"forge": forge, "github": github}, {"forge": ENGINE, "github": ACTIONS_BOT}, **more)
        found = planner.build_plan(cfg(), self.gh, NOW, 2, [self.brief], filed=filed)
        acts = [a for a in found["actions"] if a["type"] == "file_tracker_item"]
        return [a for a in acts if a["source"] == "schedule:brief"], [a for a in acts if a["source"] == "coordinator:filing"], found

    def test_a_digest_where_the_tick_looks_is_taken_up_once_and_nothing_is_said(self):
        self.listed(self.digest(HERE, 2))
        forge = Side()
        taken, lost, _plan = self.plan([chain(filingreceipt.said(812, 2, "forge", [HERE]))], forge)
        self.assertEqual((len(taken), lost, forge.asked), (2, [], []))

    def test_a_digest_written_where_nobody_looks_is_read_there_and_taken_up(self):
        """The forge's run wrote at GitHub, and the other way: the list of the tick's own side is empty."""
        for side, number, user in (("github", THERE, ACTIONS_BOT), ("forge", HERE, ENGINE)):
            with self.subTest(side=side):
                there = Side(self.digest(number, 2, user=user))
                taken, lost, plan = self.plan([chain(filingreceipt.said(812, 2, side, [number]))], **{side: there})
                self.assertEqual((len(taken), lost), (2, []))
                self.assertTrue(any(f"#{number} was not where this tick looks" in note for note in plan["tracker_notes"]))

    def test_what_is_not_there_is_said_by_name_after_an_hour_and_not_before(self):
        said = filingreceipt.said(812, 3, "forge", [HERE])
        for over, tickets in ((timedelta(minutes=59), 0), (timedelta(minutes=61), 1)):
            with self.subTest(over=over):
                taken, lost, _plan = self.plan([chain(said, over=over)])
                self.assertEqual((taken, len(lost)), ([], tickets))
        self.assertEqual(lost[0]["item"]["title"], "What the scheduled job \"Founders brief\" found was not taken up")
        self.assertIn("run 812", lost[0]["item"]["text"])
        self.assertIn(f"3 of its 3 requests are not where it says it wrote them (forge #{HERE})", lost[0]["item"]["text"])

    def test_a_part_that_could_not_be_posted_is_missed(self):
        self.listed(self.digest(HERE, 2))
        taken, lost, _plan = self.plan([chain(filingreceipt.said(812, 5, "forge", [HERE]))])
        self.assertEqual((len(taken), len(lost)), (2, 1))
        self.assertIn("3 of its 5 requests", lost[0]["item"]["text"])

    def test_a_filing_step_that_left_no_receipt_is_said_and_one_that_goes_on_is_not(self):
        for ended, tickets in ((timedelta(hours=2), 1), (None, 0)):
            _taken, lost, _plan = self.plan([chain("3 tries: lost", over=ended, state="failed" if ended else "open")])
            self.assertEqual(len(lost), tickets)
        _taken, lost, _plan = self.plan([chain(filingreceipt.said(812, 0))])
        self.assertEqual(lost, [], "it asked for nothing, and said so")

    def test_a_run_its_first_step_closed_for_want_of_work_is_not_lost(self):
        closed = chain(None)
        closed["steps"] = closed["steps"][:1]
        self.assertEqual(self.plan([closed])[1], [])
        self.assertEqual(len(self.plan([dict(closed, state="failed")])[1]), 1)

    def test_a_doctor_s_report_is_its_filing_step_and_the_step_after_a_dead_one_is_too(self):
        said, other = filingreceipt.said(812, 2, "forge", [HERE]), dict(chain(None, name="brief (late)"))
        for steps, receipt in (((("report", said),), 812), ((("report", "3 tries: lost"), ("file", said)), 812), ((("report", said), ("file", None)), 812), ((("report", None),), None)):
            with self.subTest(steps=steps):
                run, = filingreceipt.runs_of([{**other, "steps": [{"step": "prepare", "run": "810", "why": None}, *({"step": s, "run": 812, "why": why} for s, why in steps)]}])
                self.assertEqual((run.schedule, run.receipt.run if run.receipt else None, run.filing), ("brief", receipt, 812))

    def test_more_than_a_tick_takes_waits_for_the_next_and_is_said_only_after_an_hour(self):
        self.listed(self.digest(HERE, 10), self.digest(HERE + 1, 2, run=830))

        def said(over):
            return [chain(filingreceipt.said(812, 10, "forge", [HERE]), over=over), chain(filingreceipt.said(830, 2, "forge", [HERE + 1]), run=830, start="st-2", over=over)]
        taken, lost, _plan = self.plan(said(timedelta(minutes=20)))
        self.assertEqual((len(taken), lost), (trackeritems.MAX_PER_TICK, []))
        _taken, lost, _plan = self.plan(said(timedelta(hours=2)))
        self.assertIn("2 of its 2 requests still wait for a tick", lost[0]["item"]["text"])
        self.assertNotIn("run 812", lost[0]["item"]["text"])

    def test_a_job_gets_one_ticket_a_day_whatever_number_of_runs(self):
        said = [chain(filingreceipt.said(n, 1, "forge", [HERE + n]), run=n, start=f"st-{n}") for n in (812, 830)]
        _taken, lost, _plan = self.plan(said)
        self.assertEqual(len(lost), 1)
        self.assertTrue("run 812" in lost[0]["item"]["text"] and "run 830" in lost[0]["item"]["text"])
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "coordinator:filing", fx.TICK_RUN, lost[0]["item"], "a note"), user=ACTIONS_BOT, at=fx.ago(hours=1))])
        self.assertEqual(self.plan(said)[1], [])

    def test_somebody_elses_issue_or_another_run_counts_for_nothing(self):
        said = filingreceipt.said(812, 1, "forge", [HERE])
        for there in (self.digest(HERE, user="mallory"), self.digest(HERE, run=900)):
            taken, lost, _plan = self.plan([chain(said)], Side(there))
            self.assertEqual((taken, len(lost)), ([], 1))
        # A block that names the right run, by the right account, in an issue the receipt does not name.
        self.listed(self.digest(HERE + 1))
        self.assertEqual(self.plan([chain(said)])[0], [])

    def test_a_second_try_finds_the_first_ones_digest(self):
        """The store has the second try's run; the block, and so the receipt, names the first's."""
        self.listed(self.digest(HERE, run=812))
        taken, lost, _plan = self.plan([chain(filingreceipt.said(812, 1, "forge", [HERE]), run=815)])
        self.assertEqual((len(taken), lost), (1, []))

    def test_before_the_receipt_the_filing_run_s_own_digest_is_taken_up(self):
        self.listed(self.digest(HERE))
        self.assertEqual(len(self.plan([chain(None, over=None, state="open")])[0]), 1)

    def test_a_run_begun_at_github_before_the_switch_and_filed_after_it_is_found(self):
        """It has no chain and no receipt: this tick lists what the runs there filed, and asks there whether the run is one."""
        run, asked = 51_000_000_123, []
        ran = lambda number, job, at: asked.append((number, job)) or number == run  # noqa: E731
        for number, want in ((run, 1), (run + 1, 0)):
            digest = self.digest(THERE, run=number, user=ACTIONS_BOT)
            taken, lost, _plan = self.plan([], earlier=lambda since, digest=digest: [digest], ran=ran)
            self.assertEqual((len(taken), lost), (want, []))
        self.assertEqual(set(asked), {(run, "brief"), (run + 1, "brief")})

    def test_unread_is_said_and_never_taken_for_none(self):
        _taken, lost, plan = self.plan(None)
        self.assertEqual(lost, [])
        self.assertTrue(any("receipts could not be read" in warning for warning in plan["warnings"]))

        def broken(since):
            raise GitHubError(502, "GET", "issues", "Bad Gateway")
        self.assertTrue(any("at GitHub were not read" in warning for warning in self.plan([], earlier=broken)[2]["warnings"]))


    def test_what_waited_for_hours_while_receipts_were_unread_is_taken_up_then(self):
        """Nothing is written down of a digest that a tick could not check, so the first tick that can check it takes it up."""
        self.listed(self.digest(HERE, 2, created=markers.iso(NOW - timedelta(hours=9))))
        said = chain(filingreceipt.said(812, 2, "forge", [HERE]), over=timedelta(hours=9))
        for _tick in range(3):
            taken, lost, plan = self.plan(None)
            self.assertEqual((taken, lost), ([], []))
            self.assertTrue(any("ignored" in note for note in plan["tracker_notes"]))
        taken, lost, _plan = self.plan([said])
        self.assertEqual((len(taken), lost), (2, []))


class FromTheBrokerToThePlan(unittest.TestCase):
    """scripts/lead_tick.py fetches the chains, scripts/plan.py makes the check of them."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.beside = os.path.join(folder.name, "lead.json")
        self.file = os.path.join(folder.name, filingreceipt.FILE)

    def fetched(self, answer, place="forge"):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}), mock.patch.object(lead_tick, "_broker", return_value="http://broker"), \
                mock.patch.object(lead_tick.config, "load"), mock.patch.object(lead_tick.brokerclient, "post", return_value=answer) as post:
            return lead_tick.filed_fetch(self.beside), post

    def inputs(self, place="forge", leftovers=None):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}):
            return plan.filed_inputs(cfg(), self.beside, "here", leftovers or (lambda _cfg: None))

    def test_what_the_broker_tells_reaches_the_plan(self):
        said, post = self.fetched((200, {"schema": 1, "chains": [chain(filingreceipt.said(812, 2, "forge", [HERE]))], "more": False}))
        self.assertIn("1 scheduled run", said)
        self.assertEqual((post.call_args.args[1], post.call_args.args[3]), ("/v1/chain/show", {"schema": 1, "hours": 48, "before": None, "kind": "schedule"}))
        filed = self.inputs()
        self.assertEqual((filed.known, [run.receipt.issues for run in filed.runs], filed.clients["forge"]), (True, [(HERE,)], "here"))

    def test_a_broker_that_does_not_say_leaves_no_earlier_ticks_file_and_the_plan_knows_nothing(self):
        for answer in ((503, {}), (200, {"schema": 1}), (200, {"schema": 2, "chains": []})):
            with open(self.file, "w") as handle:
                handle.write('{"chains": []}')
            with self.assertRaises(lead_tick.NotDone):
                self.fetched(answer)
            self.assertFalse(os.path.exists(self.file))
            self.assertFalse(self.inputs().known)

    def test_a_list_larger_than_the_plan_reads_is_said_and_not_left(self):
        answer = (200, {"schema": 1, "chains": [chain(filingreceipt.said(812, 2, "forge", [HERE]))], "more": False})
        with mock.patch.object(filingreceipt, "MAX_FILE_BYTES", 100), self.assertRaisesRegex(lead_tick.NotDone, "bytes, and the plan reads 100 at most"):
            self.fetched(answer)
        self.assertFalse(os.path.exists(self.file))
        self.fetched(answer)
        self.assertTrue(self.inputs().known)

    def test_at_github_nothing_is_asked_and_nothing_is_checked(self):
        said, post = self.fetched((200, {}), place="")
        self.assertEqual((said, post.called, self.inputs(place="")), ("", False, None))

    def test_what_stayed_at_github_is_read_for_two_days_and_a_failure_is_said(self):
        gone = self.inputs()
        self.assertEqual((gone.earlier("2026-12-27T00:00:00Z"), gone.ran(5, "brief", NOW)), ([], False))
        with self.assertRaises(GitHubError):
            gone.clients["github"].issue("o", "r", THERE)

        def silent(_cfg):
            raise GitHubError(0, "POST", "a token", "the broker did not answer")
        with self.assertRaises(GitHubError):
            self.inputs(leftovers=silent).earlier("2026-12-27T00:00:00Z")
        with mock.patch("sys.stdout"):
            self.assertFalse(self.inputs(leftovers=silent).ran(5, "brief", NOW))
        asked = []
        self.inputs(leftovers=lambda _cfg: asked.append(1) or Side({"number": THERE})).clients["github"].issue("o", "r", THERE)
        self.assertEqual(asked, [1])

    def test_only_the_word_for_over_means_over(self):
        class NoRead(Exception):
            pass

        def refused(why):
            def asked(_cfg):
                raise NoRead(why)
            return mock.patch.dict("sys.modules", {"tick_github": types.SimpleNamespace(NoRead=NoRead, leftovers_token=asked, GITHUB_API="https://api.github.com")})
        with refused("the account broker gave no token (it answered 409: no_leftovers_now)"):
            self.assertIsNone(plan.github_leftovers(cfg()))
        with refused("the account broker did not answer (TimeoutError)"), self.assertRaises(GitHubError):
            plan.github_leftovers(cfg())


if __name__ == "__main__":
    unittest.main()
