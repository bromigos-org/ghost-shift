"""The shift doctor's past proposals as a source-linked, labelled export
(ticket 4223, control#6426; scripts/doctor_overlaps.py `collect` and `label`,
docs/shift-doctor.md, "Corrections that target the same check").

No network and no GitHub: the digests are read from files in GitHub's issue
shape (REST "Get an issue": `number`, `html_url`, `body`, `created_at`). The
receipts they hold are made here by the doctor's own renderer
(`doctor.render_receipt`) from findings its real checks make, so the parser is
held to the real format, not to a copy of it. tests/fixtures/doctor/
past-digests.json is hand-made the same way from invented findings: a fixture
for CI, never historical evidence (CR-65)."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)
import doctor_overlaps
from agentlib import doctor

import test_doctor
import test_doctor_health
import test_doctor_stalls
import test_stranded_runs_doctor as stranded_tests

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "doctor", "past-digests.json")
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def digest(number, receipt, prose="## Shift doctor digest\n\nThe model's opening.\n\n", footer="\n---\nTickets filed:\n- none\n"):
    return {"number": number, "html_url": f"https://github.com/acme/agents/issues/{number}", "created_at": "2026-12-25T10:00:00Z",
            "body": prose + receipt + footer}


def real_findings():
    """Corrections from the doctor's real checks: a flake rerun, a stranded
    run's cancel, two retriggers of one commit, a switched-off workflow; and
    a ticket, which proposes no correction."""
    (flake,) = doctor.check_flakes(test_doctor.base(failed_runs=[test_doctor.failed_run(logs=(test_doctor.GRADLE, test_doctor.SUPPRESS))]))
    (cancel,) = stranded_tests.check(stranded_tests.stranded())
    retriggers = doctor.check_no_checks({"no_checks": [test_doctor_stalls.no_checks(number=20), test_doctor_stalls.no_checks(number=21)]})
    flows = test_doctor_health.SilentSchedules().check(workflows=[
        {"id": 11, "path": ".github/workflows/heartbeat.yml", "state": "disabled_inactivity", "interval_minutes": 60}])
    rearm = next(f for f in flows if f.action == "rearm")
    ticket = doctor.Finding("pins:app:web", "pins", "slow", "app: web runs an image three builds old", "s", ["e"], "ticket", "app")
    return [flake, cancel, *retriggers, rearm, ticket]


class Collect(unittest.TestCase):
    def test_targets_match_the_real_renderer_where_the_receipt_names_them_exactly(self):
        found = real_findings()
        self.assertEqual([f.action for f in found], ["rerun", "cancel", "rerun", "rerun", "rearm", "ticket"])
        receipt = doctor.render_receipt(found, "act", {f.key: f"Done: {f.action}." for f in found}, ["a problem line"])
        case, problems = doctor_overlaps.collect_digest(digest(6444, receipt))
        self.assertEqual(problems, [])
        self.assertEqual(case["id"], "control#6444")
        self.assertEqual(case["source"]["findings_said"], 6)
        self.assertEqual(case["source"]["findings_read"], 6)
        got = [doctor.Finding(**item) for item in case["findings"]]
        self.assertEqual([f.check for f in got], ["flakes", "stranded_runs", "no_checks", "no_checks", "silent_schedules"], "the ticket is no proposal")
        exact = [case["sources"][f.key]["exact"] for f in got]
        self.assertEqual(exact, [True, True, False, False, True], "a commit shown by 12 characters is not exact")
        for original, rebuilt in zip(found, got):
            self.assertEqual((rebuilt.action, rebuilt.title, rebuilt.severity), (original.action, original.title, original.severity))
            if case["sources"][rebuilt.key]["exact"]:
                self.assertEqual(doctor.correction_target(rebuilt), doctor.correction_target(original))
            else:
                self.assertEqual(doctor.correction_target(rebuilt), "", "an inexact proposal is never grouped")
                self.assertNotEqual(doctor.correction_target(original), "")

    def test_each_proposal_links_to_its_digest_and_line(self):
        found = real_findings()
        item = digest(6444, doctor.render_receipt(found, "observe", {}, []))
        case, _ = doctor_overlaps.collect_digest(item)
        lines = item["body"].split("\n")
        for proposal in case["findings"]:
            source = case["sources"][proposal["key"]]
            self.assertEqual(source["url"], "https://github.com/acme/agents/issues/6444")
            self.assertTrue(lines[source["line"] - 1].startswith(f"- **{proposal['title']}** ({proposal['check']}, "))
        self.assertIn("why_not_exact", case["sources"][case["findings"][2]["key"]])

    def test_a_receipt_cut_short_says_so(self):
        found = real_findings()
        receipt = doctor.render_receipt(found, "act", {}, [])
        cut = receipt[:receipt.index("- **" + found[2].title)]
        case, problems = doctor_overlaps.collect_digest(digest(7, cut))
        self.assertEqual(case["source"]["findings_read"], 2)
        self.assertEqual(problems, ["control#7: its receipt says 6 finding(s) and 2 were read (the rest is in a part or comment not saved)"])

    def test_a_digest_with_no_receipt_or_no_correction_is_no_case(self):
        self.assertEqual(doctor_overlaps.collect_digest(digest(8, "Nothing here.")), (None, ["control#8: no shift doctor receipt in it"]))
        ticket = real_findings()[-1:]
        self.assertEqual(doctor_overlaps.collect_digest(digest(9, doctor.render_receipt(ticket, "act", {}, []))), (None, []))

    def test_an_action_the_doctor_no_longer_names_is_said_not_guessed(self):
        receipt = "## Shift doctor: 1 finding(s), mode `act`\n\n- **x** (flakes, slow; action: rerun the lot)\n  - e\n"
        case, problems = doctor_overlaps.collect_digest(digest(10, receipt))
        self.assertIsNone(case)
        self.assertEqual(problems, ['control#10 line 7: the action "rerun the lot" is not one the doctor names now'])

    def test_a_digest_that_is_not_an_issue_is_refused(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        for bad in ({"number": 1, "body": "b"}, {"number": 1, "html_url": "https://github.com/acme/agents/issues/2", "body": "b"},
                    {"number": "1", "html_url": "https://github.com/acme/agents/issues/1", "body": "b"},
                    {"number": 1, "html_url": "https://github.com/acme/agents/issues/1", "body": None}):
            path = os.path.join(tmp, "d.json")
            with open(path, "w") as handle:
                json.dump([bad], handle)
            with self.assertRaises(ValueError):
                doctor_overlaps.read_digests(path)


class Label(unittest.TestCase):
    def export(self):
        export, _ = doctor_overlaps.collect(doctor_overlaps.read_digests(FIXTURE), "tester", NOW)
        return export

    def test_groups_are_recorded_with_who_and_when(self):
        export = doctor_overlaps.label(self.export(), "control#9002", [["flakes:9002:2", "stranded_runs:9002:1"]], "labeller", NOW)
        case = next(c for c in export["cases"] if c["id"] == "control#9002")
        self.assertEqual((case["known_overlaps"], case["labelled"], case["labelled_by"], case["labelled_at"]),
                         ([["flakes:9002:2", "stranded_runs:9002:1"]], True, "labeller", "2026-12-25T12:00:00Z"))

    def test_none_marks_a_case_labelled_with_no_overlap(self):
        export = doctor_overlaps.label(self.export(), "control#9004", [], "labeller", NOW)
        case = next(c for c in export["cases"] if c["id"] == "control#9004")
        self.assertEqual((case["known_overlaps"], case["labelled"]), ([], True))

    def test_bad_groups_are_refused(self):
        for case_id, groups, said in (("control#9002", [["flakes:9002:2", "flakes:9002:9"]], "no proposal flakes:9002:9"),
                                      ("control#9002", [["flakes:9002:2"]], "two or more"),
                                      ("control#9002", [["flakes:9002:2", "flakes:9002:2"]], "two or more"),
                                      ("control#9002", [["flakes:9002:1", "flakes:9002:2"]], "no proposal flakes:9002:1"),
                                      ("control#9001", [["flakes:9001:1", "preempted:9001:2"], ["flakes:9001:1", "flakes:9001:3"]], "in two groups"),
                                      ("control#1", [], "no case control#1")):
            with self.assertRaises(ValueError) as caught:
                doctor_overlaps.label(self.export(), case_id, groups, "labeller", NOW)
            self.assertIn(said, str(caught.exception))

    def test_only_an_export_is_labelled(self):
        with self.assertRaises(ValueError):
            doctor_overlaps.label({"cases": []}, "control#9002", [], "labeller", NOW)


class Replay(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = doctor_overlaps.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        self.export = os.path.join(tmp, "export.json")

    def test_end_to_end_collect_label_and_replay_the_local_fixture(self):
        code, out, _ = self.run_main("collect", FIXTURE, "-o", self.export, "--by", "tester")
        self.assertEqual(code, 0)
        self.assertIn("collected: 4 digest(s), 3 with a correction, 10 proposal(s) (8 with an exact target), all unlabelled", out)
        with open(self.export) as handle:
            export = json.load(handle)
        self.assertEqual((export["format"], export["collected_by"], export["digests_read"]), ("shift-doctor-proposals/1", "tester", 4))

        code, _, err = self.run_main("replay", self.export)
        self.assertEqual(code, 2, "unlabelled history is never counted as no overlap")
        self.assertIn("not labelled yet", err)

        for argv in (("--case", "control#9001", "--group", "flakes:9001:1,preempted:9001:2", "--group", "no_checks:9001:5,no_checks:9001:6"),
                     ("--case", "control#9002", "--group", "stranded_runs:9002:1,flakes:9002:2"),
                     ("--case", "control#9004", "--none")):
            self.assertEqual(self.run_main("label", self.export, *argv, "--by", "labeller")[0], 0)

        code, out, _ = self.run_main("replay", self.export)
        self.assertEqual(code, 0)
        self.assertIn("before: 0 of 3 known overlap(s) surfaced, 0 pair(s) on different checks flagged", out)
        # The retriggers of one commit are shown by 12 characters only: a labeller sees them, the rebuilt receipt cannot.
        self.assertIn("after: 2 of 3 known overlap(s) surfaced, 0 pair(s) on different checks flagged", out)
        self.assertIn("the rest of every receipt unchanged: yes", out)

    def test_label_needs_groups_or_none(self):
        self.run_main("collect", FIXTURE, "-o", self.export, "--by", "tester")
        self.assertEqual(self.run_main("label", self.export, "--case", "control#9004", "--by", "x")[0], 2)
        self.assertEqual(self.run_main("label", self.export, "--case", "control#9004", "--none", "--group", "a,b", "--by", "x")[0], 2)

    def test_collect_refuses_a_file_that_is_not_digests(self):
        bad = self.export + ".in"
        with open(bad, "w") as handle:
            handle.write("not json")
        code, _, err = self.run_main("collect", bad, "-o", self.export, "--by", "tester")
        self.assertEqual(code, 2)
        self.assertIn("cannot read the digests", err)
        self.assertFalse(os.path.exists(self.export))


if __name__ == "__main__":
    unittest.main()
