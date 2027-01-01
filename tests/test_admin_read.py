"""`admin-read` (docs/admin.md): the observe job asks the broker for the
business's admin numbers and hands them on as its output; the model job
writes them as `_admin.json`; the prompt says they are aggregates only.

    python3 -m unittest discover -s tests -v
"""

import base64
import json
import os
import sys
import tempfile
import unittest
from fake_github import own_business, own_policy  # noqa: F401  (this repository's files, for what any business's hold)
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import doctor  # noqa: E402
import schedule  # noqa: E402
from agentlib import brokerclient, config, schedules  # noqa: E402

JOB = "---\nname: Funnel\nwhen: mon 09:00\ntools: [admin-read]\n---\nThe week's funnel numbers, in short, for the owner.\n"


class AdminRead(unittest.TestCase):
    def test_the_tool_and_the_prompt(self):
        job = schedules.parse("funnel", JOB)
        self.assertEqual(job.tools, ("admin-read",))
        text, _ = schedule.build_prompt(own_business(), job, [], datetime(2026, 11, 30, tzinfo=timezone.utc))
        self.assertIn("aggregates only", text)

    def test_the_observe_job_asks_with_its_identity_and_hands_the_answer_on(self):
        outputs = {}
        answer = {"schema": 1, "taken_at": "2026-11-30T08:00:00Z", "results": {"comment_trends": {"status": "ok", "data": {"total": 41}}}}
        with mock.patch.object(brokerclient, "post", lambda broker, path, token, body, timeout=None, max_bytes=None: (200, answer) if path == "/v1/admin/read"
                               and token() == "id-token" and body == {"schema": 1} and timeout == doctor.ADMIN_READ_WAIT else (500, {})), \
             mock.patch.dict(os.environ, {"ADMIN_READS": ""}), \
             mock.patch.object(doctor, "__name__", "doctor"), \
             mock.patch("agentlib.runtime.set_output", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(doctor, "hand_on", lambda name, value: outputs.__setitem__(name, value)):
            doctor.admin_numbers("http://broker:8080", lambda broker: "id-token")
        data = json.loads(base64.b64decode(outputs["admin"]))
        self.assertEqual(data["results"]["comment_trends"]["data"]["total"], 41)

    def test_a_schedule_names_its_reads(self):
        job = schedules.parse("cost", JOB.replace("tools: [admin-read]", "tools: [admin-read]\nadmin_reads: [cost_guard, funnel_health]"))
        self.assertEqual(job.admin_reads, ("cost_guard", "funnel_health"))
        self.assertEqual(schedules.parse("funnel", JOB).admin_reads, ())
        for bad in ("admin_reads: []", "admin_reads: [cost_guard, cost_guard]", "admin_reads: [Cost Guard]", "admin_reads: cost_guard",
                    "admin_reads: [" + ", ".join(f"q{n}" for n in range(schedules.MAX_ADMIN_READS + 1)) + "]"):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                schedules.parse("cost", JOB.replace("tools: [admin-read]", "tools: [admin-read]\n" + bad))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("cost", JOB.replace("tools: [admin-read]", "tools: [github-read]\nadmin_reads: [cost_guard]"))

    def observe(self, reads: str, answers):
        """doctor.admin_numbers with ADMIN_READS set; (bodies posted, outputs)."""
        outputs, bodies = {}, []

        def post(broker, path, token, body, timeout=None, max_bytes=None):
            bodies.append(body)
            return answers.pop(0)
        with mock.patch.object(brokerclient, "post", post), mock.patch.dict(os.environ, {"ADMIN_READS": reads}), \
             mock.patch("agentlib.runtime.set_output", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(doctor, "hand_on", lambda name, value: outputs.__setitem__(name, value)):
            doctor.admin_numbers("http://broker:8080", lambda broker: "id-token")
        return bodies, outputs

    def test_a_job_that_did_not_ask_for_a_money_read_never_receives_it(self):
        """The observe job asks for the named reads alone, and
        keeps only those, whatever the broker answers."""
        answer = {"schema": 1, "taken_at": "2026-11-30T08:00:00Z", "results": {
            "dm_rules": {"status": "ok", "data": {"count": 3}}, "cost_guard": {"status": "ok", "data": {"usd": 812.5}}}}
        bodies, outputs = self.observe('["dm_rules"]', [(200, answer)])
        self.assertEqual(bodies, [{"schema": 1, "queries": ["dm_rules"]}])
        data = json.loads(base64.b64decode(outputs["admin"]))
        self.assertEqual(list(data["results"]), ["dm_rules"])
        self.assertNotIn("812.5", json.dumps(data))
        # A broker older than named reads refuses them: never asked again without
        # names, which would read every query.
        bodies, outputs = self.observe('["dm_rules"]', [(400, {"error": "bad_request"}), (200, answer)])
        self.assertEqual((bodies, outputs), ([{"schema": 1, "queries": ["dm_rules"]}], {"admin_why": "the account broker is older than named admin reads"}))
        # A value that is not a list of names reads nothing at all.
        for bad in ('"dm_rules"', '["DM rules"]', "not json"):
            self.assertEqual(self.observe(bad, [(200, answer)]), ([], {"admin_why": "this job's admin_reads is not a list of query names"}), bad)

    def test_the_model_job_writes_them_or_says_there_are_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = base64.b64encode(json.dumps({"schema": 1, "results": {"x": {"status": "refused", "why": "$.a: free text"}}}).encode()).decode()
            schedule.write_admin(tmp, text)
            with open(os.path.join(tmp, schedule.ADMIN_FILE)) as handle:
                self.assertEqual(json.load(handle)["results"]["x"]["status"], "refused")
            schedule.write_admin(tmp, "not base64 !")
            with open(os.path.join(tmp, schedule.ADMIN_FILE)) as handle:
                self.assertIsNone(json.load(handle)["results"])


class Unanswered(unittest.TestCase):
    """A job whose admin reads did not answer says so at the top of its
    digest, from the observe job's own output, never left to the model
    (2026-12-02: the other company's funnel-doctor and new-post-24h ran on 500s)."""

    def job(self):
        return schedules.parse("funnel", JOB.replace("tools: [admin-read]", "tools: [admin-read]\nadmin_reads: [funnel_health, dm_rules]"))

    def numbers(self, results):
        return base64.b64encode(json.dumps({"schema": 1, "results": results}).encode()).decode()

    def test_the_observe_job_says_why_none_came(self):
        _bodies, outputs = AdminRead.observe(self, '["funnel_health"]', [(502, {"error": "x", "reason": "initialize_timeout"})])
        self.assertEqual(outputs, {"admin_why": "the broker answered 502 (initialize_timeout)"})
        _bodies, outputs = AdminRead.observe(self, '["funnel_health"]', [(500, {"error": "internal"})])
        self.assertEqual(outputs, {"admin_why": "the broker answered 500"})

    def test_a_restart_is_told_apart_from_no_numbers(self):
        """ticket 401: a read that got nothing because the broker was
        restarting says so on the card, apart from a business with none."""
        def post(*_args, **_kwargs):
            raise brokerclient.NoToken("the account broker at x is not usable: it is restarting", restarting=True)
        outputs = {}
        with mock.patch.object(brokerclient, "post", post), mock.patch.dict(os.environ, {"ADMIN_READS": '["funnel_health"]'}), \
             mock.patch("agentlib.runtime.set_output", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(doctor, "hand_on", lambda name, value: outputs.__setitem__(name, value)):
            doctor.admin_numbers("http://broker:8080", lambda broker: "id-token")
        self.assertEqual(outputs, {"admin_why": "the account broker was restarting (a lab update) and did not answer in time"})
        line = schedule.admin_unanswered(self.job(), "", outputs["admin_why"])
        self.assertIn("(the account broker was restarting (a lab update) and did not answer in time)", line)

    def test_the_digest_names_each_read_that_did_not_answer(self):
        job = self.job()
        self.assertEqual(schedule.admin_unanswered(job, self.numbers({"funnel_health": {"status": "ok", "data": {}}, "dm_rules": {"status": "ok", "data": {}}}), ""), "")
        line = schedule.admin_unanswered(job, self.numbers({"funnel_health": {"status": "failed", "why": "timeout"}, "dm_rules": {"status": "ok", "data": {}}}), "")
        self.assertEqual(line, "**These admin reads did not answer this run:** funnel_health (failed: timeout). "
                               "Nothing in this digest about them comes from the admin system.\n\n")
        none = schedule.admin_unanswered(job, "", "the broker answered 500")
        self.assertEqual(none, "**The admin numbers did not answer this run** (the broker answered 500): nothing in this digest comes from the "
                               "admin system (funnel_health, dm_rules).\n\n")
        self.assertEqual(schedule.admin_unanswered(schedules.parse("x", JOB.replace("admin-read", "github-read")), "", ""), "")
        self.assertNotIn("<", schedule.admin_unanswered(job, "", "<script>"), "only plain reasons are shown")

    def test_the_tickets_job_gets_the_numbers_and_the_reason(self):
        with open(os.path.join(os.path.dirname(HERE), ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("admin_why: ${{ steps.observe.outputs.admin_why }}", text)
        tickets = text[text.index("- name: Decide which tickets to file"):]
        tickets = tickets[:tickets.index("run: python3 scripts/schedule.py tickets")]
        # The numbers themselves come in the observe job's sealed file, never in a step's env (the log).
        self.assertNotIn("ADMIN_NUMBERS:", tickets)
        self.assertIn("ADMIN_NUMBERS", schedule.OBSERVED)
        self.assertIn("ADMIN_WHY: ${{ needs.observe.outputs.admin_why }}", tickets)


if __name__ == "__main__":
    unittest.main()
