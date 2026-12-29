"""The Schedules screen's templates, a job added from one, and a job
described to VECTOR (docs/sessions.md, "The Schedules screen",
"Templates"). The companies and jobs here are made up."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import schedact as A  # noqa: E402
import schedtemplates as M  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER  # noqa: E402
from test_stats import StatsCase, catalog  # noqa: E402

PT = "America/Los_Angeles"
ANSWER = ("openid", "lab:read", "ghosts:answer")


class TemplatesTest(unittest.TestCase):
    def test_every_template_says_what_it_is_and_never_its_prompt(self):
        found = M.load()
        self.assertGreaterEqual(len(found), 6)
        for template_id, meta in found.items():
            self.assertTrue(meta["name"] and meta["purpose"] and meta["when"], template_id)
            self.assertNotIn("prompt", meta)
        self.assertEqual(M.front_matter('---\nname: X\npurpose: "a: b"\ntools: [web, github-read]\nmay_file: 2\n---\nThe prompt.\n'),
                         {"name": "X", "purpose": "a: b", "tools": ["web", "github-read"], "may_file": 2})

    def test_a_drafted_jobs_card_says_when_in_words(self):
        now = datetime(2026, 11, 30, 18, tzinfo=timezone.utc)
        card = A.with_words({"action": "add", "id": "stale", "when": "mon 09:05", "timezone": PT}, now=now)
        self.assertEqual(card["words"], "Every Monday at 9:05 AM")
        self.assertEqual(card["next"][0], "2026-12-07T17:05:00Z")
        self.assertEqual(A.with_words({"action": "pause", "id": "x"}), {"action": "pause", "id": "x"})

    def test_a_job_without_a_count_says_so(self):
        meta = M.front_matter("---\nname: X\ntools: [web]\nmay_file: all\nfile_to: tracker\n---\nThe prompt.\n")
        self.assertEqual(M.schedboard.may_file_words(meta), "Everything new it finds, as tracker items, for a person to start")
        self.assertEqual(M.schedboard.may_file_words({"may_file": 3, "file_to": "tracker"}), "Up to 3 tracker items a run, for a person to start")

    def test_routes(self):
        self.assertIn(["schedule-templates"], S.OVERVIEW_ROUTES)
        self.assertEqual(S._route_method(["t", "example-co", "schedules", "add"]), "POST")
        self.assertEqual(S._route_method(["t", "example-co", "schedules", "describe"]), "POST")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class AddingTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        reg = cls.now - timedelta(days=5)
        events = [catalog("competitor-watch", "mon,wed,fri 08:20", PT, reg, title="Competitor watch")]
        for n, words in enumerate(("a new digest", "a digest that repeats the last one", "checked, nothing new", "a new digest")):
            at = cls.now - timedelta(days=4 - n)
            events.append(catalog("competitor-watch", "mon,wed,fri 08:20", PT, at + timedelta(minutes=1),
                                  title="Competitor watch", last={"at": O_iso(at), "result": "nothing" if words.startswith("checked") else "filed",
                                                                  "words": words}))
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events}).encode())
        assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer
        cls.n = 0

    def key(self):
        type(self).n += 1
        return f"{self.n:032x}"

    def post(self, path, body, sub=None):
        data = {"schema": 1, "key": self.key(), "device": {"id": "phone-1", "surface": "phone"}, **body}
        token = KEYS.token(sub=sub, scp=ANSWER) if sub else KEYS.token(scp=ANSWER)
        answer = self.reader.handle("POST", path, {"authorization": f"Bearer {token}"}, "192.0.2.2", json.dumps(data).encode())
        return answer[0], answer[1]

    def test_the_templates_with_their_track_record(self):
        status, answer = self.get(f"/v1/schedule-templates?tz={PT}&companies=example-co")
        self.assertEqual(status, 200, answer)
        watch = next(t for t in answer["templates"] if t["id"] == "competitor-watch")
        self.assertEqual(watch["when"]["words"], "Mon, Wed and Fri at 8:20 AM")
        self.assertEqual(watch["model"]["cost_words"], "Free")
        self.assertEqual(watch["track"]["words"], "found something in 2 of 4 runs")
        self.assertIsNone(next(t for t in answer["templates"] if t["id"] == "stale-tickets")["track"])
        status, answer = self.svc("/v1/svc/schedule-templates")
        self.assertEqual(status, 200)

    def test_add_from_a_template(self):
        status, answer = self.post("/v1/t/example-co/schedules/add", {"from_template": "stale-tickets"})
        self.assertEqual(status, 202, answer)
        status, followed = self.get(f"/v1/t/example-co/schedule-changes/{answer['change_id']}")
        self.assertEqual((followed["action"], followed["job"], followed["state"]), ("add", "stale-tickets", "pending"))
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, queued, *_ = self.writer.handle("POST", "/v1/choices", headers, "192.0.2.1", json.dumps({"after": 0}).encode())
        (mine,) = [c for c in queued["choices"] if c["choice_id"] == answer["change_id"]]
        self.assertEqual((mine["choice"], mine["target"], mine["detail"]["template"], mine["detail"]["name"]),
                         ("add_job", "stale-tickets", "stale-tickets", "Stale tickets"))
        # One that acts by itself: its words are listed, and the choice has them once they are confirmed.
        from agentlib import jobtext
        words = {t["id"]: t["confirm"] for t in self.get(f"/v1/schedule-templates?tz={PT}&companies=example-co")[1]["templates"]}
        self.assertEqual((words["stale-tickets"], len(words["goal-keeper"])), ([], 2))
        for n, more in enumerate(({}, {"confirm": True})):
            status, answer = self.post("/v1/t/example-co/schedules/add", {"from_template": "goal-keeper", "new_id": f"keeper-{n}", "when": {"days": ["sun"], "times": [f"03:{17 + n}"]}, **more})
            self.assertEqual(status, 202, answer)
            with self.store.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, self.config.tenants["example-co"].id)
                detail = conn.execute("SELECT detail FROM choice WHERE id = %s", (answer["change_id"],)).fetchone()[0]
            self.assertEqual(detail.get("confirmed"), {"words": words["goal-keeper"], "sha256": jobtext.confirmation(detail, words["goal-keeper"])} if more else None)
        # The template's own time is taken by a job here: say so.
        status, answer = self.post("/v1/t/example-co/schedules/add", {"from_template": "competitor-watch"})
        self.assertEqual((status, answer["error"]["message"]), (409, "Competitor watch starts at 08:20 too: pick another time for it."))
        status, answer = self.post("/v1/t/example-co/schedules/add", {"from_template": "competitor-watch", "when": {"days": ["tue"], "times": ["10:25"]}})
        self.assertEqual(status, 202, answer)
        self.assertEqual(self.post("/v1/t/example-co/schedules/add", {"from_template": "no-such"})[0], 404)
        self.assertEqual(self.post("/v1/t/example-co/schedules/add", {"from_template": "stale-tickets"}, sub=MEMBER)[0], 403)

    def test_describe_it_to_vector(self):
        status, answer = self.post("/v1/t/example-co/schedules/describe", {"text": "sum up stale tickets every Monday at 9"})
        self.assertEqual(status, 202, answer)
        self.assertEqual((answer["status"], answer["when"], answer["said"]), ("queued", "mon 09:00", "Every Monday at 9:00 AM"))
        self.assertTrue(answer["direction_id"].startswith("dir_"))
        self.assertEqual(self.post("/v1/t/example-co/schedules/describe", {"text": ""})[0], 400)
        self.assertEqual(self.post("/v1/t/example-co/schedules/describe", {"text": "x", "from_session": "ses_" + "0" * 26})[0], 404)
        self.assertEqual(self.post("/v1/t/example-co/schedules/describe", {"text": "every day"}, sub=MEMBER)[0], 403)


def O_iso(moment):
    return moment.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


if __name__ == "__main__":
    unittest.main()
