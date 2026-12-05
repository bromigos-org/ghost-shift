"""POST /v1/plane/meeting and /v1/linear/meeting (docs/meetings.md): one
call's record, the notes and transcript a founder put in the business's own
tracker, read whole for a meeting job's observe job and for nobody else.
Nothing is written and no word of it is logged."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import linear  # noqa: E402
import test_broker  # noqa: E402
from test_broker import PLANE_TOKEN, PLANE_URL, PROJECT, FakePlane, sign, stamp, tick_claims  # noqa: E402
from test_linear import LINEAR_TOKEN, LINEAR_URL, FakeLinear  # noqa: E402
from test_observe import observe_claims  # noqa: E402

NOTES_ID, DATED_29, DATED_22 = "44444444-4444-4444-8444-000000000001", "44444444-4444-4444-8444-000000000002", "44444444-4444-4444-8444-000000000003"
TRANSCRIPT = "<p>00:00:43</p><p>Founder B: Let's capture everything &amp; carry it forward.</p>" + "<p>" + "Founder A: words. " * 30000 + "</p>"


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class MeetingPlane(FakePlane):
    """FakePlane with the meeting labels and two call records."""

    def __init__(self, now):
        super().__init__(now)
        base = {"created_by": test_broker.MEMBER, "created_at": stamp(now - 3600), "state": test_broker.TODO}
        self.items += [
            {"id": "55555555-5555-4555-8555-000000000029", "name": "Founders call 2026-11-29", "sequence_id": 40, "labels": [NOTES_ID, DATED_29],
             "updated_at": stamp(now - 100), **base},
            {"id": "55555555-5555-4555-8555-000000000022", "name": "Founders call 2026-11-22", "sequence_id": 31, "labels": [NOTES_ID, DATED_22],
             "updated_at": stamp(now - 50), **base},
            {"id": "55555555-5555-4555-8555-000000000099", "name": "Not a record", "sequence_id": 41, "labels": [DATED_29], "updated_at": stamp(now), **base},
        ]
        self.descriptions["55555555-5555-4555-8555-000000000029"] = TRANSCRIPT
        self.descriptions["55555555-5555-4555-8555-000000000022"] = "<p>Last week's notes.</p>"

    def __call__(self, method, url, headers, body, timeout):
        route = url.split("/api/v1/workspaces/acme/", 1)[-1].split("?", 1)[0]
        if route == f"projects/{PROJECT}/labels/":
            self.calls.append((method, url, dict(headers), body))
            labels = [{"id": NOTES_ID, "name": "meeting-notes"}, {"id": DATED_29, "name": "meeting:2026-11-29"}, {"id": DATED_22, "name": "meeting:2026-11-22"}]
            return 200, json.dumps({"results": labels, "next_page_results": False}).encode()
        return super().__call__(method, url, headers, body, timeout)


class Case(test_broker.Case):
    def ask(self, route, body, token=None):
        self.now += 1
        token = token or sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        return self.broker.handle("POST", route, {"authorization": f"Bearer {token}"}, "192.0.2.50", json.dumps(body).encode())


class PlaneMeeting(Case):
    def setUp(self):
        super().setUp()
        plane_dir = os.path.join(self.dir.name, "plane")
        os.makedirs(os.path.join(plane_dir, "example"))
        with open(os.path.join(plane_dir, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(PLANE_TOKEN + "\n")
        self.fake = MeetingPlane(self.now)
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example", "empty"})
        self.broker.plane = broker.PlaneDesk(sites, plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)

    def meeting(self, date="", **kwargs):
        status, payload = self.ask("/v1/plane/meeting", {"projects": ["ACME"], "documents": "", "date": date}, **kwargs)
        return status, json.loads(payload) if isinstance(payload, bytes) else payload

    def test_the_record_of_a_date_whole_as_plain_text(self):
        status, answer = self.meeting("2026-11-29")
        self.assertEqual(status, 200, self.lines[-1])
        found = answer["meeting"]
        self.assertEqual((found["date"], found["ref"], found["title"], found["url"]),
                         ("2026-11-29", "ACME-40", "Founders call 2026-11-29", "https://plane.example/acme/browse/ACME-40/"))
        self.assertTrue(found["text"].startswith("00:00:43\nFounder B: Let's capture everything & carry it forward."))
        self.assertGreater(len(found["text"]), 400_000 - 10)
        self.assertTrue(found["truncated"])
        line = [l for l in self.lines if l.get("event") == "plane_meeting"][-1]
        self.assertEqual((line["decision"], line["date"]), ("served", "2026-11-29"))
        self.assertNotIn("capture everything", json.dumps(self.lines), "no word of it is logged")
        self.assertFalse([c for c in self.fake.calls if c[0] != "GET"], "read only")

    def test_the_newest_without_a_date_and_none_for_an_unknown_date(self):
        self.assertEqual(self.meeting()[1]["meeting"]["date"], "2026-11-29", "the newest call, not the newest edit")
        self.assertEqual(self.meeting("2026-11-22")[1]["meeting"]["text"], "Last week's notes.")
        status, answer = self.meeting("2026-10-01")
        self.assertEqual((status, answer["meeting"]), (200, None))
        self.assertIn("no call record", answer["why"])

    def test_only_a_schedules_observe_job_and_a_strict_request(self):
        self.assertEqual(self.meeting("2026-11-29", token=sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))[0], 403)
        for body in ({"projects": ["ACME"], "documents": ""}, {"projects": ["ACME"], "documents": "", "date": "Nov 29"},
                     {"projects": ["ACME"], "documents": "", "date": "2026-11-29", "text": "x"}):
            self.assertEqual(self.ask("/v1/plane/meeting", body)[0], 400, body)


class MeetingLinear(FakeLinear):
    def answer(self, operation, variables):
        if operation == "GhostMeeting":
            assert variables["project"] == "Founders meetings"
            docs = [{"id": "77777777-7777-4777-8777-777777777729", "title": "Founders call 2026-11-29", "url": "https://linear.app/acme/document/call-2026-11-29",
                     "updatedAt": "2026-11-29T20:00:00.000Z", "content": "00:00:43\nFounder B: everything.\u0007"},
                    {"id": "77777777-7777-4777-8777-777777777722", "title": "Founders call 2026-11-22", "url": "https://linear.app/acme/document/call-2026-11-22",
                     "updatedAt": "2026-11-30T09:00:00.000Z", "content": "older"},
                    {"id": "77777777-7777-4777-8777-777777777700", "title": "Agenda ideas", "url": "https://linear.app/acme/document/agenda",
                     "updatedAt": "2026-11-30T10:00:00.000Z", "content": "no date"}]
            return {"documents": {"nodes": [d for d in docs if variables["title"] in d["title"]]}}
        return super().answer(operation, variables)


class LinearMeeting(Case):
    def setUp(self):
        super().setUp()
        linear_dir = os.path.join(self.dir.name, "linear")
        os.makedirs(os.path.join(linear_dir, "example"))
        with open(os.path.join(linear_dir, "example", linear.LINEAR_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(LINEAR_TOKEN + "\n")
        self.fake = MeetingLinear(self.now)
        sites = linear.parse_linear_config(json.dumps({"businesses": {"example": {"url": LINEAR_URL, "workspace": "acme"}}}), {"example", "empty"})
        self.broker.linear = linear.LinearDesk(sites, linear_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)

    def meeting(self, date="", documents="Founders meetings"):
        status, payload = self.ask("/v1/linear/meeting", {"projects": ["ENG"], "documents": documents, "date": date})
        return status, json.loads(payload) if isinstance(payload, bytes) else payload

    def test_the_document_of_the_meetings_project(self):
        status, answer = self.meeting("2026-11-29")
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual((answer["meeting"]["title"], answer["meeting"]["text"]), ("Founders call 2026-11-29", "00:00:43\nFounder B: everything."))
        self.assertEqual(self.meeting()[1]["meeting"]["date"], "2026-11-29", "the newest call by its date, not the newest edit")
        self.assertIsNone(self.meeting(documents="")[1]["meeting"], "no meetings project, no record")
        self.assertFalse({c[0] for c in self.fake.calls} & {"GhostCommentCreate", "GhostLink", "GhostState", "GhostIssueCreate"}, "read only")

    def test_another_workspace_reads_nothing(self):
        self.fake.url_key = "someone-else"
        self.assertEqual(self.meeting("2026-11-29")[0], 502)
        self.assertNotIn("GhostMeeting", {c[0] for c in self.fake.calls})


if __name__ == "__main__":
    unittest.main()
