"""Owners only (docs/schedules.md, "Owners only"): a job whose
digest is for the company's owners alone. Its issue holds a stub; its text
goes from the file job to the `keep` job and through the account broker to
the session store. Fixtures only: made-up jobs and runs.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T
from fake_github import NOW

from agentlib import brokerclient, ownersdigest, quiet, schedcatalog, schedules

import doctor  # scripts/doctor.py
import schedule  # scripts/schedule.py
import session_tick  # scripts/session_tick.py
from test_schedule_cadence import local_cfg

JOB = ("---\nname: Cost guard\nwhen: daily 07:05\ntools: [admin-read]\nadmin_reads: [cost_guard]\naudience: owners\n{extra}---\n"
       "Yesterday's cost and margin, for the owners: what moved and why.\n")
SECRET_LINE = "Spend yesterday: $812.50, margin 41%."


class TheFile(unittest.TestCase):
    def test_owners_only_is_a_digest_that_files_nothing(self):
        job = schedules.parse("cost-guard", JOB.format(extra=""))
        self.assertEqual(job.audience, "owners")
        self.assertEqual(schedules.parse("cost-guard", JOB.format(extra="").replace("audience: owners\n", "")).audience, "members")
        for extra in ("may_file: 1\n", "visibility: public\n", "may_propose: 1\n", "kind: doctor\n", "rota: projects\n"):
            with self.assertRaises(schedules.ScheduleError, msg=extra):
                schedules.parse("cost-guard", JOB.format(extra=extra))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("cost-guard", JOB.format(extra="").replace("audience: owners", "audience: everyone"))

    def test_the_catalog_says_so_and_an_older_store_never_gets_it_without(self):
        job = schedules.parse("cost-guard", JOB.format(extra=""))
        (event,) = schedcatalog.catalog_events("example", "example", [job], None, None, "America/Los_Angeles", 3, NOW)
        self.assertEqual(event["payload"]["audience"], "owners")
        members = schedules.parse("cost-guard", JOB.format(extra="").replace("audience: owners\n", ""))
        (plain,) = schedcatalog.catalog_events("example", "example", [members], None, None, "America/Los_Angeles", 3, NOW)
        self.assertNotIn("audience", plain["payload"], "a members job's record is as it was")
        event["payload"]["purpose"] = "Cost"
        self.assertIsNone(session_tick.older_store_copy(event, "payload.key_not_allowed:audience"))
        self.assertIsNone(session_tick.older_store_copy(event, "payload.key_not_allowed:purpose"),
                          "not even when the store refuses another key: never sent without its audience")


class ItsPage(unittest.TestCase):
    """An owners-only job that keeps a page (docs/pages.md, "A job's own page"): its run's grant is on its own
    issue, so the catalog names that issue's session (`page_session`) for the store to mark the owners' too."""

    PAGE_JOB = JOB.replace("audience: owners\n", "audience: owners\npage: true\npage_audience: owners\n")

    def events(self, text, anchors):
        job = schedules.parse("cost-guard", text.format(extra=""))
        (event,) = schedcatalog.catalog_events("example", "example", [job], None, None, "America/Los_Angeles", 3, NOW, page_anchors=anchors)
        return event

    def test_the_catalog_names_the_issue_session_for_an_owners_page_job_only(self):
        event = self.events(self.PAGE_JOB, {"cost-guard": "github:42#9101"})
        self.assertEqual((event["payload"]["audience"], event["payload"]["page_session"]), ("owners", "github:42#9101"))
        self.assertEqual(event["session"]["anchor"], "schedule:cost-guard", "the job's own record stays in its own session")
        self.assertNotIn("page_session", self.events(self.PAGE_JOB, {})["payload"], "no issue yet: none")
        self.assertNotIn("page_session", self.events(self.PAGE_JOB, {"cost-guard": "schedule:cost-guard"})["payload"], "only an issue's")
        self.assertNotIn("page_session", self.events(JOB, {"cost-guard": "github:42#9101"})["payload"], "no page: none")
        members = self.PAGE_JOB.replace("page_audience: owners\n", "").replace("\naudience: owners\n", "\n")
        self.assertNotIn("page_session", self.events(members, {"cost-guard": "github:42#9101"})["payload"], "a members' job marks nothing")

    def test_an_older_store_gets_the_job_without_it_and_never_without_its_audience(self):
        event = self.events(self.PAGE_JOB, {"cost-guard": "github:42#9101"})
        older = session_tick.older_store_copy(event, "payload_key_not_allowed:page_session")
        self.assertEqual(older["payload"], {k: v for k, v in event["payload"].items() if k != "page_session"})
        self.assertEqual(older["payload"]["audience"], "owners")
        self.assertEqual(older["source"]["key"], f"schedule/cost-guard/{schedcatalog._digest(older['payload'])}")
        self.assertIsNone(session_tick.older_store_copy(event, "payload_key_not_allowed:audience"))

    def test_the_tick_finds_the_issue_the_planner_does(self):
        job = schedules.parse("cost-guard", self.PAGE_JOB.format(extra=""))
        other = schedules.parse("other", JOB.format(extra=""))
        reader = mock.Mock(warnings=[], cfg=mock.Mock(org="example-org", control_repo="agents"))
        reader.cfg.label.return_value = "agent-state"
        reader.gh.issues.return_value = []
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY_ID": "42"}), \
                mock.patch.object(session_tick.runtime, "titled_issue", return_value={"number": 9101}) as found:
            self.assertEqual(session_tick.page_anchors(reader, [job, other]), {"cost-guard": "github:42#9101"})
        self.assertEqual(found.call_args.args[2], "Cost guard", "the issue titled with the job's name")
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY_ID": "42"}), mock.patch.object(session_tick.runtime, "titled_issue", return_value=None):
            self.assertEqual(session_tick.page_anchors(reader, [job]), {}, "before its first run opened it")
        self.assertIn("no issue titled exactly 'Cost guard' carries the agent-state label", reader.warnings[-1])
        # A reader that answers oddly, or fails, is said, never raised: a diagnostic never breaks the tick.
        for answer in (mock.Mock(), RuntimeError("boom")):
            reader.gh.issues.return_value, reader.gh.issues.side_effect = (answer, None) if not isinstance(answer, Exception) else ([], answer)
            with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY_ID": "42"}), mock.patch.object(session_tick.runtime, "titled_issue", return_value=None):
                self.assertEqual(session_tick.page_anchors(reader, [job]), {})
            self.assertIn("could not read the issues: ", reader.warnings[-1])


class KeptOnlySoLong(unittest.TestCase):
    """`keep_days`, its refusals and its stub."""

    def test_keep_days_and_never_with_may_file(self):
        plain = JOB.format(extra="").replace("audience: owners\n", "")
        self.assertEqual(schedules.parse("cost-guard", plain.replace("admin_reads", "keep_days: 30\nadmin_reads")).keep_days, 30)
        with self.assertRaises(schedules.ScheduleError) as refused:
            schedules.parse("cost-guard", plain.replace("admin_reads", "keep_days: 30\nmay_file: 1\nadmin_reads"))
        self.assertIn("a job whose notes are kept only 30 days cannot file tickets, which are kept", str(refused.exception))
        for bad in ("keep_days: 0\n", "keep_days: 366\n", "keep_days: true\n", "keep_days: 30\nvisibility: public\n"):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                schedules.parse("cost-guard", plain.replace("admin_reads", bad + "admin_reads"))
        job = schedules.parse("cost-guard", plain.replace("admin_reads", "keep_days: 30\nadmin_reads"))
        (event,) = schedcatalog.catalog_events("example", "example", [job], None, None, "America/Los_Angeles", 3, NOW)
        self.assertEqual((event["payload"]["keep_days"], "audience" in event["payload"]), (30, False))
        self.assertIsNone(session_tick.older_store_copy(event, "payload.key_not_allowed:keep_days"), "never sent without it")

    def test_the_stub_says_how_long_and_holds_no_word(self):
        stub = ownersdigest.stub("cost-guard", ["- Note: " + SECRET_LINE, quiet.found_marker(True, "new")], owners=False, keep_days=30)
        self.assertTrue(stub.startswith("**Kept 30 days.**"))
        self.assertNotIn("For owners only", stub)
        self.assertNotIn("812", stub)


class Packing(unittest.TestCase):
    def test_the_stub_holds_no_words_and_the_pack_round_trips(self):
        footer = ["- Note: " + SECRET_LINE, "Schedule `cost-guard` (daily 07:05 America/Los_Angeles), model hive.",
                  quiet.found_marker(True, "new"), quiet.inputs_marker("0123456789abcdef")]
        stub = ownersdigest.stub("cost-guard", footer)
        self.assertTrue(stub.startswith(ownersdigest.STUB))
        self.assertNotIn("812", stub)
        self.assertEqual(quiet.read_inputs(stub), "0123456789abcdef")
        packed = ownersdigest.pack("Cost guard:\n2026-11-27", SECRET_LINE, "https://github.com/example-org/control/issues/7")
        self.assertEqual(ownersdigest.unpack(packed), {"title": "Cost guard: 2026-11-27", "body": SECRET_LINE,
                                                        "digest_url": "https://github.com/example-org/control/issues/7"})
        long = ownersdigest.unpack(ownersdigest.pack("t", "x" * (ownersdigest.MAX_CHARS + 10), None))
        self.assertEqual(len(long["body"]), ownersdigest.MAX_CHARS)
        self.assertTrue(long["body"].endswith("than the store keeps.)"))
        for bad in ("", "not base64 !", "eJwDAAAAAAE="):
            self.assertIsNone(ownersdigest.unpack(bad), bad)


class FileJob(T.Base):
    """The file job writes the stub to the issue and hands the text on."""
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="cost-guard", IN_ACCOUNT="1")
        self.text = JOB.format(extra="")
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, self.text)),
                        mock.patch.object(schedule.config, "load", lambda path=None: local_cfg())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def file(self):
        outputs = {}
        result = {"ok": True, "model": "hive", "fingerprint": "0123456789abcdef"}
        self.put("schedule-file", "tickets.json", {"digest": "# Cost guard\n\n" + SECRET_LINE + "\n", "tickets": [], "notes": [], "result": result})
        with mock.patch.dict(os.environ, {"TODAY": "2026-11-27", "GITHUB_RUN_ID": "78"}), \
             mock.patch.object(schedule.runtime, "set_output", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(schedule, "hand_on", lambda name, value: outputs.__setitem__(name, value)):
            schedule.file()
        ((_, _, title, body, labels, _a),) = self.control.did("create_issue")
        return title, body, labels, outputs

    def test_the_issue_holds_a_stub_and_the_text_goes_to_the_keep_job(self):
        title, body, labels, outputs = self.file()
        self.assertNotIn("812", body)
        self.assertIn("For owners only", body)
        self.assertIn("schedule:cost-guard", labels, "the run counts as done, as for any job")
        self.assertIsNotNone(quiet.read_found(body), "the system's own marks stay on the issue")
        # In the file job's sealed file for the keep job, never a job output (agentlib/sealed.py).
        self.assertNotIn("owners_digest", outputs)
        kept = ownersdigest.unpack(outputs["OWNERS_DIGEST"])
        self.assertIn(SECRET_LINE, kept["body"])
        self.assertEqual(kept["title"], title)

    def test_a_members_job_kept_only_so_long_files_a_stub_too(self):
        self.text = JOB.format(extra="keep_days: 30\n").replace("audience: owners\n", "")
        _title, body, _labels, outputs = self.file()
        self.assertNotIn("812", body)
        self.assertIn("Kept 30 days", body)
        self.assertIn(SECRET_LINE, ownersdigest.unpack(outputs["OWNERS_DIGEST"])["body"])

    def test_a_members_job_is_as_before(self):
        self.text = JOB.format(extra="").replace("audience: owners\n", "")
        _title, body, _labels, outputs = self.file()
        self.assertIn(SECRET_LINE, body)
        self.assertNotIn("owners_digest", outputs)
        self.assertNotIn("OWNERS_DIGEST", outputs)


class Reads(unittest.TestCase):
    def test_an_owners_only_job_says_so_when_it_reads(self):
        bodies = []

        def post(broker, path, token, body, timeout=None, max_bytes=None):
            bodies.append(body)
            return 200, {"schema": 1, "results": {}}
        for audience, wanted in (("owners", {"schema": 1, "queries": ["cost_guard"], "audience": "owners"}),
                                 ("members", {"schema": 1, "queries": ["cost_guard"]})):
            bodies.clear()
            with mock.patch.object(brokerclient, "post", post), \
                 mock.patch.dict(os.environ, {"ADMIN_READS": '["cost_guard"]', "SCHEDULE_AUDIENCE": audience}), \
                 mock.patch("agentlib.runtime.set_output", lambda name, value: None), mock.patch.object(doctor, "hand_on", lambda name, value: None):
                doctor.admin_numbers("http://broker:8080", lambda broker: "id-token")
            self.assertEqual(bodies, [wanted], audience)


class Keep(unittest.TestCase):
    """The `keep` job: the text to the broker with this job's identity."""

    def keep(self, answers, packed=None, schedule_id="cost-guard"):
        sent = []

        def post(broker, path, token, body, timeout=None, max_bytes=None):
            sent.append((path, token(), body))
            return answers.pop(0)
        packed = ownersdigest.pack("Cost guard: 2026-11-27", SECRET_LINE, None) if packed is None else packed
        with mock.patch.object(brokerclient, "post", post):
            code = doctor.keep_digest("http://broker:8080", lambda broker: "id-token", schedule_id, packed)
        return code, sent

    def test_it_sends_the_digest_once_and_a_refusal_fails_the_job(self):
        code, sent = self.keep([(200, {"schema": 1, "status": "written"})])
        self.assertEqual(code, 0)
        self.assertEqual(sent, [("/v1/schedule/digest", "id-token", {"schema": 1, "schedule": "cost-guard", "title": "Cost guard: 2026-11-27",
                                                                     "body": SECRET_LINE, "digest_url": None})])
        self.assertEqual(self.keep([(409, {"error": {"code": "not_owners_only"}})])[0], 1)
        self.assertEqual(self.keep([(200, {})], packed="nothing"), (0, []), "no digest: nothing asked")
        self.assertEqual(self.keep([(200, {})], schedule_id="../x"), (1, []))


if __name__ == "__main__":
    unittest.main()
