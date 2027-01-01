"""The shift doctor's report-only warning for corrections that target the
same automated check (ticket 2413, control#3150; docs/shift-doctor.md,
"Corrections that target the same check"), and its fixture replay
(scripts/doctor_overlaps.py)."""

import contextlib
import io
import json
import os
import tempfile
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
import doctor_overlaps
from agentlib import doctor

import test_doctor_stalls
import test_stranded_runs_doctor as stranded_tests

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "doctor", "overlap-cases.json")
SHA = "ab" * 20


def rerun(key, run_id, repo="app", check="flakes", **extra):
    return doctor.Finding(key, check, "slow", f"{key} rerun once", "s", ["e"], "rerun", repo, {}, rerun={"repo": repo, "run_id": run_id, **extra})


class Targets(unittest.TestCase):
    def test_each_correction_names_the_exact_check_it_acts_on(self):
        self.assertEqual(doctor.correction_target(rerun("flakes:app:1", 1)), "app run 1")
        cancel = doctor.Finding("stranded_runs:app:1", "stranded_runs", "block", "t", "s", [], "cancel", "app", {}, rerun={"repo": "app", "run_id": 1, "cancel": True})
        self.assertEqual(doctor.correction_target(cancel), "app run 1")
        again = doctor.Finding("no_checks:app:20", "no_checks", "slow", "t", "s", [], "rerun", "app", {}, rerun={"repo": "app", "pull": 20, "sha": SHA, "retrigger": True})
        self.assertEqual(doctor.correction_target(again), f"the checks of app commit {SHA}")
        shoot = doctor.Finding("media:site:reshoot", "media", "info", "t", "s", [], "dispatch", "site", {},
                               dispatch={"repo": "site", "workflow": "media-reshoot.yml", "ref": "main", "inputs": {}})
        self.assertEqual(doctor.correction_target(shoot), "site workflow media-reshoot.yml on main")
        rearm = doctor.Finding("silent_schedules:workflow:.github/workflows/d.yml", "silent_schedules", "block", "t", "s", [], "rearm", "agents", {},
                               rearm={"workflow_id": 7, "path": ".github/workflows/d.yml"})
        self.assertEqual(doctor.correction_target(rearm), "agents workflow .github/workflows/d.yml (switched off)")

    def test_a_ticket_a_pull_request_to_open_or_a_report_targets_no_check(self):
        for action in ("ticket", "pr", "none", "open_pr"):
            self.assertEqual(doctor.correction_target(doctor.Finding("k", "c", "info", "t", "s", [], action, "app", {}, rerun={"repo": "app", "run_id": 1})), "")

    def test_two_commits_that_share_a_short_prefix_are_two_checks(self):
        twins = [doctor.Finding(f"no_checks:app:{n}", "no_checks", "slow", "t", "s", [], "rerun", "app", {},
                                rerun={"repo": "app", "pull": n, "sha": "ab" * 6 + tail * 28, "retrigger": True}) for n, tail in ((1, "0"), (2, "1"))]
        self.assertEqual(doctor.correction_overlaps(twins), [])
        self.assertEqual(len(doctor.correction_overlaps(twins + [doctor.Finding("no_checks:app:3", "no_checks", "slow", "t", "s", [], "rerun", "app", {},
                                                                                 rerun=dict(twins[0].rerun, pull=3))])), 1)

    def test_a_retrigger_with_no_repository_targets_no_check(self):
        lost = [doctor.Finding(f"no_checks::{n}", "no_checks", "slow", "t", "s", [], "rerun", "", {}, rerun={"pull": n, "sha": SHA, "retrigger": True})
                for n in (1, 2)]
        self.assertEqual(doctor.correction_target(lost[0]), "")
        self.assertEqual(doctor.correction_overlaps(lost), [])

    def test_a_correction_whose_target_cannot_be_named_is_never_grouped(self):
        broken = [doctor.Finding(f"k{i}", "flakes", "slow", "t", "s", [], "rerun", "app", {}, rerun={"repo": "app", "run_id": "1"}) for i in range(2)]
        self.assertEqual(doctor.correction_overlaps(broken), [])


