"""A call another founder organised reaches the wrap-up once that founder's
Google account is connected for meetings only (control#6313, ticket 6047;
docs/google.md, "Several accounts"; docs/meetings.md, "Every call, once").

Meet lists only the calls an account organised. The business's admin
account (`default`) has no call here; a founder's own account (`nick`),
connected with `--use meeting`, organised the founders' call of
2026-11-29. The path is the real one from end to end, with only Google
stood in for:

- the broker's identity route `POST /v1/google/read` (broker.py) over the
  real GoogleDesk (google_desk.py), each account answered by its own
  synthetic Google (broker/tests/test_google.py `FakeGoogle`, which refuses
  a conference record its account did not organise with 404, as Meet does,
  and a filter outside Meet's grammar with 400);
- the observe job's pick (scripts/doctor.py `wrapup_record`, through
  agentlib/meetingread.py `fetch_calls` and `fetch`);
- the hand-over to the file job (`meetingread.pack`/`handed`), and the
  digest the file job renders (agentlib/wrapup.py `build`, `render`,
  `calls_line`, as scripts/schedule.py `plan_wrapup` and the file job call
  them).

Synthetic accounts and calls only; no real Google, broker or call."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.request
from datetime import datetime, timezone
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import fake_github as fx  # noqa: E402  (first: it puts the scripts on the path)
import doctor  # noqa: E402  (scripts/doctor.py)
import schedule  # noqa: E402  (scripts/schedule.py)
from agentlib import meetingread, wrapup  # noqa: E402

# The broker's modules last on the path, so none of them stands in for one of the scripts'. Some of broker/tests'
# modules share a name with one of tests/ (test_media, test_desk, ...): in a run of the whole suite tests/' copy may be
# imported already, or found first on the path, and broker/tests' modules would get it. So while they are imported,
# tests/ is off the path and its copies out of sys.modules; both come back after, and only the modules that imported
# the broker's copies hold them.
BROKER_TESTS = os.path.join(ROOT, "broker", "tests")
TESTS = os.path.join(ROOT, "tests")
SHARED = sorted(n[:-3] for n in os.listdir(BROKER_TESTS) if n.startswith("test_") and n.endswith(".py") and os.path.exists(os.path.join(TESTS, n)))
_kept_modules = {n: sys.modules.pop(n) for n in SHARED if n in sys.modules}
_kept_path = list(sys.path)
sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.curdir) != TESTS] + [os.path.join(ROOT, "broker"), BROKER_TESTS]
try:
    import broker  # noqa: E402
    import test_broker  # noqa: E402
    from test_broker import sign  # noqa: E402
    from test_google import FakeGoogle, desk, write_credentials  # noqa: E402
    from test_google_accounts import Accounts, NickGoogle, write_account  # noqa: E402
    from test_observe import observe_claims  # noqa: E402
    from test_session_grant import SessionCase  # noqa: E402
finally:
    for _name in SHARED:
        sys.modules.pop(_name, None)
    sys.modules.update(_kept_modules)
    sys.path[:] = _kept_path + [p for p in (os.path.join(ROOT, "broker"), BROKER_TESTS) if p not in _kept_path]

# The day after the founders' call, noon in Los Angeles: within the wrap-up's look-back.
TODAY = datetime(2026, 11, 30, 20, 0, 0, tzinfo=timezone.utc)
NICKS_WORDS = "Investor asked for the deck."  # NickGoogle's Gemini notes of its call rec-nick


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class AdminGoogle(FakeGoogle):
    """The business's admin account: it organised no call in these days, so
    Meet lists none for it, and a conference record another account
    organised is a 404 to it (FakeGoogle's `conferenceRecords/<id>`)."""

    def __init__(self):
        super().__init__()
        self.records, self.artifacts = [], {}


class MeetingOnlyAccount(SessionCase):
    def setUp(self):
        super().setUp()
        self.gdir = tempfile.mkdtemp(dir=self.dir.name)
        write_credentials(self.gdir)
        self.default, self.nick = AdminGoogle(), NickGoogle()
        self.broker.google = desk(fake=Accounts(self.default, self.nick), directory=self.gdir)
        self.cfg = fx.cfg()
        self.asked = []
        for patch in (mock.patch.object(doctor, "google_accounts", lambda: ()), mock.patch("agentlib.runtime.now", lambda: TODAY),
                      mock.patch("agentlib.brokerclient.answer", self.answer)):
            patch.start()
            self.addCleanup(patch.stop)

    def connect_nick(self, use="meeting"):
        # What `google_signin.py --connection nick --use meeting` leaves for the broker (docs/google.md, "Several accounts").
        write_account(self.gdir, marking={"none": True}, use=use)

    def answer(self, request, most, timeout):
        """brokerclient.answer, through the broker's real identity route: each
        request with a fresh identity token of the schedule's observe job."""
        self.now += 1
        token = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295, jti=f"j-{self.now}"))
        target = request.full_url.split("://", 1)[1].split("/", 1)[1]
        self.asked.append(json.loads(request.data))
        status, payload = self.broker.handle(request.get_method(), "/" + target, {"authorization": f"Bearer {token}"}, "192.0.2.50", request.data)
        return status, json.loads(payload) if isinstance(payload, (bytes, str)) and payload else payload

    def route_read(self, op, args):
        """One read through the broker's `POST /v1/google/read`, as brokerclient sends it; the accounts Google was asked as."""
        used = self.broker.google.send.used
        before = len(used)
        request = urllib.request.Request("https://broker.example/v1/google/read", method="POST",
                                         data=json.dumps({"schema": 1, "reads": [{"op": op, "args": args}]}).encode())
        status, answer = self.answer(request, 0, 0)
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["results"][0]["status"], "ok", answer)
        return set(used[before:])

    def pick(self):
        printed = io.StringIO()
        with mock.patch.dict(os.environ, {"IN_EVENTS": "", "WRAPPED_CALLS": "", "WRAPPED": ""}), contextlib.redirect_stdout(printed):
            found = doctor.wrapup_record(self.cfg, "https://broker.example", lambda _audience: "id-token")
        return found, printed.getvalue()

    def file_job(self, packed, answer):
        """The file job as the workflow runs it (scripts/schedule.py `plan_wrapup`): the observe job's packed record and
        its hash in MEETING_RECORD / MEETING_RECORD_SHA256, the model job's answer as `load_result` gives it (the only
        stand-in: the model), no tracker; the digest is what it writes to its tickets.json."""
        area = tempfile.mkdtemp(dir=self.dir.name)
        plan = mock.Mock(file_to="digest", may_file=5)
        plan.name = "Call wrap-up"
        env = {"MEETING_RECORD": packed, "MEETING_RECORD_SHA256": meetingread.digest(packed), "WRAPPED": "", "RUNNER_TEMP": area}
        with mock.patch.dict(os.environ, env), mock.patch.dict(os.environ, {}, clear=False) as live, \
                mock.patch.object(schedule, "load_result", lambda: (answer, {"ok": True, "turns": 1})), \
                mock.patch.object(schedule, "tracker_snapshot", lambda: None), contextlib.redirect_stdout(io.StringIO()):
            live.pop("GH_TOKEN", None)
            self.assertEqual(schedule.plan_wrapup(self.cfg, plan), 0)
        with open(os.path.join(area, "schedule-file", "tickets.json"), encoding="utf-8") as handle:
            self.filed = json.load(handle)
        return self.filed["digest"]

    def test_a_call_the_founders_meeting_only_account_organised_is_in_the_wrap_up(self):
        self.connect_nick()
        found, printed = self.pick()
        self.assertIsNotNone(found, printed)
        self.assertEqual((found["date"], found["kind"], found["account"], found["record"]), ("2026-11-29", "google", "nick", "rec-nick"))
        self.assertEqual(found["calls"], [{"record": "rec-nick", "account": "nick", "parts": ["notes"]}])
        self.assertIn(NICKS_WORDS, found["text"], "read from the organiser's own Meet")
        self.assertIn("Call 2026-11-29 17:00 PST, nick: notes y (meet api), transcript n, wrapped up n", printed)
        # The founder's account was asked: the list of calls and the call's record both reached it.
        self.assertEqual([b["reads"][0]["op"] for b in self.asked], ["calls", "meeting"])
        self.assertEqual(self.asked[1]["reads"][0]["args"]["record"], "rec-nick")

        # Handed to the file job as the observe job hands it, then the digest the file job renders.
        packed = meetingread.pack(found)
        record, problem = meetingread.handed(packed, meetingread.digest(packed))
        self.assertEqual(problem, "")
        lines = record["text"].split("\n")
        at = next(n for n, line in enumerate(lines, 1) if NICKS_WORDS in line)
        answer = "Part 1:\n```json\n" + json.dumps({"items": [
            {"type": "action", "title": "Send the investor the deck", "text": "The investor wants the deck.", "quote": NICKS_WORDS,
             "line": at, "speaker": "Nick", "owner": "Nick"}]}) + "\n```\n"
        digest = self.file_job(packed, answer)
        self.assertTrue(digest.startswith("Wrap-up of the call of 2026-11-29 ("), digest[:200])
        self.assertIn(f'"{NICKS_WORDS}"', digest, "the founder's call is what the wrap-up is of")
        self.assertNotIn("Unverified:", digest)
        self.assertEqual(self.filed["calls"], [{"record": "rec-nick", "account": "nick", "parts": ["notes"]}], "the file job keeps the call")
        ledger = wrapup.calls_line(self.filed["calls"], self.filed.get("since") or "", self.filed.get("waiting") or 0)
        self.assertIn("calls=rec-nick+n ", ledger, "the ledger names the founder's call, so it is wrapped up once")
        kept = ",".join(f"{rec}+{parts}" for rec, parts in wrapup.parse_calls_line(ledger)["calls"].items())
        self.assertTrue(meetingread.wrapped({"record": "rec-nick", "date": "2026-11-29", "notes": "ready", "transcript": "none"},
                                            meetingread.ledger_of(kept)), "the next run does not wrap it up again")

    def test_without_the_founders_account_the_call_is_missed(self):
        # The issue as reported: only the admin account connected, and Meet lists it no call.
        found, printed = self.pick()
        self.assertIsNone(found, "nothing to wrap up: the founder's call is invisible to the admin account")
        self.assertIn("0 in Meet", printed)
        self.assertNotIn("nick", printed)

    def test_the_meeting_only_account_is_the_meeting_agents_alone(self):
        # Through the broker's real route (broker.py `google_read`, which asks GoogleDesk.granted with meeting_agent only for
        # `calls` and `meeting`), each read with a fresh identity of the observe job; which account Google was asked as is
        # what the account-picking stand-in saw (test_google_accounts.Accounts `used`), not a value the test set.
        self.connect_nick()
        self.assertEqual(self.route_read("calendar", {"days": 3}), {"default"}, "a schedule's other read never reaches the meeting-only account")
        self.assertIn("nick", self.route_read("calls", {"since": "2026-11-28"}), "the wrap-up's list of calls does")
        # The same founder's account connected for every agent (`--use all`): the calendar read reaches it too. So the
        # first assertion turns on the account's `use`, and would fail if the broker ignored it.
        self.connect_nick(use="all")
        self.assertEqual(self.route_read("calendar", {"days": 3}), {"default", "nick"})
        self.connect_nick()
        self.asked.clear()
        # Narrowed by a schedule's `google: [default]`, the wrap-up reads the admin account alone, as asked.
        with mock.patch.object(doctor, "google_accounts", lambda: ("default",)):
            found, _printed = self.pick()
        self.assertIsNone(found)
        self.assertEqual({tuple(b.get("accounts") or ()) for b in self.asked}, {("default",)})


if __name__ == "__main__":
    unittest.main()
