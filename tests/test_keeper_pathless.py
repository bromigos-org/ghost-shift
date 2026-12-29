"""The project keeper's pathless proposals (ticket 1379, the rest of control#685):
a proposal of the ticket shape that names no file it touches cannot start
(docs/schedules.md, "Starting a schedule's tickets"), so the file job says it
in the digest, in fixed words, and never files it in the tracker or hands it
to the ghost tickets' intake. That holds before any later check: one that
would fall below the ticket standard is still said as pathless, not dropped
for its style."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import schedule as sched  # noqa: E402
import test_project_keeper as keeper_case  # noqa: E402
from agentlib import schedules, ticketstyle  # noqa: E402

# Shape-valid, its evidence the business's own (main.go:72), a kind a ghost
# may do alone: with a path it would go to the intake. No `paths`, and none
# of the person-facing fields, so the ticket standard refuses it too.
PATHLESS = {"title": "Unknown subcommands exit 0 with shell code", "why": "A typo prints prompt code.",
            "acceptance": "Done when a test shows exit 2.", "kind": "fix", "repo": "tool", "size": 60, "evidence": ["main.go:72"]}
EXPLANATION = ("not filed: it names no file it touches, so it cannot start; "
               "the keeper's next proposal for it needs the exact paths")
# Paths declared, but not all of them ones a ticket may carry (control#5526):
# it named files, so the digest must not say it named none.
REFUSED = ("not filed: the paths it names were refused (one is not a repository path a ticket may carry, "
           "or they repeat or are too many), so it cannot start; the keeper's next proposal for it needs the exact paths")
# The same shape, with its paths declared (and the person-facing fields).
WITH_PATHS = {"title": "Report a missing config file by its name", "why": "A missing config file crashes the tool with a trace.",
              "acceptance": "Done when a test shows the file's name in the error.", "kind": "fix", "repo": "tool", "size": 30,
              "evidence": ["config.go:14"], "paths": ["config.go", "config_test.go"],
              "what": "The tool says which config file is missing instead of crashing.",
              "if_accepted": "A ghost changes the error and adds a test.",
              "if_declined": "People keep seeing a stack trace when the file is missing.",
              "risk": "Small: one error message changes."}


class PathlessKeeperProposals(unittest.TestCase):
    def plan(self, raw, enforce=True, *, digest_only=False, tracker=True):
        """plan_tickets for the project keeper, with `raw` as its answer's
        proposals block: the file job's tickets.json."""
        keeper = schedules.parse("project-keeper", keeper_case.KEEPER)
        cfg = mock.Mock(people=["alice"], org="o", trackers=["plane"] if tracker else [],
                        plane=mock.Mock(create_project="test-project"), ticket_style_enforce=enforce)
        answer = "# Projects\n\nAll well.\n\n```json\n" + json.dumps(raw) + "\n```\n"
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        entries = keeper_case.FileJob.entries(keeper_case.FileJob())
        with mock.patch.object(sched, "setup", lambda: (cfg, keeper, 0)), \
                mock.patch.object(sched.runtime, "require_actor", lambda cfg: None), \
                mock.patch.object(sched, "load_result", lambda: (answer, {"ok": True})), \
                mock.patch.object(sched, "archived_projects", lambda: entries), \
                mock.patch.object(sched, "cite", lambda cfg, digest, notes, *a: (digest, notes)), \
                mock.patch.object(sched, "tracker_snapshot", lambda: None), \
                mock.patch.object(sched, "filed_titles", return_value={}) as filed_titles, \
                mock.patch.object(sched.policies, "load", keeper_case.triage_policy), \
                mock.patch.object(sched.ticketshape, "goal_ids", return_value=None), \
                mock.patch.object(sched.GitHub, "_open", autospec=True,
                                  side_effect=AssertionError("unexpected GitHub lookup")) as github_open, \
                mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
            self.assertEqual(sched.plan_tickets(), 0)
            github_open.assert_not_called()
            if digest_only:
                filed_titles.assert_not_called()
            return sched.read_json(sched.temp("schedule-file", "tickets.json"))

    def test_with_a_path_the_same_proposal_is_dropped_for_its_style(self):
        # The control, and the proof that PATHLESS would fail the ticket
        # standard later: given a path, the same proposal reaches the
        # ticket-style check and is dropped there as below the standard,
        # naming its missing sections, not said as pathless.
        planned = self.plan([dict(PATHLESS, paths=["main.go"])])
        self.assertEqual(planned["tracker"], [])
        self.assertEqual(planned["scheduled"], [])
        self.assertFalse(any(EXPLANATION in n for n in planned["notes"]))
        dropped = [n for n in planned["notes"] if n.startswith("dropped \"Unknown subcommands")]
        self.assertEqual(len(dropped), 1, planned["notes"])
        self.assertIn("below the ticket standard", dropped[0])
        self.assertIn(f"\"{ticketstyle.HEADINGS['what']}\" is missing", dropped[0])

    def test_with_the_rule_off_it_is_filed_and_the_digest_says_what_it_lacks(self):
        planned = self.plan([dict(PATHLESS, paths=["main.go"])], enforce=False)
        self.assertFalse([n for n in planned["notes"] if n.startswith("dropped")], planned["notes"])
        said = [n for n in planned["notes"] if "short of the writing standard" in n]
        self.assertEqual(len(said), 1)
        self.assertTrue(said[0].startswith("filed "))
        self.assertIn("is missing", said[0])

    def test_a_pathless_proposal_is_said_in_the_digest_only(self):
        for tracker in (True, False):
            with self.subTest(tracker=tracker):
                planned = self.plan([PATHLESS], digest_only=True, tracker=tracker)
                self.assertEqual(planned["tracker"], [], "never reaches the tracker")
                self.assertEqual(planned["scheduled"], [], "never reaches the ghost tickets' intake")
                self.assertEqual(planned["tickets"], [], "never creates a repository issue")
                self.assertNotIn(PATHLESS["title"], planned["digest"])
                self.assertFalse(any("below the ticket standard" in n for n in planned["notes"]),
                                 "said as pathless before any ticket-style check")
                said = [n for n in planned["notes"] if PATHLESS["title"] in n]
                self.assertEqual(said, [f'\"{PATHLESS["title"]}\": {EXPLANATION}'])

    def test_a_pathless_proposal_never_starts_even_without_the_ticket_standard(self):
        planned = self.plan([PATHLESS], enforce=False, digest_only=True)
        self.assertEqual(planned["scheduled"], [], "never reaches the ghost tickets' intake")
        self.assertEqual(planned["tracker"], [], "never reaches the tracker")
        self.assertEqual(planned["tickets"], [], "never creates a repository issue")
        self.assertIn(f'\"{PATHLESS["title"]}\": {EXPLANATION}', planned["notes"])

    def test_the_explanation_is_fixed_whatever_its_paths_said(self):
        # Fixed words either way; the mixed case (one refused path, one valid)
        # names files, so it gets the refused wording (control#5526).
        for paths, words in (([], EXPLANATION), (["../outside", "a/*"], REFUSED)):
            with self.subTest(paths=paths):
                planned = self.plan([dict(PATHLESS, paths=paths)])
                self.assertEqual(planned["tracker"], [])
                self.assertEqual(planned["scheduled"], [])
                said = [n for n in planned["notes"] if n.startswith("\"Unknown subcommands")]
                self.assertEqual(said, [f'\"{PATHLESS["title"]}\": {words}'])
                self.assertFalse(any("outside" in n for n in planned["notes"]), "no path text of the model's in the digest")

    def test_refused_paths_are_not_said_as_no_file(self):
        # control#5526: it named files, so the digest says its paths were
        # refused, in fixed words with none of its path text, and never that
        # it names no file.
        for paths in (["../outside", "a/*"], ["../outside"], ["main.go", "main.go"]):
            with self.subTest(paths=paths):
                planned = self.plan([dict(PATHLESS, paths=paths)], digest_only=True)
                self.assertEqual(planned["tracker"], [])
                self.assertEqual(planned["scheduled"], [])
                self.assertEqual(planned["tickets"], [])
                said = [n for n in planned["notes"] if n.startswith("\"Unknown subcommands")]
                self.assertEqual(said, [f'\"{PATHLESS["title"]}\": {REFUSED}'])
                self.assertFalse(any("names no file" in n for n in planned["notes"]))
                self.assertFalse(any("outside" in n or "main.go" in n for n in planned["notes"]),
                                 "no path text of the model's in the digest")

    def test_a_proposal_with_paths_goes_its_way_as_before(self):
        planned = self.plan([PATHLESS, WITH_PATHS])
        self.assertEqual([m["title"] for m in planned["scheduled"]], ["Report a missing config file by its name"])
        self.assertEqual(planned["tracker"], [])
        # Without a policy that lets it start, it is a tracker item as before.
        with mock.patch.object(sched, "startable", lambda schedule, policy: ()):
            planned = self.plan([PATHLESS, WITH_PATHS], enforce=False)
        self.assertEqual([i["title"] for i in planned["tracker"]], ["Report a missing config file by its name"])

    def test_another_ticket_jobs_pathless_proposal_is_not_held(self):
        writer = schedules.parse("docs-keeper", keeper_case.KEEPER.replace("rota: projects\n", ""))
        self.assertFalse(writer.rota)
        with mock.patch.object(sched.ticketshape, "goal_ids", return_value=None):
            raw, notes = sched.keeper_pathless([PATHLESS], writer)
        self.assertEqual((raw, notes), ([PATHLESS], []))


if __name__ == "__main__":
    unittest.main()