class Grouping(unittest.TestCase):
    def test_only_corrections_on_the_same_check_are_grouped(self):
        found = [rerun("flakes:app:1", 1), rerun("preempted:app:1", 1, check="preempted", job_id=5, preempted=True),
                 rerun("flakes:app:2", 2), rerun("flakes:web:1", 1, repo="web")]
        self.assertEqual(doctor.correction_overlaps(found), [{"target": "app run 1", "keys": ["flakes:app:1", "preempted:app:1"]}])

    def test_corrections_from_the_real_checks_on_one_run_are_grouped(self):
        """check_stranded_runs cancels brodec's run; a flake rerun of the same run id joins it."""
        (cancel,) = stranded_tests.check(stranded_tests.stranded())
        self.assertEqual(cancel.action, "cancel")
        found = [cancel, rerun("flakes:brodec:47979470964", 47979470964, repo="brodec")]
        self.assertEqual(doctor.correction_overlaps(found), [{"target": "brodec run 47979470964", "keys": [cancel.key, "flakes:brodec:47979470964"]}])

    def test_two_pull_requests_on_one_commit_from_check_no_checks_are_grouped(self):
        pulls = [test_doctor_stalls.no_checks(number=20), test_doctor_stalls.no_checks(number=21), dict(test_doctor_stalls.no_checks(number=22), head_sha="cd" * 20)]
        found = doctor.check_no_checks({"no_checks": pulls})
        self.assertEqual([f.action for f in found], ["rerun"] * 3)
        (group,) = doctor.correction_overlaps(found)
        self.assertEqual(group["keys"], ["no_checks:app:20", "no_checks:app:21"])


class Receipt(unittest.TestCase):
    def setUp(self):
        self.found = [rerun("flakes:app:1", 1), rerun("preempted:app:1", 1, check="preempted"), rerun("flakes:app:2", 2)]
        self.outcomes = {f.key: "would: rerun" for f in self.found}

    def test_the_receipt_warns_under_its_own_heading_and_report_only(self):
        text = doctor.render_receipt(self.found, "observe", self.outcomes, [])
        self.assertIn("\n" + doctor.OVERLAP_HEADING + "\n", text)
        self.assertIn("Possible interference, not proof of a conflict", text)
        self.assertIn("- app run 1: `flakes:app:1`, `preempted:app:1`", text)
        self.assertEqual(doctor.receipt_overlaps(text), [["flakes:app:1", "preempted:app:1"]])

    def test_the_receipt_is_otherwise_unchanged_and_no_decision_moves(self):
        before = doctor.render_receipt(self.found, "observe", dict(self.outcomes), [], warn_overlaps=False)
        decided = [(f.key, f.action, dict(f.rerun)) for f in self.found]
        after = doctor.render_receipt(self.found, "observe", dict(self.outcomes), [])
        self.assertNotIn(doctor.OVERLAP_HEADING, before)
        self.assertEqual(doctor_overlaps.without_section(after), before)
        self.assertEqual([(f.key, f.action, dict(f.rerun)) for f in self.found], decided)
        for f in self.found:
            self.assertIn(f"**{f.title}**", after)

    def test_a_commit_is_shown_by_its_first_12_characters(self):
        found = [doctor.Finding(f"no_checks:app:{n}", "no_checks", "slow", "t", "s", [], "rerun", "app", {},
                                rerun={"repo": "app", "pull": n, "sha": SHA, "retrigger": True}) for n in (20, 21)]
        text = doctor.render_receipt(found, "observe", {}, [])
        self.assertIn(f"- the checks of app commit {SHA[:12]}: `no_checks:app:20`, `no_checks:app:21`", text)
        self.assertNotIn(SHA, text)

    def test_taking_the_section_out_keeps_every_other_character(self):
        for text in ("abc", "abc\n", "abc\n\n", "- one\n- two"):
            self.assertEqual(doctor_overlaps.without_section(text), text, "no section: unchanged")
        after = doctor.render_receipt(self.found, "observe", {}, [])
        self.assertEqual(doctor_overlaps.without_section(after.rstrip("\n")), doctor.render_receipt(self.found, "observe", {}, [], warn_overlaps=False).rstrip("\n"))
        self.assertNotEqual(doctor_overlaps.without_section(after + "\n"), doctor.render_receipt(self.found, "observe", {}, [], warn_overlaps=False),
                            "an extra line ending after the section is a change")

    def test_no_overlap_no_section(self):
        found = [rerun("flakes:app:1", 1), rerun("flakes:app:2", 2)]
        self.assertEqual(doctor.render_receipt(found, "act", {}, []), doctor.render_receipt(found, "act", {}, [], warn_overlaps=False))

    def test_the_section_comes_before_the_flow_and_ends_at_its_heading(self):
        flow = {"days": [{"day": "2026-12-15", "worked_on": 3, "fully_done": 1}], "seven_days": {"worked_on": 3, "fully_done": 1}, "shipping_known": True}
        text = doctor.render_receipt(self.found, "observe", {}, [], None, flow)
        self.assertLess(text.index(doctor.OVERLAP_HEADING), text.index("### Worked on"))
        self.assertEqual(doctor.receipt_overlaps(text), [["flakes:app:1", "preempted:app:1"]])
        self.assertEqual(doctor_overlaps.without_section(text), doctor.render_receipt(self.found, "observe", {}, [], None, flow, warn_overlaps=False))

    def test_an_earlier_inline_mention_of_the_heading_is_not_the_section(self):
        """The heading's words in a finding's title or a problem line come
        first; the section is read from its own heading line."""
        inline = rerun("flakes:api:5", 5, repo="api")
        inline.title = f"api: {doctor.OVERLAP_HEADING} - `x:1`, `x:2` quoted in a log"
        found = [inline, rerun("preempted:api:5", 5, repo="api", check="preempted"), rerun("flakes:api:6", 6, repo="api")]
        problems = [f"{doctor.OVERLAP_HEADING}: - `y:1`, `y:2`"]
        text = doctor.render_receipt(found, "observe", {}, problems)
        self.assertLess(text.index(doctor.OVERLAP_HEADING), text.index("\n" + doctor.OVERLAP_HEADING + "\n"))
        self.assertEqual(doctor.receipt_overlaps(text), [["flakes:api:5", "preempted:api:5"]])
        self.assertEqual(doctor.receipt_overlaps(doctor.render_receipt(found, "observe", {}, problems, warn_overlaps=False)), [])


