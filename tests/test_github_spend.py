"""What each run spent of GitHub's allowances, by job (agentlib/ghspend.py,
scripts/github_spend.py; docs/shift-doctor.md, "GitHub spend by consumer")."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import github_spend  # noqa: E402
from agentlib import doctor, ghspend, ledgerread, ledgerstore  # noqa: E402

NOW = datetime(2026, 12, 14, 17, 20, tzinfo=timezone.utc)
BOT = "github-actions[bot]"


def client(calls, limit, free=0):
    return types.SimpleNamespace(calls=calls, not_modified=free, rate={"core": {"limit": limit, "remaining": 100}})


def comment(body, login=BOT):
    return {"body": body, "user": {"login": login}}


class Counting(unittest.TestCase):
    def test_budgets_by_limit_and_free_answers_apart(self):
        found = ghspend.budgets_of([client(10, 5000, 2), client(5, 5000), client(3, 1000), client(0, 5000), client(4, None)])
        self.assertEqual(found, {("", 5000): {"counted": 13, "free": 2}, ("", 1000): {"counted": 3, "free": 0}, ("", 0): {"counted": 4, "free": 0}})

    def test_a_jobs_processes_are_summed_from_its_file(self):
        with tempfile.TemporaryDirectory() as temp:
            environ = {"GITHUB_ACTIONS": "true", "RUNNER_TEMP": temp}
            self.assertTrue(ghspend.note({("", 5000): {"counted": 10, "free": 1}}, environ))
            self.assertTrue(ghspend.note({("", 5000): {"counted": 5, "free": 0}, ("", 1000): {"counted": 2, "free": 0}}, environ))
            with open(os.path.join(temp, ghspend.FILE), "a", encoding="utf-8") as handle:
                handle.write("not json\n" + json.dumps({"budgets": [{"limit": 5000, "counted": -1, "free": 0}]}) + "\n")
            found = ghspend.read_file(os.path.join(temp, ghspend.FILE))
        self.assertEqual(found, {("", 5000): {"counted": 15, "free": 1}, ("", 1000): {"counted": 2, "free": 0}})
        self.assertEqual(ghspend.job_text(found), "5000:15:1+1000:2:0")
        self.assertEqual(ghspend.parse_job("5000:15:1+1000:2:0"), found)

    def test_outside_actions_nothing_is_noted(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(ghspend.note({("", 5000): {"counted": 1, "free": 0}}, {"RUNNER_TEMP": temp}))
            self.assertFalse(os.path.exists(os.path.join(temp, ghspend.FILE)))

    def test_each_process_notes_its_spend_when_it_ends(self):
        from agentlib import github as github_mod, runtime
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "RUNNER_TEMP": temp}), \
                patch.object(github_mod, "CLIENTS", set()), patch.object(github_mod, "SPENT", [client(9, 5000, 1)]), redirect_stdout(io.StringIO()) as said:
            runtime.report_github_calls()
            found = ghspend.read_file(os.path.join(temp, ghspend.FILE))
        self.assertEqual(found[("", 5000)], {"counted": 8, "free": 1})
        self.assertIn("GitHub calls (", said.getvalue())

    def test_a_job_output_out_of_shape_is_none(self):
        for text in ("", "5000", "5000:1", "a:1:2", "5000:1:2+", "5000:1:2;x", "1" * 401, None):
            self.assertIsNone(ghspend.parse_job(text), text)


class TheLine(unittest.TestCase):
    def test_a_runs_line_reads_back(self):
        text = ghspend.line(77, 1, "schedule", "shift-doctor", {"prepare": "5000:120:3", "file": "5000:20:0+1000:4:0", "model": "junk"}, NOW)
        self.assertTrue(text.startswith("<!-- agent-github-spend run=77 attempt=1 workflow=schedule schedule=shift-doctor "
                                        "jobs=file/5000:20:0+1000:4:0,prepare/5000:120:3 at=2026-12-14T17:20:00Z -->\n"), text)
        self.assertIn("file 24, prepare 120", text)
        entries = ghspend.entries([comment(text), comment(text), comment(text, login="someone")], BOT)
        self.assertEqual(len(entries), 1, "a line written twice counts once; a person's never")
        self.assertEqual(entries[0]["jobs"], {"file": {("", 5000): {"counted": 20, "free": 0}, ("", 1000): {"counted": 4, "free": 0}},
                                              "prepare": {("", 5000): {"counted": 120, "free": 3}}})
        self.assertEqual(entries[0]["schedule"], "shift-doctor")

    def test_no_line_without_spend_or_for_another_workflow(self):
        self.assertEqual(ghspend.line(77, 1, "schedule", "", {"prepare": "", "file": "bad"}, NOW), "")
        self.assertEqual(ghspend.line(77, 1, "desk", "", {"prepare": "5000:1:0"}, NOW), "")
        self.assertEqual(ghspend.line(0, 1, "tick", "", {"tick": "5000:1:0"}, NOW), "")
        self.assertEqual(ghspend.line(77, 1, "schedule", "Not A Name", {"prepare": "5000:1:0"}, NOW), "")

    def test_the_last_hour_by_consumer(self):
        lines = [ghspend.line(1, 1, "tick", "", {"tick": "5000:400:50"}, NOW - timedelta(minutes=10)),
                 ghspend.line(2, 1, "schedule", "shift-doctor", {"prepare": "5000:300:0", "file": "5000:20:0+1000:4:0"}, NOW - timedelta(minutes=30)),
                 ghspend.line(3, 1, "work", "", {"prepare": "5000:100:0", "finish": "5000:80:0"}, NOW - timedelta(minutes=50)),
                 ghspend.line(4, 1, "tick", "", {"tick": "5000:999:0"}, NOW - timedelta(minutes=70))]
        found = ghspend.split(ghspend.entries([comment(text) for text in lines], BOT), NOW)
        self.assertEqual(found[("", 5000)]["counted"], 900)
        self.assertEqual(found[("", 5000)]["runs"], 3)
        self.assertEqual(found[("", 5000)]["by"], {"tick/tick": 400, "schedule shift-doctor/prepare": 300, "schedule shift-doctor/file": 20,
                                             "work/prepare": 100, "work/finish": 80})
        said = ghspend.summary(found)
        self.assertTrue(said[0].startswith("900 call(s) counted against the 5,000/h allowance (18% of it) in the last hour, by 3 run(s)"), said[0])
        self.assertIn("Most: tick/tick 400, schedule shift-doctor/prepare 300, work/prepare 100", said[0])
        self.assertTrue(said[1].startswith("4 call(s) counted against the 1,000/h allowance"), said[1])


class TwoApps(unittest.TestCase):
    """The scheduled jobs' own App and the fleet's have the same limit: the
    tokens the own App gave are tagged (agentlib/github.py `tag_budget`), and
    their calls counted apart."""

    def test_a_tagged_token_s_client_spends_its_apps_allowance(self):
        from agentlib import github as github_mod
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"RUNNER_TEMP": temp}):
            self.assertTrue(github_mod.tag_budget("ghs_own", "schedule"))
            self.assertFalse(github_mod.tag_budget("ghs_own", "Not a word"))
            own, fleet = github_mod.GitHub("ghs_own"), github_mod.GitHub("ghs_fleet")
            with open(os.path.join(temp, github_mod.BUDGETS_FILE), encoding="utf-8") as handle:
                self.assertNotIn("ghs_own", handle.read(), "only the token's hash is written")
        self.assertEqual((own.budget, fleet.budget), ("schedule", ""))
        own.calls, own.rate, fleet.calls, fleet.rate = 7, {"core": {"limit": 5000}}, 9, {"core": {"limit": 5000}}
        found = ghspend.budgets_of([own, fleet])
        self.assertEqual(found, {("schedule", 5000): {"counted": 7, "free": 0}, ("", 5000): {"counted": 9, "free": 0}})
        self.assertEqual(ghspend.job_text(found), "5000:9:0+schedule@5000:7:0")
        self.assertEqual(ghspend.parse_job("5000:9:0+schedule@5000:7:0"), found)

    def test_the_doctor_names_each_apps_allowance(self):
        lines = [ghspend.line(2, 1, "schedule", "shift-doctor", {"prepare": "schedule@5000:300:0", "file": "5000:20:0"}, NOW - timedelta(minutes=30)),
                 ghspend.line(3, 1, "tick", "", {"tick": "5000:400:0"}, NOW - timedelta(minutes=20))]
        found = ghspend.split(ghspend.entries([comment(text) for text in lines], BOT), NOW)
        self.assertEqual(sorted(found), [("", 5000), ("schedule", 5000)])
        said = ghspend.summary(found)
        self.assertTrue(said[0].startswith("420 call(s) counted against the 5,000/h allowance"), said[0])
        self.assertTrue(said[1].startswith("300 call(s) counted against the scheduled jobs' own App's 5,000/h allowance"), said[1])
        self.assertEqual({ghspend.key_of(ghspend.key_text(k)) for k in found}, set(found))
        spend = json.loads(json.dumps({"budgets": {ghspend.key_text(k): v for k, v in found.items()}, "lines": 2}))
        findings, problems = doctor.run_checks({"github_spend": spend, "taken_at": "2026-12-14T17:20:00Z", "checks": ["github_spend"]}, None)
        self.assertEqual(problems, [])
        self.assertIn("scheduled jobs' own App's", " ".join(findings[0].evidence))

    def test_a_line_from_before_the_tags_reads_as_the_fleets(self):
        old = "<!-- agent-github-spend run=9 attempt=1 workflow=tick schedule=- jobs=tick/5000:10:0 at=2026-12-14T17:00:00Z -->"
        self.assertEqual(ghspend.entries([comment(old)], BOT)[0]["jobs"], {"tick": {("", 5000): {"counted": 10, "free": 0}}})


class TheScript(unittest.TestCase):
    def test_output_hands_on_the_jobs_sum(self):
        with tempfile.TemporaryDirectory() as temp:
            out = os.path.join(temp, "out")
            environ = {"GITHUB_ACTIONS": "true", "RUNNER_TEMP": temp, "GITHUB_OUTPUT": out}
            ghspend.note({("", 5000): {"counted": 7, "free": 1}}, environ)
            with patch.dict(os.environ, environ), redirect_stdout(io.StringIO()):
                self.assertEqual(github_spend.main(["output"]), 0)
            with open(out, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "spend=5000:7:1\n")

    def test_write_takes_the_earlier_jobs_from_the_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            environ = {"GITHUB_ACTIONS": "true", "RUNNER_TEMP": temp, "SPEND_PREPARE": "5000:120:3", "SPEND_FILE": "5000:1:0", "SPEND_BAD-NAME": "5000:1:0"}
            ghspend.note({("", 5000): {"counted": 20, "free": 0}}, environ)
            with patch.dict(os.environ, environ):
                found = github_spend.jobs_from_env("file")
        self.assertEqual(found, {"prepare": "5000:120:3", "file": "5000:20:0"}, "the job's own count, never an output under its name")

    def test_write_appends_one_line_and_never_fails(self):
        written = []
        environ = {"GITHUB_WORKFLOW_REF": "org/control/.github/workflows/schedule.yml@refs/heads/main", "GITHUB_RUN_ID": "55",
                   "GITHUB_RUN_ATTEMPT": "2", "IN_SCHEDULE": "shift-doctor", "SPEND_PREPARE": "5000:12:0", "RUNNER_TEMP": ""}
        with patch.dict(os.environ, environ), patch.object(github_spend.config, "load", return_value=types.SimpleNamespace(control_repo="control")), \
                patch.object(github_spend.runtime, "require_control_repo"), patch.object(github_spend.runtime, "github_from_env", return_value="gh"), \
                patch.object(github_spend.ledgerwrite, "append", side_effect=lambda gh, cfg, title, text: written.append((title, text))), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(github_spend.main(["write", "file"]), 0)
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0][0], "GitHub spend")
        self.assertIn("run=55 attempt=2 workflow=schedule schedule=shift-doctor jobs=prepare/5000:12:0 ", written[0][1])
        with patch.dict(os.environ, environ), patch.object(github_spend.config, "load", side_effect=RuntimeError("no")), \
                redirect_stdout(io.StringIO()) as said:
            self.assertEqual(github_spend.main(["write", "file"]), 0)
        self.assertIn("::warning::this run's GitHub spend was not written down", said.getvalue())

    def test_the_forges_tick_writes_by_its_own_identity(self):
        """It holds no run's pass, which every other job on the forge asks with. A run there keeps asking with its own."""
        HUB = "https://broker.example"
        for workflow in ("tick", "work"):
            environ = {"GITHUB_WORKFLOW_REF": f"org/control/.forgejo/workflows/{workflow}.yml@refs/heads/main", "GITHUB_RUN_ID": "55", "SPEND_PLAN": "5000:12:0", "RUNNER_TEMP": ""}
            written = []
            with self.subTest(workflow=workflow), patch.dict(os.environ, environ), patch.object(github_spend.brokerclient, "on_forge", return_value=True), \
                    patch.object(github_spend.config, "load", return_value=types.SimpleNamespace(control_repo="control")), \
                    patch.object(github_spend.runtime, "require_control_repo"), \
                    patch.object(github_spend.brokerclient, "identity_token", side_effect=lambda broker: f"token for {broker}"), \
                    patch.object(github_spend.homes, "by_home", side_effect=lambda gh, cfg, identity, writer: ("its identity", identity(HUB), writer(HUB) is not None)), \
                    patch.object(github_spend.jobclients, "control", return_value=("its pass",)), \
                    patch.object(github_spend.ledgerwrite, "append", side_effect=lambda gh, cfg, title, text: written.append((gh, text))), \
                    redirect_stdout(io.StringIO()) as said:
                self.assertEqual(github_spend.main(["write", workflow]), 0)
            self.assertEqual(len(written), 1, said.getvalue())
            self.assertEqual(written[0][0], ("its identity", f"token for {HUB}", True) if workflow == "tick" else ("its pass",))
            self.assertIn(f"workflow={workflow} ", written[0][1])


@patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class TheLedgerAndTheDoctor(unittest.TestCase):
    def test_kept_in_the_store_and_fetched_by_name_only(self):
        self.assertEqual(ledgerstore.REGISTRY["github_spend"], (ghspend.TITLE, ghspend.MONTHS))
        self.assertIn("github_spend", ledgerstore.NOT_FETCHED)

    def test_the_doctor_reads_a_line_of_the_store_alone(self):
        """Through the reader every ledger has (ledgerread.comments): the copies, and the lines written in the store alone."""
        def stamp(**back):
            return (NOW - timedelta(**back)).strftime("%Y-%m-%dT%H:%M:%SZ")
        text = ghspend.line(2, 1, "tick", "", {"tick": "5000:300:0"}, NOW - timedelta(minutes=20))
        part = {"schema": 1, "ledger": "github_spend", "months": ledgerstore.months_back(NOW, 2), "since": stamp(days=1),
                "complete": {"at": stamp(minutes=4), "watermark": 7, "months": ledgerstore.months_back(NOW, 2), "refused": []},
                "sources": [{"source": "github", "from": None, "to": stamp(days=2)}, {"source": "store", "from": stamp(days=2), "to": None}],
                "lines": [{"key": "st-" + "a" * 32, "comment_id": 10 ** 15 + 3, "body": text, "author": BOT, "at": stamp(minutes=20), "mirror_issue": None,
                           "month": NOW.strftime("%Y-%m"), "direct": True}]}
        cfg = types.SimpleNamespace(limit=lambda _n: 10, ledger_sources={"github_spend": "store"}, org="o", control_repo="c")
        with patch.object(ledgerread, "state_issues", return_value=[]), redirect_stdout(io.StringIO()) as said:
            found, info = ledgerread.comments(None, cfg, ghspend.TITLE, NOW, {"github_spend": part}, since=NOW - timedelta(minutes=70))
            self.assertEqual((info["source"], [entry["run"] for entry in ghspend.entries(found, BOT)]), ("store", [2]))
            with patch.object(ledgerread, "_MEMO", None), patch.object(github_spend.runtime, "ledger_comments", return_value=[]):
                with self.assertRaises(ledgerread.NoCopy):
                    ledgerread.comments(None, cfg, ghspend.TITLE, NOW, {}, since=NOW - timedelta(minutes=70))
                cfg.ledger_sources = {"github_spend": "dual"}
                self.assertEqual(ledgerread.comments(None, cfg, ghspend.TITLE, NOW, {}, since=NOW - timedelta(minutes=70))[0], [])
        self.assertIn("written to the session store (dual), and this job has no copy", said.getvalue())

    def test_the_doctors_line(self):
        lines = [ghspend.line(2, 1, "schedule", "shift-doctor", {"prepare": "5000:300:0"}, NOW - timedelta(minutes=30))]
        found = ghspend.split(ghspend.entries([comment(text) for text in lines], BOT), NOW)
        spend = json.loads(json.dumps({"budgets": {ghspend.key_text(k): v for k, v in found.items()}, "lines": 1}))
        findings, problems = doctor.run_checks({"github_spend": spend, "taken_at": "2026-12-14T17:20:00Z", "checks": ["github_spend"]}, None)
        self.assertEqual(problems, [])
        self.assertEqual(len(findings), 1)
        report = findings[0]
        self.assertEqual((report.key, report.check, report.severity, report.action), ("github_spend:2026-12-14", "github_spend", "info", "none"))
        self.assertIn("schedule shift-doctor/prepare 300", report.summary)
        quiet, _ = doctor.run_checks({"github_spend": {"budgets": {}, "lines": 0}, "taken_at": "2026-12-14T17:20:00Z", "checks": ["github_spend"]}, None)
        self.assertEqual(quiet[0].summary, "No run wrote down any GitHub calls in the last hour.")
        none, _ = doctor.run_checks({"github_spend": {}, "taken_at": "2026-12-14T17:20:00Z", "checks": ["github_spend"]}, None)
        self.assertEqual(none, [], "an unread ledger says nothing")


if __name__ == "__main__":
    unittest.main()
