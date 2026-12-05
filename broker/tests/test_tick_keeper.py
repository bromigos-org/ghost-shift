"""The tick keeper (tickkeeper.py; docs/events.md, "The tick keeper";
EXAMPLE-1209): with a business's `tick_keeper: true`, the broker starts
heartbeat.yml again when no tick has started for 15 minutes, with its
events App's token for the control repository alone. GitHub is a fake that
answers as its REST API does. No network."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import relay  # noqa: E402
import tickkeeper  # noqa: E402

NOW = 1796000000.0     # 2026-11-30
TOKEN = "ghs_keeper" + "k" * 30
REPO = "example-org/control"


def iso(at):
    return tickkeeper._iso(at)


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.ticks = [NOW - 20 * 60]
        self.beats = []
        self.switch = "true"
        self.fail = {}

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace(tickkeeper.GITHUB_API, "")
        self.calls.append((method, path, headers.get("Authorization", "")[:12], json.loads(body) if body else None))
        for prefix, answer in self.fail.items():
            if path.startswith(prefix):
                return answer
        if method == "GET" and path == f"/repos/{REPO}/installation":
            return 200, {}, json.dumps({"id": 4242, "account": {"login": "example-org"}}).encode()
        if method == "POST" and path == "/app/installations/4242/access_tokens":
            return 201, {}, json.dumps({"token": TOKEN, "expires_at": iso(NOW + 3600)}).encode()
        if method == "GET" and path.startswith(f"/repos/{REPO}/actions/workflows/tick.yml/runs"):
            return 200, {}, json.dumps({"workflow_runs": [{"id": n, "created_at": iso(t), "status": "completed"}
                                                          for n, t in enumerate(sorted(self.ticks, reverse=True))]}).encode()
        if method == "GET" and path == f"/repos/{REPO}/actions/variables/AGENTS_ENABLED":
            if self.switch is None:
                return 404, {}, b'{"message":"Not Found"}'
            return 200, {}, json.dumps({"name": "AGENTS_ENABLED", "value": self.switch}).encode()
        if method == "GET" and path.startswith(f"/repos/{REPO}/actions/workflows/heartbeat.yml/runs"):
            return 200, {}, json.dumps({"workflow_runs": [{"id": 9, "status": s, "created_at": iso(NOW - 60)} for s in self.beats]}).encode()
        if method == "POST" and path == f"/repos/{REPO}/actions/workflows/heartbeat.yml/dispatches":
            return 204, {}, b""
        return 404, {}, b'{"message":"Not Found"}'

    def dispatches(self):
        return [c for c in self.calls if c[0] == "POST" and c[1].endswith("/dispatches")]


class Keeper(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        app = os.path.join(self.dir.name, "example")
        os.makedirs(app)
        for name, value in (("github_app_id", b"123456"), ("github_app_private_key", b"a stand-in for the key: the JWT is faked")):
            with open(os.path.join(app, name), "wb") as handle:
                handle.write(value)
        self.now = NOW
        self.github = FakeGitHub()
        self.lines, self.notices = [], []
        self.keeper = tickkeeper.TickKeeper({"example": (REPO, "main")}, self.dir.name, log=lambda **f: self.lines.append(f),
                                            notice=lambda b, line, at: self.notices.append((b, line)), send=self.github,
                                            clock=lambda: self.now, jwt=lambda app_id, key, now: "eyJhb.jwt.sig")

    def check(self, minutes_later=0):
        self.now += minutes_later * 60
        return self.keeper.check("example")

    def test_no_dispatch_while_a_tick_started_within_15_minutes(self):
        self.github.ticks = [NOW - 14 * 60]
        self.assertEqual(self.check(), "ticking")
        self.assertEqual(self.github.dispatches(), [])
        reads = [c[1] for c in self.github.calls if c[0] == "GET" and "/actions/" in c[1]]
        self.assertEqual(reads, [f"/repos/{REPO}/actions/workflows/tick.yml/runs?per_page=3"], "one cheap read, newest first")

    def test_one_dispatch_after_15_minutes_and_not_again_within_15(self):
        self.assertEqual(self.check(), "dispatched")
        (call,) = self.github.dispatches()
        self.assertEqual((call[1], call[2], call[3]), (f"/repos/{REPO}/actions/workflows/heartbeat.yml/dispatches", "Bearer ghs_k", {"ref": "main"}))
        line = [x for x in self.lines if x.get("result") == "dispatched"][-1]
        self.assertEqual((line["business"], line["minutes"], line["ref"]), ("example", 20, "main"))
        self.assertEqual(self.notices, [("example", "The tick had stopped: no tick started for 20 minutes. The lab started the heartbeat again.")])
        # Still no tick: read again in 5 minutes, but no second dispatch within 15.
        self.assertEqual(self.check(1), "not_yet", "at most every 5 minutes")
        self.assertEqual(self.check(5), "dispatched_lately")
        self.assertEqual(self.check(5), "dispatched_lately")
        self.assertEqual(self.check(5), "dispatched")
        self.assertEqual(len(self.github.dispatches()), 2)
        self.assertNotIn(TOKEN, json.dumps(self.lines))
        self.assertNotIn("eyJhb.jwt", json.dumps(self.lines))

    def test_the_token_is_for_the_control_repository_alone_with_two_permissions(self):
        self.check()
        mints = [c for c in self.github.calls if c[1].endswith("/access_tokens")]
        self.assertEqual([c[3] for c in mints], [{"repositories": ["control"], "permissions": {"actions": "write", "variables": "read"}}])
        self.assertEqual([c[2] for c in self.github.calls[:2]], ["Bearer eyJhb", "Bearer eyJhb"], "found and minted with the App's JWT")
        self.check(16)
        self.assertEqual(len([c for c in self.github.calls if c[1].endswith("/access_tokens")]), 1, "kept until near its end")

    def test_none_while_a_heartbeat_is_queued_or_running(self):
        for status in ("queued", "in_progress", "waiting", "pending"):
            self.github.beats = ["completed", status]
            self.assertEqual(self.check(6), "beat_waiting", status)
        self.assertEqual(self.github.dispatches(), [])
        self.github.beats = ["completed", "completed"]
        self.assertEqual(self.check(6), "dispatched")

    def test_none_while_the_agents_are_switched_off(self):
        for value in ("false", "", None):
            self.github.switch = value
            self.assertEqual(self.check(6), "switched_off")
        self.assertEqual(self.github.dispatches(), [])

    def test_a_403_or_429_backs_off_until_the_reset_it_names(self):
        reset = int(NOW + 40 * 60)
        self.github.fail = {f"/repos/{REPO}/actions/workflows/tick.yml": (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)},
                                                                            b'{"message":"API rate limit exceeded"}')}
        self.assertEqual(self.check(), "rate_limited")
        line = self.lines[-1]
        self.assertEqual((line["step"], line["status"], line["until"]), ("tick_runs", 403, iso(reset)))
        self.github.fail = {}
        asked = len(self.github.calls)
        self.assertEqual(self.check(10), "backing_off")
        self.assertEqual(self.check(29), "backing_off")
        self.assertEqual(len(self.github.calls), asked, "GitHub is not asked while backing off")
        self.assertEqual(self.check(1), "dispatched", "after the reset")
        # A 429 on the dispatch, with retry-after.
        self.github.fail = {f"/repos/{REPO}/actions/workflows/heartbeat.yml/dispatches": (429, {"retry-after": "120"}, b"")}
        self.assertEqual(self.check(16), "rate_limited")
        self.assertEqual(self.check(1), "backing_off")
        self.github.fail = {}
        self.assertEqual(self.check(2), "not_yet", "past the reset, but read at most every 5 minutes")
        self.assertEqual(self.check(2), "dispatched")
        # A 403 that names no reset: the default wait.
        self.github.fail = {f"/repos/{REPO}/actions/workflows/heartbeat.yml/dispatches": (403, {}, b'{"message":"Resource not accessible"}')}
        self.assertEqual(self.check(16), "forbidden")
        self.assertEqual(self.check(14), "backing_off")

    def test_an_installation_that_does_not_cover_the_control_repository_does_nothing(self):
        self.github.fail = {f"/repos/{REPO}/installation": (404, {}, b"")}
        self.assertEqual(self.check(), "not_installed")
        self.assertEqual(self.check(30), "backing_off", "looked at again within the hour")
        self.github.fail = {"/app/installations/4242/access_tokens": (422, {}, b'{"message":"permissions not granted"}')}
        self.assertEqual(self.check(31), "not_granted")
        self.assertEqual(self.github.dispatches(), [])

    def test_without_the_apps_files_nothing_is_asked(self):
        os.remove(os.path.join(self.dir.name, "example", "github_app_private_key"))
        self.assertEqual(self.check(), "no_app")
        self.assertEqual(self.github.calls, [])

    def test_the_switch_off_means_nothing(self):
        text = json.dumps({"relay": "https://events.example.org", "businesses": {"example": {"sources": []}}})
        config = relay.parse_events_config(text, {"example"})
        self.assertEqual(config.keepers, ())
        self.assertEqual(tickkeeper.repos_of(Settings(), config.keepers), {})
        keeper = tickkeeper.TickKeeper(tickkeeper.repos_of(Settings(), config.keepers), self.dir.name, log=self.lines.append, send=self.github)
        self.assertIsNone(keeper.start(), "no thread")
        self.assertEqual(self.github.calls, [])
        on = relay.parse_events_config(json.dumps({"businesses": {"example": {"sources": [], "tick_keeper": True}}}), {"example"})
        self.assertEqual(on.keepers, ("example",))
        self.assertEqual(tickkeeper.repos_of(Settings(), on.keepers), {"example": (REPO, "main")})
        with self.assertRaises(relay.EventsConfigError):
            relay.parse_events_config(json.dumps({"businesses": {"example": {"sources": [], "tick_keeper": "yes"}}}), {"example"})

    def test_the_must_see_line_is_the_stores_keeper_notice(self):
        event = tickkeeper.notice_event("The tick had stopped.", NOW)
        self.assertEqual((event["type"], event["source"]["key"], event["payload"]["kind"]),
                         ("keeper.notice", f"keeper/notice/tick_keeper/{iso(NOW)[:10]}", "tick_keeper"))
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "sessions"))
        import keeping
        self.assertIn("tick_keeper", keeping.NOTICE_KINDS)
        self.assertTrue(keeping.NOTICE_KEY_RE.fullmatch(event["source"]["key"]))


class Business:
    name, repository, default_branch = "example", REPO, "main"


class Settings:
    businesses = (Business(),)


if __name__ == "__main__":
    unittest.main()
