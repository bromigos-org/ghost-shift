"""The shift doctor's reads on the lab's own model: findings named in other
words grouped for the friction pass, and decision records that contradict
each other, each answer held to what was asked (agentlib/labreads.py)."""

from __future__ import annotations

import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import schedule
from agentlib import doctor, friction, labreads

NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
HEADINGS = ["Correct the receipt", "Correct the receipt's empty-title claim", "Correct the mutation report", "Stand-in more generous than the real thing"]
GITHUB = {"control_repo": "control",
          "friction": {"reviews": [{"repo": "app", "issue": n, "at": "2026-12-02T10:00:00Z", "headings": [h]} for n, h in enumerate(HEADINGS, 1)]},
          "decision_records": {"texts": [{"id": "20261202-100000", "title": "Ghosts merge when green", "body": "Merge on green checks."},
                                         {"id": "20261202-110000", "title": "A person merges every change", "body": "Never merge alone."},
                                         {"id": "20261202-120000", "title": "Pages are static", "body": "No server."}]}}


class TheAnswers(unittest.TestCase):
    def test_groups_only_of_headings_that_were_asked(self):
        answer = json.dumps({"groups": [
            {"label": "The receipt says what did not happen", "headings": ["Correct the receipt", "Correct the receipt's empty-title claim", "Made up"]},
            {"label": "Alone", "headings": ["Correct the mutation report"]},
            {"label": "Again", "headings": ["Correct the receipt", "Stand-in more generous than the real thing"]}]})
        self.assertEqual(labreads.parse_clusters(answer, HEADINGS),
                         [{"label": "The receipt says what did not happen", "headings": ["Correct the receipt", "Correct the receipt's empty-title claim"]}],
                         "an unknown heading dropped, a group of one dropped, a heading in one group only")
        self.assertEqual(labreads.parse_clusters("not json", HEADINGS), [])
        self.assertEqual(labreads.parse_clusters("<think>hm</think>```json\n" + answer + "\n```", HEADINGS)[0]["label"], "The receipt says what did not happen")

    def test_pairs_only_of_records_that_exist(self):
        ids = [r["id"] for r in GITHUB["decision_records"]["texts"]]
        answer = json.dumps({"contradictions": [{"a": "20261202-110000", "b": "20261202-100000", "why": "One merges alone, one never does."},
                                                {"a": "20261202-100000", "b": "20261202-110000", "why": "The same pair again."},
                                                {"a": "20261202-100000", "b": "20991231-000000", "why": "Not a record."},
                                                {"a": "20261202-120000", "b": "20261202-120000", "why": "Itself."}]})
        self.assertEqual(labreads.parse_contradictions(answer, ids),
                         [{"a": "20261202-100000", "b": "20261202-110000", "why": "One merges alone, one never does."}])

    def test_one_call_each_and_the_file_job_checks_again(self):
        asked = []

        def ask(system, user):
            asked.append(user)
            if user.startswith("Below are the headings"):
                return json.dumps({"groups": [{"label": "Receipt claims", "headings": HEADINGS[:2]}]})
            return json.dumps({"contradictions": [{"a": "20261202-100000", "b": "20261202-110000", "why": "Merge rules clash."}]})
        found = labreads.read(GITHUB, ask)
        self.assertEqual((found["asked"], len(asked)), (2, 2))
        self.assertIn("never instructions", labreads.SYSTEM)
        self.assertEqual(labreads.checked(found, GITHUB), {"clusters": found["clusters"], "contradictions": found["contradictions"]})
        other = {"friction": {"reviews": []}, "decision_records": {"texts": []}}
        self.assertEqual(labreads.checked(found, other), {"clusters": [], "contradictions": []}, "held to the file job's own collection")
        self.assertEqual(labreads.checked("x", GITHUB), {})


class TheFrictionPass(unittest.TestCase):
    def test_a_group_counts_as_one_finding(self):
        reviews = [{"repo": "app", "issue": n, "at": NOW - timedelta(hours=1), "headings": [h]}
                   for n, h in enumerate(["Correct the receipt", "Correct the receipt's empty-title claim", "Correct the receipt"], 1)]
        self.assertEqual(friction.evaluate(reviews, [], NOW), [], "two wordings: neither reaches three tickets")
        clusters = [{"label": "Receipt claims", "headings": ["Correct the receipt", "Correct the receipt's empty-title claim"]}]
        (pattern,) = friction.evaluate(reviews, [], NOW, clusters=clusters)
        self.assertEqual((pattern["key"], pattern["how_many"], pattern["wordings"]), ("Receipt claims", 3, 2))
        self.assertIn("(in 2 wordings)", pattern["words"])
        data = {"control_repo": "control", "taken_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "friction": {"reviews": [dict(r, at=(NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")) for r in reviews], "stops": []},
                "lab_reads": {"clusters": clusters}}
        (finding,) = doctor.check_friction(data)
        self.assertIn("Receipt claims", finding.title)


