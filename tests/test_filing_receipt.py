"""A scheduled run on the lab forge says what it asked for, and where
(agentlib/filingreceipt.py; docs/schedules.md)."""
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401  (it puts scripts/ on the path)

import schedule
from agentlib import filingreceipt, schedules, trackeritems
from agentlib.github import GitHubError
from test_tracker_items import SCHEDULE, cfg

ENGINE, HERE, THERE = "example-engine", 100431, 77


class Line(unittest.TestCase):
    def test_it_is_read_back_and_fits_what_the_store_keeps_of_a_reason(self):
        for line, want in ((filingreceipt.said(812, 0), (812, 0, "", ())), (filingreceipt.said(812, 3, "forge", [100431, 100432]), (812, 3, "forge", (100431, 100432)))):
            found = filingreceipt.read(line)
            self.assertEqual((found.run, found.asked, found.side, found.issues), want)
            self.assertRegex(line, r"\A[a-z0-9][a-z0-9_ .:-]{0,199}\Z")        # sessions/runchain.py WHY_RE
        for line in (None, "", "3 tries: lost", "run 0 asked 1", "run 1 asked 1 in gitlab issues 3", "run 1 asked 1 in forge issues", "run 1 asked 1 in forge issues 3\n"):
            self.assertIsNone(filingreceipt.read(line), line)
        for bad in ((0, 1, "forge", [1]), (1, 1, "elsewhere", [1]), (1, 1, "forge", range(100000, 100021)), (1, -1, "", ())):
            with self.assertRaises(ValueError):
                filingreceipt.said(*bad)

    def test_it_counts_every_kind_of_request_of_that_run_alone(self):
        def block(kind, job, run, entries):
            return f"<!-- agent-{kind} schedule={job} run={run}\n{json.dumps(entries)}\nagent-{kind} -->"
        text = "\n".join([block("tracker-request", "brief", 5, [{}, {}]), block("tracker-update", "brief", 5, [{}]), block("act-request", "brief", 5, [{}]),
                          block("tracker-request", "brief", 6, [{}]), block("tracker-request", "other", 5, [{}]), "<!-- agent-tracker-request schedule=brief run=5\n[broken]\nagent-tracker-request -->"])
        self.assertEqual((filingreceipt.asked(text, "brief", 5), filingreceipt.asked(None, "brief", 5)), (4, 0))


class Control:
    """The control repository's client: gives each issue a number and the address of the side it is on."""
    def __init__(self, server, first=HERE, refuse=(), found=None):
        self.server, self.next, self.refuse, self.found, self.made = server, first, set(refuse), found, []

    def create_issue(self, owner, repo, title, body, labels, assignees=None, milestone=None):
        number, self.next = self.next, self.next + 1
        if number in self.refuse:
            raise GitHubError(502, "POST", "issues", "Bad Gateway")
        self.made.append(body)
        return {"number": number, "html_url": f"{self.server}/{owner}/{repo}/issues/{number}", "body": self.found or body}

    def close_issue(self, *_args, **_more):
        return {}

    def comment(self, *_args, **_more):
        return {}


class TheRun(unittest.TestCase):
    """The filing step: its receipt says what was meant and where it really is."""
    FORGE = "https://forge.example.invalid"

    def setUp(self):
        self.dir = self.enterContext(tempfile.TemporaryDirectory())
        self.job = schedules.parse("brief", SCHEDULE.format(may_file=10))
        self.enterContext(mock.patch.dict(os.environ, {"RUNNER_TEMP": self.dir, "GITHUB_RUN_ID": "812", "GITHUB_SERVER_URL": self.FORGE, "AGENT_RUN_PLACE": "forge"}))
        self.enterContext(mock.patch("builtins.print"))

    def receipt(self):
        path = os.path.join(self.dir, "schedule-file", schedule.RECEIPT)
        if not os.path.exists(path):
            return None
        with open(path, encoding="ascii") as handle:
            return handle.read().rstrip("\n")

    def post(self, control, n=2, text="Plain text.", run=812):
        entries = [{"title": f"Item number {i} to look at", "text": text, "labels": [], "assignee": ""} for i in range(n)]

        def render(chosen):
            return ["For the tracker:", trackeritems.block("brief", run, chosen)]
        footer = ["", "---", *render(entries)]
        return schedule.post_digest(control, cfg(), self.job, "Brief", "The brief.", footer, ["digest"], [(2, len(footer), render, entries)])

    def test_a_digest_of_one_issue(self):
        self.post(Control(self.FORGE))
        self.assertEqual(self.receipt(), f"run 812 asked 2 in forge issues {HERE}")

    def test_it_says_github_when_that_is_where_the_issue_is(self):
        """The run is on the forge and its client was GitHub's: the address says so, whatever the run believes."""
        self.post(Control("https://github.com", THERE))
        self.assertEqual(self.receipt(), f"run 812 asked 2 in github issues {THERE}")

    def test_parts_are_all_named_and_one_not_posted_still_counts_as_asked(self):
        control = Control(self.FORGE, refuse={HERE + 1})
        self.post(control, n=10, text="Long words of a ticket. " * 330)
        found = filingreceipt.read(self.receipt())
        self.assertEqual((found.asked, found.side), (10, "forge"))
        self.assertNotIn(HERE + 1, found.issues)
        self.assertEqual(len(found.issues), len(control.made))
        there = sum(filingreceipt.asked(body, "brief", 812) for body in control.made)
        self.assertTrue(0 < there < 10, "so the tick sees that some are missing")

    def test_a_second_try_that_finds_the_first_digest_names_its_run(self):
        first = trackeritems.block("brief", 805, [{"title": "Item number 0 to look at", "text": "x", "labels": [], "assignee": ""}])
        self.post(Control(self.FORGE, found="The brief.\n" + first))
        self.assertEqual(filingreceipt.read(self.receipt()).run, 805)

    def test_a_run_with_nothing_to_ask_says_so_and_never_over_a_receipt(self):
        os.makedirs(os.path.join(self.dir, "schedule-file"))
        schedule.asked_nothing()
        self.assertEqual(self.receipt(), "run 812 asked 0")
        self.post(Control(self.FORGE))
        schedule.asked_nothing()
        self.assertEqual(self.receipt(), f"run 812 asked 2 in forge issues {HERE}")

    def test_a_filing_step_that_failed_or_ran_out_of_calls_leaves_none(self):
        from agentlib.github import RateLimited
        os.makedirs(os.path.join(self.dir, "schedule-file"))
        for outcome, want in ((0, "run 812 asked 0"), (1, None), (GitHubError(500, "POST", "x", "y"), None)):
            with self.subTest(outcome=outcome), mock.patch.dict(schedule.COMMANDS, {"file": mock.Mock(side_effect=[outcome])}):
                path = os.path.join(self.dir, "schedule-file", schedule.RECEIPT)
                if os.path.exists(path):
                    os.remove(path)
                schedule.main(["file"])
                self.assertEqual(self.receipt(), want)
        self.assertTrue(issubclass(RateLimited, GitHubError))

    def test_at_github_nothing_is_written(self):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}):
            self.post(Control("https://github.com"))
            schedule.asked_nothing()
        self.assertIsNone(self.receipt())


if __name__ == "__main__":
    unittest.main()