class Replay(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = doctor_overlaps.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_the_fixture_replay_prints_before_and_after_and_flags_no_pair_on_different_checks(self):
        code, out, _ = self.run_main("replay", FIXTURE)
        self.assertEqual(code, 0)
        self.assertIn("before: 0 of 4 known overlap(s) surfaced, 0 pair(s) on different checks flagged", out)
        self.assertIn("after: 4 of 4 known overlap(s) surfaced, 0 pair(s) on different checks flagged", out)
        self.assertIn("the rest of every receipt unchanged: yes", out)

    def write(self, data):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(data, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def finding(self, key, run_id):
        return {"key": key, "check": "flakes", "severity": "slow", "title": key, "summary": key, "action": "rerun", "repo": "app",
                "rerun": {"repo": "app", "run_id": run_id}}

    def test_a_flagged_pair_that_is_no_known_overlap_fails_the_replay(self):
        path = self.write({"cases": [{"id": "mislabelled", "findings": [self.finding("a", 1), self.finding("b", 1)], "known_overlaps": []}]})
        code, out, _ = self.run_main("replay", path)
        self.assertEqual(code, 1)
        self.assertIn("after: 0 of 0 known overlap(s) surfaced, 1 pair(s) on different checks flagged", out)

    def test_a_finding_the_doctor_would_not_make_is_refused(self):
        bad = dict(self.finding("a", 1), target="app run 1")
        code, _, err = self.run_main("replay", self.write({"cases": [{"id": "x", "findings": [bad]}]}))
        self.assertEqual(code, 2)
        self.assertIn("a finding the doctor would not make", err)

    def test_a_known_overlap_naming_a_missing_finding_is_refused(self):
        code, _, err = self.run_main("replay", self.write({"cases": [{"id": "x", "findings": [self.finding("a", 1)], "known_overlaps": [["a", "z"]]}]}))
        self.assertEqual(code, 2)
        self.assertIn("known overlap", err)


if __name__ == "__main__":
    unittest.main()
