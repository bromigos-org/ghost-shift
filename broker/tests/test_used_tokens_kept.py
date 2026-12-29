"""The identity tokens already answered on the feed's, the lead's and the
scheduled runs' routes outlive a restart (broker.py `UsedTokens`, the state
store `used_tokens`): each one's SHA-256 and expiry, never the token or its
jti. Until 2026-12-23 a restart forgot them, and a token answered just
before it could be answered once more after it, within its lifetime.

    python3 -m unittest discover -s broker/tests -p test_used_tokens_kept.py
"""

import hashlib
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import schedtoken  # noqa: E402
import test_schedule_token as schedule_tests  # noqa: E402
from test_broker import NOW, Case, sign  # noqa: E402

job_claims = schedule_tests.job_claims


class UsedTokensKept(Case):
    def setUp(self):
        super().setUp()
        app_dir = os.path.join(self.dir.name, "schedule-app")
        os.makedirs(os.path.join(app_dir, "example"))
        for name, value in (("github_app_id", "4021"), ("github_app_installation_id", "333"), ("github_app_private_key", "a stand-in")):
            with open(os.path.join(app_dir, "example", name), "w", encoding="ascii") as handle:
                handle.write(value)
        self.broker.schedule = schedtoken.ScheduleDesk(app_dir, send=schedule_tests.FakeGitHub(), jwt=lambda app_id, key, now: f"jwt-{app_id}")

    def ticket(self, token):
        return self.broker.handle("POST", "/v1/schedule/ticket", {"authorization": f"Bearer {token}"}, "192.0.2.71", b"")
    def restart(self, at=None):
        """The state file written by this broker, a new memory of used tokens reading it back, as a start does."""
        directory = os.path.join(self.dir.name, "state")
        os.makedirs(directory, exist_ok=True)
        state = broker.state_file(self.broker, directory)
        state.clock = (lambda: at) if at is not None else self.broker.clock
        self.assertTrue(state.write_once())
        self.broker.feeds.tokens = broker.UsedTokens()
        again = broker.state_file(self.broker, directory)
        again.clock = state.clock
        return again.load().get("used_tokens", 0)

    def test_a_token_answered_before_a_restart_is_refused_after_it(self):
        token = sign(job_claims(jti="replayed-after-restart"))
        self.assertEqual(self.ticket(token)[0], 200, self.lines[-1])
        self.assertEqual(self.restart(), 1)
        self.assertEqual(self.ticket(token)[0], 403)
        self.assertEqual(self.lines[-1]["reason"], "replayed_token")
        self.assertEqual(self.ticket(sign(job_claims(jti="a-new-one")))[0], 200, "another token is answered as before")

    def test_the_file_holds_the_hash_and_the_expiry_only(self):
        self.ticket(sign(job_claims(jti="never-in-the-file")))
        self.restart()
        with open(os.path.join(self.dir.name, "state", "state.json"), encoding="utf-8") as handle:
            data = json.load(handle)
        part = data["stores"]["used_tokens"]["until"]
        self.assertEqual(list(part), [hashlib.sha256(b"never-in-the-file").hexdigest()])
        self.assertNotIn("never-in-the-file", json.dumps(data))

    def test_an_expired_one_is_not_read_back(self):
        self.ticket(sign(job_claims(jti="long-gone")))
        self.assertEqual(self.restart(at=NOW + 2 * 24 * 3600), 0)

    def test_an_entry_out_of_shape_is_left_out(self):
        used = broker.UsedTokens()
        rows = {"a" * 64: NOW + 600, "b" * 64: NOW - 1, "c" * 64: NOW + 3 * 24 * 3600, "d" * 64: True, "not-a-hash": NOW + 600, "e" * 64: "soon"}
        self.assertEqual(used.restore({"until": rows}, NOW), 1)
        self.assertEqual(used.snapshot(NOW), {"until": {"a" * 64: float(NOW + 600)}})

    def test_seen_and_take_go_by_the_hash(self):
        used = broker.UsedTokens()
        self.assertTrue(used.take("jti-1", NOW + 600, NOW))
        self.assertTrue(used.seen("jti-1", NOW))
        self.assertFalse(used.take("jti-1", NOW + 600, NOW))
        self.assertNotIn("jti-1", json.dumps(used.snapshot(NOW)))


def setUpModule():
    schedule_tests.setUpModule()


if __name__ == "__main__":
    unittest.main()