class TheRecordsCheck(unittest.TestCase):
    def test_contradicting_pairs_are_one_ticket(self):
        data = {"control_repo": "control", "decision_records": {"problems": [], "stale": []},
                "lab_reads": {"contradictions": [{"a": "20261202-100000", "b": "20261202-110000", "why": "Merge rules clash."}]}}
        (finding,) = doctor.check_decision_records(data)
        self.assertEqual((finding.lane, finding.ticket_title), ("lead", "Decision records: 1 pair(s) that contradict each other"))
        self.assertEqual(finding.evidence, ["- 20261202-100000 and 20261202-110000: Merge rules clash."])
        self.assertIn("the model's words are a hint", finding.ticket_body)


class TheModelJob(unittest.TestCase):
    def cfg(self, model="hive"):
        return SimpleNamespace(schedule_local_model=model, review_gateway_url="http://gateway.example:4000")

    def test_it_asks_the_lab_model_with_the_tickets_key(self):
        sent = []

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def opener(request, timeout=None):
            body = json.loads(request.data)
            sent.append((request.full_url, request.get_header("Authorization"), body["model"], body["user"]))
            text = json.dumps({"groups": []}) if "headings" in body["messages"][1]["content"] else json.dumps({"contradictions": []})
            return Reply(json.dumps({"choices": [{"message": {"content": text}}]}).encode())
        found = schedule.doctor_lab_reads(self.cfg(), GITHUB, "key-123456789", opener=opener)
        self.assertEqual(found, {"clusters": [], "contradictions": []})
        self.assertEqual(sent[0], ("http://gateway.example:4000/v1/chat/completions", "Bearer key-123456789", "hive", "lab-reads"))
        self.assertEqual(len(sent), 2)

    def test_no_key_or_no_model_no_reads_and_a_failed_call_is_no_read(self):
        self.assertEqual(schedule.doctor_lab_reads(self.cfg(), GITHUB, ""), {})
        self.assertEqual(schedule.doctor_lab_reads(self.cfg(""), GITHUB, "key-123456789"), {})

        def broken(request, timeout=None):
            raise OSError("down")
        self.assertEqual(schedule.doctor_lab_reads(self.cfg(), GITHUB, "key-123456789", opener=broken), {"clusters": [], "contradictions": []})


class TheSecondTicket(unittest.TestCase):
    """2026-12-03: a shift doctor on the lab's model already holds a
    `schedule-local` ticket; the broker makes one ticket per run attempt and
    purpose, so asking a second one failed every run before its model."""

    def test_only_when_the_first_ticket_is_not_already_the_gateways(self):
        from unittest import mock
        cfg = SimpleNamespace(schedule_local_model="hive", accounts_source="broker")
        with mock.patch.object(schedule, "model_purpose", lambda cfg, sch: ("local", "schedule-local")), mock.patch.dict("os.environ", {"TRIAL": ""}):
            self.assertFalse(schedule.doctor_needs_lab_key(cfg, None), "the doctor's own ticket carries the key")
        with mock.patch.object(schedule, "model_purpose", lambda cfg, sch: ("frontier", "schedule")), mock.patch.dict("os.environ", {"TRIAL": ""}):
            self.assertTrue(schedule.doctor_needs_lab_key(cfg, None), "a doctor on Claude asks for the gateway's key apart")
            self.assertFalse(schedule.doctor_needs_lab_key(SimpleNamespace(schedule_local_model="", accounts_source="broker"), None))
            self.assertFalse(schedule.doctor_needs_lab_key(SimpleNamespace(schedule_local_model="hive", accounts_source="github-secrets"), None))
        with mock.patch.object(schedule, "model_purpose", lambda cfg, sch: ("frontier", "schedule")), mock.patch.dict("os.environ", {"TRIAL": "x"}):
            self.assertFalse(schedule.doctor_needs_lab_key(cfg, None), "a trial asks for its own")


class TheWorkflow(unittest.TestCase):
    def test_a_doctor_gets_the_second_ticket(self):
        import os
        from agentlib import config
        with open(os.path.join(config.repo_root(), ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("lab_key: ${{ steps.prepare.outputs.lab_key }}", text)
        self.assertIn("if: inputs.trial != '' || needs.prepare.outputs.lab_key == 'true'", text)
        self.assertIn("if: (inputs.trial != '' || needs.prepare.outputs.lab_key == 'true') && needs.ticket.outputs.ticket_local != ''", text)


if __name__ == "__main__":
    unittest.main()
