"""`meeting-read` (scripts/agentlib/meetingread.py; docs/meetings.md): the
call's record from the business's own tracker, packed through the observe
job, written for the model with every line numbered, cut into parts when
long, and citable line by line.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import doctor  # noqa: E402
from agentlib import brokerclient, citations, config, meetingread, schedules  # noqa: E402

TEXT = "Founders call\nNov 29, 2026\n\n00:00:43\nFounder B: Capture everything and carry it forward.\nFounder A: Agreed."
BUSINESS_TAIL = """
tickets:
  linear:
    workspace: acme
    documents: Founders meetings
    teams:
      ENG:
        default_repo: ""
"""


def record(**changes):
    base = {"date": "2026-11-29", "title": "Founders call 2026-11-29", "ref": None, "url": "https://linear.app/acme/document/call", "updated_at": None,
            "text": TEXT, "truncated": False, "kind": "linear"}
    base.update(changes)
    return base


class MeetingRead(unittest.TestCase):
    def test_the_tool_loads(self):
        job = schedules.parse("wrap", "---\nname: Wrap\nwhen: daily 19:00\ntools: [meeting-read]\n---\nThe call's wrap-up, line by line.\n")
        self.assertEqual(job.tools, ("meeting-read",))

    def test_packed_unpacked_and_cut_to_fit(self):
        self.assertEqual(meetingread.unpack(meetingread.pack(record()))["text"], TEXT)
        import random
        rng = random.Random(7)
        noise = "".join(rng.choice("abcdefghijklmnopqrstuvwxyz \n") for _ in range(390_000))
        packed = meetingread.pack(record(text=noise))
        self.assertLessEqual(len(packed), meetingread.MAX_PACKED_CHARS)
        back = meetingread.unpack(packed)
        self.assertTrue(back["truncated"])
        self.assertTrue(noise.startswith(back["text"]))
        for bad in ("", "not base64", "x" * (meetingread.MAX_PACKED_CHARS * 3)):
            self.assertIsNone(meetingread.unpack(bad))

    def test_numbered_lines_parts_and_metadata(self):
        long_text = "\n".join(f"Founder A: line {n} " + "w" * 90 for n in range(1, 601))
        with tempfile.TemporaryDirectory() as tmp:
            meetingread.write_into(tmp, record(text=long_text))
            with open(os.path.join(tmp, meetingread.FILE)) as handle:
                lines = handle.read().splitlines()
            self.assertEqual((lines[0][:8], lines[-1][:8]), ("L0001 | ", "L0600 | "))
            parts = sorted(name for name in os.listdir(tmp) if name.startswith("_meeting-part-"))
            self.assertGreater(len(parts), 1)
            with open(os.path.join(tmp, parts[1])) as handle:
                self.assertFalse(handle.readline().startswith("L0001"), "a part keeps the record's own line numbers")
            with open(os.path.join(tmp, "_meeting.json")) as handle:
                meta = json.load(handle)
            self.assertEqual((meta["lines"], meta["date"]), (600, "2026-11-29"))
            self.assertNotIn("text", meta, "metadata only")
            with open(os.path.join(tmp, "index.md")) as handle:
                self.assertIn("cite a line as `[src: L0012]`", handle.read())
            sources = citations.collect_sources(tmp)
            digest, counts = citations.check("- Agreed to capture everything. [src: L0005]\n- Range. [src: L0004-L0006]\n- Made up. [src: L9999]", sources)
            self.assertEqual(counts["marked"], 1)
            self.assertIn("Unverified", digest.splitlines()[-1])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn("Could not be fetched", meetingread.write_into(tmp, None))
            self.assertFalse(os.path.exists(os.path.join(tmp, meetingread.FILE)))

    def test_the_observe_job_asks_for_the_record_by_its_identity(self):
        import fake_github as fx
        cfg = config.parse(fx.BUSINESS + BUSINESS_TAIL)
        seen, outputs = [], {}

        def answer(request, max_bytes, timeout):
            seen.append((request.full_url, json.loads(request.data), request.headers.get("Authorization")))
            if request.full_url.endswith("/v1/google/read"):
                return 404, {"error": "not found"}     # a business without Google
            return 200, {"schema": 1, "kind": "linear", "meeting": {k: v for k, v in record().items() if k != "kind"}, "why": ""}

        with mock.patch.object(config, "load", lambda *a, **k: cfg), mock.patch.object(brokerclient, "answer", answer), \
             mock.patch("agentlib.runtime.set_output", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(doctor, "hand_on", lambda name, value: outputs.__setitem__(name, value)):
            doctor.meeting_record("http://broker:8080", lambda audience: "id-token")
        self.assertEqual(seen, [("http://broker:8080/v1/google/read", {"schema": 1, "reads": [{"op": "meeting", "args": {"date": ""}}]}, "Bearer id-token"),
                                ("http://broker:8080/v1/linear/meeting", {"projects": ["ENG"], "documents": "Founders meetings", "date": ""}, "Bearer id-token")])
        self.assertEqual(meetingread.unpack(outputs["meeting"])["text"], TEXT)

    def test_meets_own_notes_come_first_when_the_business_has_google(self):
        """docs/google.md, "The call's notes, without pasting": Meet's notes
        and transcript from the business's Google Workspace, and the
        trackers are not asked."""
        import fake_github as fx
        cfg = config.parse(fx.BUSINESS + BUSINESS_TAIL)
        seen = []
        google = {k: v for k, v in record(text="# Notes\n\nShip it.\n\n# Transcript\n\nFounder A: ship it.").items() if k != "kind"}

        def answer(request, max_bytes, timeout):
            seen.append(request.full_url)
            return 200, {"schema": 1, "results": [{"op": "meeting", "status": "ok", "data": {"meeting": google}}]}

        found, problems = meetingread.fetch(cfg, "http://broker:8080", lambda audience: "id-token", answer, "2026-11-29")
        self.assertEqual((found["kind"], problems, seen), ("google", [], ["http://broker:8080/v1/google/read"]))
        self.assertIn("Founder A: ship it.", found["text"])
        with tempfile.TemporaryDirectory() as tmp:
            meetingread.write_into(tmp, meetingread.unpack(meetingread.pack(found)))
            with open(os.path.join(tmp, "_meeting.json")) as handle:
                self.assertEqual(json.load(handle)["kind"], "google")

    def test_a_google_connection_that_needs_signing_in_is_said(self):
        import fake_github as fx
        cfg = config.parse(fx.BUSINESS + BUSINESS_TAIL)

        def answer(request, max_bytes, timeout):
            if request.full_url.endswith("/v1/google/read"):
                return 200, {"schema": 1, "results": [{"op": "meeting", "status": "failed", "why": "consent_needed"}]}
            return 200, {"schema": 1, "kind": "linear", "meeting": None, "why": "none"}

        found, problems = meetingread.fetch(cfg, "http://broker:8080", lambda audience: "id-token", answer)
        self.assertIsNone(found)
        self.assertIn("google: the Google connection needs signing in again", problems)


class SeveralGoogleAccounts(unittest.TestCase):
    """docs/google.md, "Several accounts": the call's record says which
    account's Meet had it, and the other calls of that day; a narrowing is
    sent, and an older broker that refuses it is asked once more without."""

    def test_the_record_says_its_account_and_the_other_calls(self):
        import fake_github as fx
        cfg = config.parse(fx.BUSINESS + BUSINESS_TAIL)
        google = dict({k: v for k, v in record(text="# Notes\n\nShip it.").items() if k != "kind"}, account="default")
        calls = [{"account": "default", "ref": google["ref"], "date": google["date"], "title": google["title"]},
                 {"account": "nick", "ref": "rec-nick", "date": google["date"], "title": "Investor intro"}]
        bodies = []

        def answer(request, max_bytes, timeout):
            body = json.loads(request.data)
            bodies.append(body)
            if "accounts" in body:
                return 400, {"error": "bad_request"}
            return 200, {"schema": 1, "results": [{"op": "meeting", "status": "ok", "data": {"meeting": google, "meetings": calls}}]}

        found, problems = meetingread.fetch(cfg, "http://broker:8080", lambda audience: "id-token", answer, "2026-11-29", accounts=("default",))
        self.assertEqual([b.get("accounts") for b in bodies], [["default"], None], "refused by an older broker: once more, without")
        self.assertIn("older than several accounts", problems[0])
        self.assertEqual(found["account"], "default")
        self.assertEqual(found["others"], [{"account": "nick", "title": "Investor intro", "ref": "rec-nick", "date": google["date"]}])
        with tempfile.TemporaryDirectory() as tmp:
            said = meetingread.write_into(tmp, meetingread.unpack(meetingread.pack(found)))
            self.assertIn("from the default account's Meet", said)
            self.assertIn("Another call that day, in the nick account's Meet: Investor intro", said)
            with open(os.path.join(tmp, "_meeting.json")) as handle:
                self.assertEqual(json.load(handle)["account"], "default")

    def test_every_account_is_read_without_a_narrowing(self):
        import fake_github as fx
        cfg = config.parse(fx.BUSINESS + BUSINESS_TAIL)
        bodies = []

        def answer(request, max_bytes, timeout):
            bodies.append(json.loads(request.data) if request.full_url.endswith("/v1/google/read") else None)
            return 404, {}

        meetingread.fetch(cfg, "http://broker:8080", lambda audience: "id-token", answer, "2026-11-29")
        self.assertNotIn("accounts", bodies[0], "no narrowing: the broker reads every account the business connected for its agents")


if __name__ == "__main__":
    unittest.main()
