"""The tick keeper (tickkeeper.py; docs/events.md, "The tick keeper"): with a business's `tick_keeper: true`, the broker starts
heartbeat.yml again when no tick has started for 15 minutes, with its
events App's token for the control repository alone. GitHub is a fake that
answers as its REST API does. No network."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import eventtickets  # noqa: E402
import relay  # noqa: E402
import tickkeeper  # noqa: E402

NOW = 1796000000.0     # 2026-11-30
TOKEN = "ghs_keeper" + "k" * 30
REPO = "example-org/control"
# What GitHub says the events App's installation holds once its owner has
# granted the keeper's permissions (`GET /orgs/{org}/installations`, the live
# bromigos-lab-events installation on 2026-12-07): Variables is
# `actions_variables`.
GRANTED = {"actions": "write", "actions_variables": "read", "checks": "read", "contents": "read", "issues": "read",
           "metadata": "read", "pull_requests": "read"}
LEVELS = {"read": 1, "write": 2, "admin": 3}


def iso(at):
    return tickkeeper._iso(at)


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.ticks = [NOW - 20 * 60]
        self.conclusions = {}      # a tick's start time -> its conclusion; "success" when not named
        self.beats = []
        self.beat_runs = None      # finished heartbeat runs, newest first: (id, created, conclusion)
        self.switch = "true"
        self.fail = {}
        self.installed = dict(GRANTED)

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace(tickkeeper.GITHUB_API, "")
        self.calls.append((method, path, headers.get("Authorization", "")[:12], json.loads(body) if body else None))
        for prefix, answer in self.fail.items():
            if path.startswith(prefix):
                return answer
        if method == "GET" and path == f"/repos/{REPO}/installation":
            return 200, {}, json.dumps({"id": 4242, "account": {"login": "example-org"}}).encode()
        if method == "POST" and path == "/app/installations/4242/access_tokens":
            # As GitHub answers: a permission the installation doesn't hold, by
            # that name and at least that level, is a 422 for the whole mint.
            asked = (json.loads(body) if body else {}).get("permissions") or {}
            if any(LEVELS.get(self.installed.get(name, ""), 0) < LEVELS.get(level, 9) for name, level in asked.items()):
                return 422, {}, b'{"message":"The permissions requested are not granted to this installation."}'
            return 201, {}, json.dumps({"token": TOKEN, "expires_at": iso(NOW + 3600)}).encode()
        if method == "GET" and path.startswith(f"/repos/{REPO}/actions/workflows/tick.yml/runs"):
            return 200, {}, json.dumps({"workflow_runs": [{"id": 1000 + int(t) % 100000, "created_at": iso(t), "status": "completed",
                                                           "conclusion": self.conclusions.get(t, "success")}
                                                          for t in sorted(self.ticks, reverse=True)]}).encode()
        if method == "GET" and path.startswith(f"/repos/{REPO}/actions/runs/") and "/jobs" in path:
            return 200, {}, json.dumps({"jobs": [{"id": 77, "name": "Plan and act", "conclusion": "failure", "steps": [
                {"name": "Fetch what the last Plan kept", "conclusion": "success"}, {"name": "Plan", "conclusion": "failure"},
                {"name": "Act", "conclusion": "skipped"}]}]}).encode()
        if method == "GET" and path.startswith(f"/repos/{REPO}/check-runs/77/annotations"):
            return 200, {}, json.dumps([{"annotation_level": "failure", "message": "Process completed with exit code 1."},
                                        {"annotation_level": "failure", "message": "KeyError: 'https://api.github.com/repos/x/issues/705/comments'"}]).encode()
        if method == "GET" and path == f"/repos/{REPO}/actions/variables/AGENTS_ENABLED":
            if self.switch is None:
                return 404, {}, b'{"message":"Not Found"}'
            return 200, {}, json.dumps({"name": "AGENTS_ENABLED", "value": self.switch}).encode()
        if method == "GET" and path.startswith(f"/repos/{REPO}/actions/workflows/heartbeat.yml/runs"):
            if self.beat_runs is not None:
                return 200, {}, json.dumps({"workflow_runs": [{"id": i, "status": "completed", "conclusion": c, "created_at": iso(t)}
                                                              for i, t, c in self.beat_runs]}).encode()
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
                                            notice=lambda b, line, at, kind="tick_keeper": self.notices.append((b, line) if kind == "tick_keeper" else (b, line, kind)),
                                            send=self.github,
                                            clock=lambda: self.now, jwt=lambda app_id, key, now: "eyJhb.jwt.sig")

    def check(self, minutes_later=0):
        self.now += minutes_later * 60
        return self.keeper.check("example")

    def test_a_list_of_runs_that_cannot_be_read_starts_nothing(self):
        # 2026-12-22: cut at 64 KiB, it read as "no tick ever ran".
        cut = json.dumps({"workflow_runs": [{"id": 1, "created_at": iso(NOW - 60)}] * 50}).encode()[:900]
        for path, step in (("tick.yml", "tick_runs"), ("heartbeat.yml", "beat_runs")):
            for answer in (cut, b"{}", b"[]", b'{"workflow_runs": null}', b'{"workflow_runs": [null]}', b'{"workflow_runs": [{}]}',
                           b'{"workflow_runs": [{"id": 5, "status": "completed", "created_at": "soon"}]}'):
                with self.subTest(path=path, answer=answer[:20]):
                    self.keeper.keep["example"].last = ""      # a result is logged when it changes
                    self.github.ticks = [NOW - 40 * 60]
                    self.github.fail = {f"/repos/{REPO}/actions/workflows/{path}/runs": (200, {}, answer)}
                    self.assertEqual(self.check(minutes_later=6), "github_unreadable")
                    self.assertEqual(self.lines[-1]["step"], step)
                    self.assertEqual((self.github.dispatches(), self.notices), ([], []))

    def test_a_failing_tick_is_told_from_a_list_longer_than_64_kib(self):
        runs = json.dumps({"workflow_runs": [{"id": 90 - i, "created_at": iso(NOW - (5 + 10 * i) * 60), "status": "completed", "conclusion": "failure",
                                              "repository": {"about": "x" * 13000}} for i in range(tickkeeper.TICK_PAGE)]}).encode()
        self.assertGreater(len(runs), 65536)
        self.github.fail = {f"/repos/{REPO}/actions/workflows/tick.yml/runs": (200, {}, runs)}
        self.check()
        self.assertEqual([n[2] for n in self.notices], ["tick_failing"])
        self.assertEqual(self.github.dispatches(), [])

    def test_a_long_answer_is_read_whole_and_a_too_long_one_is_none(self):
        import http.server
        import threading
        sizes = {"/cut": 900, "/ten-runs": 131031, "/most": tickkeeper.MAX_ANSWER, "/more": tickkeeper.MAX_ANSWER + 1}

        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                if self.path == "/cut":
                    self.send_header("Content-Length", "1000")
                elif self.path == "/ten-runs":
                    self.send_header("Content-Length", str(sizes[self.path]))
                self.end_headers()
                try:
                    self.wfile.write(b"x" * sizes[self.path])
                except OSError:
                    pass

            def log_message(self, *_args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        at = f"http://127.0.0.1:{server.server_address[1]}"
        for path in ("/ten-runs", "/most"):
            self.assertEqual(len(tickkeeper._send("GET", at + path, {}, None, 10)[2]), sizes[path])
        for path in ("/more", "/cut"):
            with self.assertRaises(tickkeeper.Unreachable):
                tickkeeper._send("GET", at + path, {}, None, 10)

    def test_jobs_that_cannot_be_read_are_read_again(self):
        self.github.ticks, self.github.conclusions = [NOW - 60], {NOW - 60: "cancelled"}
        jobs = f"/repos/{REPO}/actions/runs/{1000 + int(NOW - 60) % 100000}/jobs"
        self.github.fail = {jobs: (200, {}, b"{}")}
        self.check()
        self.assertEqual(self.keeper.keep["example"].cancelled, {})
        self.github.fail = {}
        self.check(minutes_later=6)
        self.assertEqual(list(self.keeper.keep["example"].cancelled.values()), [True])

    def test_no_dispatch_while_a_tick_started_within_15_minutes(self):
        self.github.ticks = [NOW - 14 * 60]
        self.assertEqual(self.check(), "ticking")
        self.assertEqual(self.github.dispatches(), [])
        reads = [c[1] for c in self.github.calls if c[0] == "GET" and "/actions/" in c[1]]
        self.assertEqual(reads, [f"/repos/{REPO}/actions/workflows/tick.yml/runs?per_page=10"], "one cheap read, newest first")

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

    def test_a_stateless_token_is_taken(self):
        """GitHub's `ghs_<app id>_<JWT>` installation tokens, about 520 characters since 2026."""
        stateless = "ghs_4242_eyJhbGciOiJFUzI1NiJ9." + "eyJpbnN0YWxsYXRpb24i" * 18 + "." + "s1g-N_a" * 20
        self.github.fail["/app/installations/4242/access_tokens"] = (201, {}, json.dumps({"token": stateless, "expires_at": iso(NOW + 3600)}).encode())
        self.assertEqual(self.check(), "dispatched")
        self.assertEqual(self.github.dispatches()[0][2], "Bearer ghs_4")
        self.assertNotIn(stateless, json.dumps(self.lines))

    def test_the_token_is_for_the_control_repository_alone_with_three_permissions(self):
        self.check()
        mints = [c for c in self.github.calls if c[1].endswith("/access_tokens")]
        self.assertEqual([c[3] for c in mints], [{"repositories": ["control"], "permissions": {"actions": "write", "actions_variables": "read",
                                                                                               "checks": "read"}}])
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

    def test_it_asks_only_for_permissions_by_the_names_the_installation_holds(self):
        """ticket 1676: the keeper asked for `variables: read`, a name no
        installation holds (GitHub's is `actions_variables`), so every mint
        was a 422 and it logged `not_granted` long after the owner granted
        Variables read."""
        for name, level in tickkeeper.PERMISSIONS.items():
            self.assertIn(name, GRANTED, f"{name}: not a name GitHub gives an installation's permission")
            self.assertGreaterEqual(LEVELS[GRANTED[name]], LEVELS[level], name)
        self.assertEqual(self.check(), "dispatched", "the granted installation mints, and the stalled tick is restarted")

    def test_not_granted_until_the_owner_grants_then_the_next_hourly_try_works(self):
        self.github.installed = {k: v for k, v in GRANTED.items() if k != "actions_variables"}
        self.github.installed["actions"] = "read"
        self.assertEqual(self.check(), "not_granted")
        self.assertEqual(self.check(30), "backing_off", "tried again within the hour: no")
        self.github.installed = dict(GRANTED)    # the owner accepts the new permissions on the installation
        self.assertEqual(self.check(31), "dispatched", "nothing about the refusal is kept past the hour")
        self.assertEqual([x["result"] for x in self.lines], ["not_granted", "dispatched"])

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



class FailingBeats(Keeper):
    """2026-12-10: from 17:02Z every heartbeat the keeper restarted failed in
    its beat (the events App was refused), so the keeper restarted it every 15
    minutes for five hours and said only that it had. Two or more failed beats
    in a row are now one must-see line with the step and the error."""

    def test_two_failed_beats_in_a_row_are_one_line_and_the_restart_still_goes(self):
        self.github.beat_runs = [(31, NOW - 5 * 60, "failure"), (30, NOW - 20 * 60, "failure"), (29, NOW - 40 * 60, "success")]
        self.assertEqual(self.check(), "dispatched", "the keeper still restarts the heartbeat")
        told = [n for n in self.notices if len(n) == 3 and n[2] == "heartbeat_failing"]
        self.assertEqual(len(told), 1)
        self.assertTrue(told[0][1].startswith(f"The heartbeat failed 2 times in a row since {iso(NOW - 20 * 60)[11:16]} UTC, so no tick starts; step Plan: KeyError: "),
                        told[0][1])
        self.assertLessEqual(len(told[0][1]), 160)
        line = [x for x in self.lines if x.get("result") == "beats_failing_told"][-1]
        self.assertEqual((line["failed"], line["run"], line["step"]), (2, 31, "Plan"))
        self.assertNotIn(TOKEN, json.dumps(self.lines))
        # The same streak is told once.
        self.github.beat_runs.insert(0, (32, NOW + 60, "failure"))
        self.check(16)
        self.assertEqual(len([n for n in self.notices if len(n) == 3 and n[2] == "heartbeat_failing"]), 1)

    def test_one_failed_beat_or_a_cancelled_one_is_not_a_streak(self):
        self.github.beat_runs = [(31, NOW - 5 * 60, "failure"), (30, NOW - 10 * 60, "cancelled"), (29, NOW - 20 * 60, "success")]
        self.assertEqual(self.check(), "dispatched")
        self.assertEqual([n for n in self.notices if len(n) == 3], [])
        self.assertIsNone(tickkeeper.beats_failing([{"id": 1, "status": "completed", "conclusion": "failure", "created_at": iso(NOW)}]))

    def test_the_notice_kind_is_one_the_store_takes(self):
        event = tickkeeper.notice_event("The heartbeat failed", NOW, "heartbeat_failing")
        self.assertEqual(event["source"]["key"], f"keeper/notice/heartbeat_failing/{iso(NOW)[:10]}")



class WhichAttempt(unittest.TestCase):
    """tickkeeper.Attempts: the attempt of a run that is going on now (broker.py `sessions_ledger_write`)."""

    def setUp(self):
        Keeper.setUp(self)
        self.attempts = tickkeeper.Attempts(self.keeper)
        self.say()

    def say(self, http=200, **run):
        self.github.fail[f"/repos/{REPO}/actions/runs/5"] = (http, {}, json.dumps({"id": 5, "run_attempt": 2, "status": "in_progress", **run}).encode())

    def runs_asked(self):
        return len([c for c in self.github.calls if "/actions/runs/5" in c[1]])

    def test_the_attempt_going_on_asked_once_a_minute(self):
        self.assertEqual(self.attempts.running("example", REPO.upper(), 5), 2)
        self.assertEqual((self.attempts.running("example", REPO, 5), self.runs_asked()), (0, 1), "asked a moment ago")
        self.now += 61
        self.assertEqual((self.attempts.running("example", REPO, 5), self.runs_asked()), (2, 2))

    def test_none_when_it_is_over_or_the_answer_says_nothing(self):
        for change in ({"status": "completed"}, {"status": None}, {"status": "odd"}, {"id": 6}, {"run_attempt": True}, {"run_attempt": "2"}, {"run_attempt": 0}, {"status_code": 1, "run_attempt": None}):
            self.now += 61
            self.say(**change)
            self.assertEqual(self.attempts.running("example", REPO, 5), 0, change)

    def test_none_and_nothing_asked_of_another_repository_or_business(self):
        self.assertEqual((self.attempts.running("example", "example-org/app", 5), self.attempts.running("other", REPO, 5), self.runs_asked()), (0, 0, 0))

    def test_a_refusal_backs_off_here_and_not_the_keeper(self):
        self.say(http=403)
        self.assertEqual(self.attempts.running("example", REPO, 5), 0)
        self.now += 61
        self.assertEqual((self.attempts.running("example", REPO, 5), self.runs_asked()), (0, 1), "backing off")
        self.assertEqual(self.keeper.keep["example"].backoff_until, 0.0)


if __name__ == "__main__":
    unittest.main()


class FailingTicks(Keeper):
    """2026-12-07: every tick failed in Plan for two hours (a KeyError) while
    the ticks still started, so the keeper saw nothing wrong and nothing said
    so. Now a failing streak is one must-see line with the step and error."""

    def failing(self, count, every=2, last_good=None):
        self.github.ticks = [NOW - (n * every + 1) * 60 for n in range(count)]
        for t in self.github.ticks:
            self.github.conclusions[t] = "failure"
        if last_good is not None:
            self.github.ticks.append(NOW - last_good * 60)

    def test_three_failed_in_a_row_is_one_line_with_the_step_and_the_error(self):
        self.failing(3, last_good=8)
        self.assertEqual(self.check(), "failing_told")
        (notice,) = self.notices
        self.assertEqual(notice[2], "tick_failing")
        self.assertTrue(notice[1].startswith(f"Every tick failing since {iso(NOW - 5 * 60)[11:16]} UTC (3 in a row), step Plan: KeyError: "), notice[1])
        self.assertLessEqual(len(notice[1]), 160)
        self.assertEqual(self.github.dispatches(), [], "a tick that starts and fails is not helped by a new beat")
        line = [x for x in self.lines if x.get("result") == "failing_told"][-1]
        self.assertEqual((line["failed"], line["step"]), (3, "Plan"))
        self.assertNotIn(TOKEN, json.dumps(self.lines))
        # The same streak is told once; it goes on failing, the keeper says "failing".
        self.github.ticks.insert(0, NOW + 4 * 60)
        self.github.conclusions[NOW + 4 * 60] = "failure"
        self.assertEqual(self.check(5), "failing")
        self.assertEqual(len(self.notices), 1)

    def test_two_failures_after_a_recent_success_are_not_yet_a_streak(self):
        self.failing(2, last_good=6)
        self.assertEqual(self.check(), "ticking")
        self.assertEqual(self.notices, [])

    def test_no_success_for_thirty_minutes_with_a_failure_since(self):
        self.failing(2, every=10, last_good=31)
        self.assertEqual(self.check(), "failing_told")
        self.assertIn("(2 in a row)", self.notices[0][1])

    def test_cancelled_ticks_neither_break_nor_make_a_streak(self):
        self.failing(3, last_good=9)
        self.github.ticks.append(NOW - 30)
        self.github.conclusions[NOW - 30] = "cancelled"
        # The stand-in's jobs say that one stopped in Plan, so since 2026-12-12 it is one more failure
        # (CancelledTicks); a tick replaced while it waited still neither breaks nor makes one.
        self.assertEqual(self.check(), "failing_told")

    def test_a_success_ends_the_streak_and_a_new_one_is_told_again(self):
        self.failing(3, last_good=8)
        self.assertEqual(self.check(), "failing_told")
        self.github.ticks.insert(0, NOW + 60)
        self.assertEqual(self.check(5), "ticking")
        for n in range(3):
            t = NOW + (10 + n * 2) * 60
            self.github.ticks.insert(0, t)
            self.github.conclusions[t] = "failure"
        self.assertEqual(self.check(15), "failing_told")
        # The store keeps a kind's first line of the day (its key is the kind
        # and the day): the second streak the same day is a log line, never
        # other words under that key (2026-12-12, `same_key_other_content`).
        self.assertEqual(len(self.notices), 1)
        self.assertEqual([x["kind"] for x in self.lines if x.get("result") == "notice_told_already"], ["tick_failing"])
        # The next day, a new streak is told again.
        self.now += 24 * 3600
        self.github.ticks.insert(0, self.now - 60)
        self.assertEqual(self.check(), "ticking")
        for n in range(3):
            t = self.now + (10 + n * 2) * 60
            self.github.ticks.insert(0, t)
            self.github.conclusions[t] = "failure"
        self.assertEqual(self.check(15), "failing_told")
        self.assertEqual(len(self.notices), 2)
        self.assertEqual(len(self.keeper.keep["example"].told), 1, "only the newest day is remembered")

    def test_a_second_restart_the_same_day_is_not_told_again(self):
        """2026-12-12: the bromigos keeper's second `tick_keeper` line of the
        day was refused by the store as `same_key_other_content`."""
        self.keeper.notice = lambda b, line, at, kind="tick_keeper": (_ for _ in ()).throw(OSError("away"))
        self.github.ticks = []
        self.assertEqual(self.check(), "dispatched")
        self.assertEqual(self.keeper.keep["example"].told, set(), "a notice that did not go is not told")
        self.keeper.notice = lambda b, line, at, kind="tick_keeper": self.notices.append((b, line, kind))
        self.assertEqual(self.check(16), "dispatched")
        self.assertEqual(self.check(16), "dispatched")
        self.assertEqual([n[2] for n in self.notices], ["tick_keeper"])

    def test_the_jobs_or_annotations_unreadable_still_say_it_is_failing(self):
        self.failing(4, last_good=10)
        self.github.fail[f"/repos/{REPO}/actions/runs/"] = (500, {}, b"")
        self.assertEqual(self.check(), "failing_told")
        self.assertEqual(self.notices[0][1], f"Every tick failing since {iso(NOW - 7 * 60)[11:16]} UTC (4 in a row).")

    def test_the_notice_event_is_the_stores_kind_and_day(self):
        event = tickkeeper.notice_event("Every tick failing", NOW, "tick_failing")
        self.assertEqual(event["source"]["key"], f"keeper/notice/tick_failing/{iso(NOW)[:10]}")
        self.assertEqual(event["payload"]["kind"], "tick_failing")
        with self.assertRaises(ValueError):
            tickkeeper.notice_event("x", NOW, "other")

    def test_error_line_skips_the_runners_exit_code_line(self):
        raw = json.dumps([{"annotation_level": "failure", "message": "Process completed with exit code 1."}]).encode()
        self.assertEqual(tickkeeper.error_line(raw), "Process completed with exit code 1.")
        self.assertEqual(tickkeeper.error_line(b"not json"), "")


class CancelledGitHub(FakeGitHub):
    """GitHub whose cancelled ticks' jobs say how they ended: `stopped` maps a
    tick's start time to its job's steps ([(name, conclusion)]); a cancelled
    tick not named has no job (it was replaced while it waited)."""

    def __init__(self):
        super().__init__()
        self.stopped = {}

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace(tickkeeper.GITHUB_API, "")
        if method == "GET" and path.startswith(f"/repos/{REPO}/actions/runs/") and "/jobs" in path:
            self.calls.append((method, path, headers.get("Authorization", "")[:12], None))
            rid = int(path.split("/actions/runs/")[1].split("/")[0])
            steps = next((v for t, v in self.stopped.items() if 1000 + int(t) % 100000 == rid), None)
            jobs = [] if steps is None else [{"id": 77, "name": "Plan and act", "conclusion": "cancelled",
                                              "steps": [{"name": n, "conclusion": c} for n, c in steps]}]
            return 200, {}, json.dumps({"jobs": jobs}).encode()
        return super().__call__(method, url, headers, body, timeout)


class CancelledTicks(unittest.TestCase):
    """2026-12-12: from 12:45 Pacific every tick's Act exited 1 on an unknown
    action and the step after it was cancelled, and earlier ticks timed out in
    Plan; GitHub called each run `cancelled`, and the keeper counted none of
    them, so nothing said the tick was failing. A cancelled tick that stopped a
    step now counts as failed; one replaced while it waited still does not."""

    check = Keeper.check

    def setUp(self):
        Keeper.setUp(self)      # its fixtures, not its tests
        self.github = CancelledGitHub()
        self.keeper.send = self.github

    def ticks(self, steps, count=3, every=2):
        self.github.ticks = [NOW - (n * every + 1) * 60 for n in range(count)]
        for t in self.github.ticks:
            self.github.conclusions[t] = "cancelled"
            if steps is not None:
                self.github.stopped[t] = steps

    def told(self):
        return [n for n in self.notices if len(n) == 3 and n[2] == "tick_failing"]

    def test_a_failed_act_in_a_cancelled_tick_is_failing_with_its_step_and_error(self):
        self.ticks([("Plan", "success"), ("Act", "failure"), ("Update the Status issue", "cancelled")])
        self.assertEqual(self.check(), "failing_told")
        (line,) = self.told()
        self.assertTrue(line[1].startswith(f"Every tick failing since {iso(NOW - 5 * 60)[11:16]} UTC (3 in a row), step Act: KeyError"), line[1])

    def test_a_tick_stopped_by_its_timeout_in_plan_is_failing(self):
        self.ticks([("Fetch the ledgers", "success"), ("Plan", "cancelled")])
        self.assertEqual(self.check(), "failing_told")
        self.assertIn(", step Plan", self.told()[0][1])

    def test_ticks_replaced_while_they_waited_are_still_neither(self):
        self.ticks(None)
        self.github.ticks.append(NOW - 20 * 60)       # the last good one, long enough ago
        self.assertNotEqual(self.check(), "failing_told")
        self.assertEqual(self.told(), [])

    def test_each_cancelled_tick_is_read_once_and_at_most_three_a_pass(self):
        self.ticks([("Act", "failure")], count=5)
        self.check()
        reads = lambda: len([c for c in self.github.calls if "/jobs" in c[1]])
        first = reads()
        self.assertLessEqual(first, tickkeeper.CANCELLED_READS + 1, "three cancelled ticks, and the newest's step for the line")
        self.check(6)
        self.check(6)
        self.assertLessEqual(reads(), first + 2 + 2, "the two left, then nothing more but the line's own read when told")
        self.assertEqual(len(self.keeper.keep["example"].cancelled), 5)

    def test_the_stopped_step_is_the_failed_one_first(self):
        self.assertEqual(tickkeeper.stopped_step({"steps": [{"name": "Status", "conclusion": "cancelled"}, {"name": "Act", "conclusion": "failure"}]}), "Act")
        self.assertEqual(tickkeeper.stopped_step({"steps": [{"name": "Plan", "conclusion": "cancelled"}]}), "Plan")
        self.assertEqual(tickkeeper.stopped_step({"steps": [{"name": "Plan", "conclusion": "success"}]}), "")
        self.assertEqual(tickkeeper.stopped_step({}), "")


class DoctorGitHub(FakeGitHub):
    """GitHub with a schedule's digests behind GraphQL: (number, created, labels), newest first."""

    def __init__(self):
        super().__init__()
        self.digests = [(2783, NOW - 30 * 60, ["digest", "schedule:shift-doctor"])]
        self.graphql = None    # (status, headers, body) to answer instead

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace(tickkeeper.GITHUB_API, "")
        if method == "POST" and path == "/graphql":
            self.calls.append((method, path, headers.get("Authorization", "")[:12], json.loads(body)))
            if self.graphql is not None:
                return self.graphql
            nodes = [{"number": n, "createdAt": iso(t), "labels": {"nodes": [{"name": x} for x in labels]}} for n, t, labels in self.digests]
            return 200, {}, json.dumps({"data": {"repository": {"issues": {"nodes": nodes}}}}).encode()
        return super().__call__(method, url, headers, body, timeout)


class DoctorSilent(unittest.TestCase):
    """2026-12-11 16:10 to 2026-12-12 05:49 Pacific, and again from 05:49, the
    shift doctor filed no digest: the tick that starts it timed out, and the
    doctor's silence was nobody's check. The keeper now reads the doctor's
    newest digest from the lab and, past two of its periods, says so once and
    hands one ticket to the event bus."""

    check = Keeper.check

    def setUp(self):
        Keeper.setUp(self)      # its fixtures, not its tests
        self.github = DoctorGitHub()
        self.tickets = []
        self.keeper = tickkeeper.TickKeeper({"example": (REPO, "main")}, self.dir.name, log=lambda **f: self.lines.append(f),
                                            notice=lambda b, line, at, kind="tick_keeper": self.notices.append((b, line, kind)),
                                            send=self.github, clock=lambda: self.now, jwt=lambda app_id, key, now: "eyJhb.jwt.sig",
                                            doctors=tickkeeper.doctors_of({"example": (REPO, "main")}),
                                            ticket=lambda b, subject, ticket, at: self.tickets.append((b, subject, ticket)))
        self.github.ticks = [NOW - 60]      # the tick itself starting: only the doctor is in question

    def silent(self):
        return [n for n in self.notices if n[2] == "doctor_silent"]

    def test_a_doctor_that_reports_says_nothing(self):
        self.assertEqual(self.check(), "ticking")
        self.assertEqual((self.silent(), self.tickets), ([], []))
        (graphql,) = [c for c in self.github.calls if c[1] == "/graphql"]
        self.assertEqual(graphql[3]["variables"], {"owner": "example-org", "name": "control", "labels": ["schedule:shift-doctor"]})

    def test_silent_past_two_periods_is_one_line_and_one_ticket(self):
        self.github.digests = [(2783, NOW - (2 * 60 + 1) * 60, ["digest", "schedule:shift-doctor"])]
        self.check()
        (told,) = self.silent()
        self.assertEqual(told[1], f"The shift-doctor has not reported for 2 h 1 min (last #2783 at {iso(NOW - 121 * 60)[11:16]} UTC), over 2 of its "
                                  "1 h 0 min periods: the system's self-repair is not running.")
        self.assertLessEqual(len(told[1]), 160)
        ((business, subject, ticket),) = self.tickets
        self.assertEqual((business, subject, ticket["repo"], ticket["kind"]), ("example", "doctor/shift-doctor/after/2783", "control", "fix"))
        self.assertIn(f"https://github.com/{REPO}/issues/2783", ticket["evidence"])
        self.assertTrue(ticket["why"].startswith("The alert ShiftDoctorSilent fired (severity critical). The shift-doctor is"), ticket["why"])
        for key in ("title", "why", "acceptance", "what", "if_accepted", "if_declined", "risk", "start", "not_in_scope"):
            self.assertTrue(ticket[key], key)
        self.assertLessEqual(len(ticket["title"]), 120)
        # Told once per silence, however many reads see it.
        self.check(16)
        self.check(16)
        self.assertEqual((len(self.silent()), len(self.tickets)), (1, 1))
        self.assertNotIn(TOKEN, json.dumps(self.lines))

    def test_exactly_two_periods_is_not_yet_silent(self):
        self.github.digests = [(2783, NOW - 120 * 60, ["digest", "schedule:shift-doctor"])]
        self.check()
        self.assertEqual(self.silent(), [])

    def test_it_is_told_while_the_tick_itself_is_failing(self):
        self.github.ticks = [NOW - (n * 2 + 1) * 60 for n in range(4)]
        for t in self.github.ticks:
            self.github.conclusions[t] = "failure"
        self.github.digests = [(2720, NOW - 13 * 3600, ["digest", "schedule:shift-doctor"])]
        self.assertEqual(self.check(), "failing_told")
        self.assertEqual(len(self.silent()), 1)
        self.assertEqual(len(self.tickets), 1)

    def test_a_new_digest_ends_the_silence_and_the_next_is_told_again(self):
        self.github.digests = [(2783, NOW - 3 * 3600, ["digest", "schedule:shift-doctor"])]
        self.check()
        self.github.digests.insert(0, (2790, self.now + 60, ["digest", "schedule:shift-doctor"]))
        self.check(16)
        self.assertEqual([x["result"] for x in self.lines if x.get("result", "").startswith("doctor_")][-1], "doctor_reporting")
        self.now += 3 * 3600
        self.check()
        self.assertEqual(len(self.silent()), 2)
        self.assertEqual([t[1] for t in self.tickets], ["doctor/shift-doctor/after/2783", "doctor/shift-doctor/after/2790"])

    def test_only_digests_count_and_no_digest_at_all_says_nothing(self):
        self.github.digests = [(2800, NOW - 60, ["schedule:shift-doctor"]), (2783, NOW - 5 * 3600, ["digest", "schedule:shift-doctor"])]
        self.check()
        self.assertEqual(len(self.silent()), 1, "a non-digest issue with the label is not a report")
        self.github.digests = []
        self.keeper.keep["example"].doctor_told = ""
        self.check(16)
        self.assertEqual(len(self.silent()), 1)
        self.assertIn("doctor_no_digest", [x["result"] for x in self.lines])

    def test_read_at_most_every_15_minutes(self):
        self.check()
        self.check(6)
        self.check(6)
        self.assertEqual(len([c for c in self.github.calls if c[1] == "/graphql"]), 1)
        self.check(6)
        self.assertEqual(len([c for c in self.github.calls if c[1] == "/graphql"]), 2)

    def test_its_token_is_issues_read_alone_and_kept_apart(self):
        self.check()
        mints = [c[3]["permissions"] for c in self.github.calls if c[0] == "POST" and c[1].endswith("/access_tokens")]
        self.assertIn({"issues": "read"}, mints)
        self.assertIn(tickkeeper.PERMISSIONS, mints)

    def test_a_refused_issues_mint_never_stops_the_ticks_watch(self):
        self.github.installed.pop("issues")
        self.github.ticks = [NOW - 20 * 60]
        self.assertEqual(self.check(), "dispatched")
        self.assertIn("doctor_not_granted", [x["result"] for x in self.lines])
        # Asked again in an hour, not every pass.
        mints = lambda: len([c for c in self.github.calls if c[0] == "POST" and c[1].endswith("/access_tokens") and c[3]["permissions"] == {"issues": "read"}])
        self.check(16)
        self.assertEqual(mints(), 1)
        self.check(50)
        self.assertEqual(mints(), 2)

    def test_a_refused_read_waits_on_its_own(self):
        self.github.graphql = (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(NOW + 1800))}, b"{}")
        self.assertEqual(self.check(), "ticking")
        self.assertEqual(self.keeper.keep["example"].backoff_until, 0.0, "the tick's watch is not held back")
        self.github.graphql = None
        self.check(16)
        self.assertEqual(len([c for c in self.github.calls if c[1] == "/graphql"]), 1, "not before the reset")
        self.check(15)
        self.assertEqual(len([c for c in self.github.calls if c[1] == "/graphql"]), 2)

    def test_the_notice_kind_is_one_the_store_takes(self):
        event = tickkeeper.notice_event("The shift-doctor has not reported", NOW, "doctor_silent")
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "sessions"))
        import keeping
        self.assertIn("doctor_silent", keeping.NOTICE_KINDS)
        self.assertTrue(keeping.NOTICE_KEY_RE.fullmatch(event["source"]["key"]))

    def test_without_doctors_nothing_more_is_read(self):
        keeper = tickkeeper.TickKeeper({"example": (REPO, "main")}, self.dir.name, log=lambda **f: None, send=self.github,
                                       clock=lambda: self.now, jwt=lambda app_id, key, now: "eyJhb.jwt.sig")
        keeper.check("example")
        self.assertEqual([c for c in self.github.calls if c[1] == "/graphql"], [])


class TicksNotStored(unittest.TestCase):
    """2026-12-24, from about 11:00 Pacific: the session store could not take
    one tick, every run of the session step sent that one again, the later
    ones waited, and nobody was told for two hours."""

    check = Keeper.check

    def setUp(self):
        Keeper.setUp(self)      # its fixtures, not its tests
        self.tickets = []
        self.stored = tickkeeper.TicksStored(clock=lambda: self.now)
        self.keeper = tickkeeper.TickKeeper({"example": (REPO, "main")}, self.dir.name, log=lambda **f: self.lines.append(f),
                                            notice=lambda b, line, at, kind="tick_keeper": self.notices.append((b, line, kind)),
                                            send=self.github, clock=lambda: self.now, jwt=lambda app_id, key, now: "eyJhb.jwt.sig",
                                            ticket=lambda b, subject, ticket, at: self.tickets.append((b, subject, ticket)), stored=self.stored)
        self.marker("51649324370")

    def marker(self, run, status="appended", business="example"):
        body = json.dumps({"schema": 1, "events": [{"type": "x", "source": {"key": "other"}}, {"type": "x", "source": {"key": f"wakes/tick/{run}"}}]},
                          separators=(",", ":")).encode()
        self.stored.took(business, body, [{"status": "appended"}, {"status": status}])

    def pass_after(self, minutes):
        self.github.ticks = [self.now + minutes * 60 - 60]      # the ticks themselves go on
        self.check(minutes)

    def told(self):
        return [n for n in self.notices if n[2] == "ticks_not_stored"]

    def test_a_store_that_takes_its_ticks_says_nothing(self):
        for run in range(8):
            self.pass_after(20)
            self.marker(str(run + 1))
        self.assertEqual((self.told(), self.tickets), ([], []))

    def failing_at(self, *minutes):
        """The store fails at these minutes; the keeper looks every five in between. The minute it told, or None."""
        start, told, before = self.now, None, len(self.told())
        for minute in range(0, 121, 5):
            for at in [m for m in minutes if minute - 5 < m <= minute]:
                self.now = start + at * 60
                self.stored.failed("example")
            self.now = start + minute * 60
            self.github.ticks = [self.now - 60]
            self.keeper.check("example")
            if len(self.told()) > before:
                told = minute
            if told is not None or minute >= 55:
                break
        return told

    def test_the_afternoon_it_was_made_for_is_told_after_half_an_hour(self):
        """20:01, 20:16, 20:32, 20:51 UTC: one line and one ticket at 20:31, however many reads see it after."""
        self.assertEqual(self.failing_at(0, 15, 31, 50), 30)
        (told,) = self.told()
        self.assertEqual(told[1], f"The session store has taken no tick for 30 min (since {iso(NOW)[11:16]} UTC): it could not take 2 batches of one. "
                                  "Every screen shows the state of then.")
        self.assertLessEqual(len(told[1]), 160)
        ((business, subject, ticket),) = self.tickets
        self.assertEqual((business, subject, ticket["repo"], ticket["kind"]), ("example", "store/after/51649324370", "control", "fix"))
        self.assertTrue(ticket["why"].startswith("The alert SessionStoreTakesNoTick fired (severity critical). The last tick the store took was run 51649324370"))
        self.assertIn(f"From {iso(NOW)} to {iso(NOW + 15 * 60)} it could not take 2 batches", ticket["why"])
        self.assertEqual(ticket["evidence"], [f"https://github.com/{REPO}/actions/workflows/sessions-tick.yml"])
        for key in ("title", "why", "acceptance", "what", "if_accepted", "if_declined", "risk", "start", "not_in_scope"):
            self.assertTrue(ticket[key], key)
        self.assertLessEqual(len(ticket["title"]), 120)
        for minutes in (1, 19, 30, 60):     # the last failure grows old, a new count begins, an hour passes: the same silence
            self.pass_after(minutes)
            self.stored.failed("example")
        self.assertEqual((len(self.told()), len(self.tickets)), (1, 1), "told once until a tick gets through")

    def test_a_blip_while_the_store_restarts_and_a_long_tick_after_it_is_no_silence(self):
        self.assertIsNone(self.failing_at(0))
        self.marker("51649324371")
        self.assertIsNone(self.failing_at(0, 1, 2), "one run's batches, sent again within minutes")

    def test_two_blips_an_hour_apart_are_two_blips(self):
        self.stored.failed("example")
        self.pass_after(35)
        self.marker("51649324371")
        self.pass_after(25)
        self.stored.failed("example")
        self.pass_after(31)
        self.assertEqual((self.told(), self.tickets), ([], []))
        # And with no tick in between, the second begins a count of its own.
        fresh = tickkeeper.TicksStored(clock=lambda: self.now)
        fresh.failed("example")
        self.now += 3600
        fresh.failed("example")
        self.assertEqual((fresh.read("example")["failing"], fresh.read("example")["batches"]), (self.now, 1))
        self.assertFalse(tickkeeper.still_failing(fresh.read("example"), self.now + 1800))

    def test_a_tick_that_gets_through_ends_it_and_the_next_silence_is_told_again(self):
        self.assertEqual(self.failing_at(0, 15), 30)
        self.marker("51649324371")
        self.pass_after(6)
        self.assertEqual(len(self.told()), 1)
        self.assertIn("ticks_stored_again", [line.get("result") for line in self.lines])
        self.assertEqual(self.failing_at(0, 15), 30)
        self.assertEqual([t[1] for t in self.tickets], ["store/after/51649324370", "store/after/51649324371"])

    def test_its_ticket_closes_when_a_tick_gets_through_also_after_a_restart(self):
        """Until 2026-12-26 it stayed open for a week, whatever the store took since."""
        bus = eventtickets.EventTickets()
        source = relay.Source(name=tickkeeper.DOCTOR_SOURCE, kind="github", arrives="lab", max_per_hour=2, max_per_day=6, escalate_after=7200)
        self.keeper.ticket = lambda b, subject, ticket, at: bus.add(b, source, subject, "store-" + subject.rsplit("/", 1)[-1], ticket, at)
        self.keeper.cleared = lambda b, begins, but, at: tickkeeper.close_told(bus, b, begins, but, at)
        self.assertEqual(self.failing_at(0, 15), 30)
        (key,) = [t["key"] for t in bus.pending("example", self.now)["tickets"]]
        bus.record("example", [{"key": key, "outcome": "started", "rule": None, "ref": "control#7", "url": None, "made": "ghost/77/event/1"}], self.now)
        self.pass_after(30)       # the last failure is old, and still no tick got through
        self.assertEqual(bus.pending("example", self.now)["open"], ["ghost/77/event/1"])
        self.keeper.stored = tickkeeper.TicksStored(clock=lambda: self.now)      # a new broker: it knows of no tick yet
        self.keeper.keep["example"].stored_told = None
        self.pass_after(5)
        self.assertEqual(bus.pending("example", self.now)["open"], ["ghost/77/event/1"], "no tick seen is no tick that got through")
        self.stored = self.keeper.stored
        self.marker("51649324371")
        self.pass_after(5)
        pending = bus.pending("example", self.now)
        self.assertEqual((pending["open"], [c["ref"] for c in pending["closes"]]), ([], ["control#7"]))

    def test_no_tick_sent_at_all_is_told_after_an_hour(self):
        self.pass_after(50)
        self.assertEqual(self.told(), [], "a tick itself took up to 52 minutes")
        self.pass_after(11)
        self.assertIn("none reached it whole", self.told()[0][1])
        self.assertIn("Find why no tick reaches the store", self.tickets[0][2]["what"])

    def test_a_marker_the_store_refused_or_another_company_s_is_no_stored_tick(self):
        self.stored.failed("example")
        self.pass_after(15)
        self.stored.failed("example")
        self.marker("51649324371", status="refused")
        self.marker("51649324372", business="other")
        self.stored.took("example", b'{"wakes/tick/', [{"status": "appended"}])
        self.pass_after(16)
        self.assertEqual(len(self.told()), 1)

    def test_a_broker_that_just_started_counts_from_its_start(self):
        fresh = tickkeeper.TicksStored(clock=lambda: self.now)
        self.assertEqual(fresh.read("example"), {"last": NOW, "run": None, "failing": None, "failed": None, "batches": 0})
        self.assertIn("since this broker started", tickkeeper.stored_ticket(REPO, fresh.read("example"), 61, False)["why"])

    def test_agents_switched_off_send_no_tick_and_nothing_is_told(self):
        self.github.ticks = [NOW - 3600]
        self.github.switch = "false"
        self.assertEqual(self.check(120), "switched_off")
        self.assertEqual((self.told(), self.tickets), ([], []))

    def test_the_notice_kind_is_one_the_store_takes(self):
        event = tickkeeper.notice_event("The session store has taken no tick", NOW, "ticks_not_stored")
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "sessions"))
        import keeping
        self.assertIn("ticks_not_stored", keeping.NOTICE_KINDS)
        self.assertTrue(keeping.NOTICE_KEY_RE.fullmatch(event["source"]["key"]))


class ScheduleGitHub(FakeGitHub):
    """A fake that also answers a kept schedule's runs and its dispatch."""

    def __init__(self):
        super().__init__()
        self.ticks = [NOW - 2 * 60]           # the tick is fine: only the schedule is late
        self.watch_runs = [(NOW - 3 * 3600, "completed")]
        self.copy_runs = [(NOW - 60, "completed")]

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace(tickkeeper.GITHUB_API, "")
        kept = next((runs for file, runs in (("planner-watch.yml", self.watch_runs), ("sessions-tick.yml", self.copy_runs))
                     if path.startswith(f"/repos/{REPO}/actions/workflows/{file}/")), None)
        if kept is not None:
            self.calls.append((method, path, headers.get("Authorization", "")[:12], json.loads(body) if body else None))
            for prefix, answer in self.fail.items():
                if path.startswith(prefix):
                    return answer
            if method == "GET":
                return 200, {}, json.dumps({"workflow_runs": [{"id": 50 + i, "status": s, "created_at": iso(t)}
                                                              for i, (t, s) in enumerate(kept)]}).encode()
            return 204, {}, b""
        return super().__call__(method, url, headers, body, timeout)


class KeptSchedules(unittest.TestCase):
    """ticket 3042: GitHub fired planner-watch.yml's half-hourly cron about twice
    a day; the keeper starts it when its newest run is over 40 minutes old."""

    check = Keeper.check

    def setUp(self):
        Keeper.setUp(self)
        self.github = ScheduleGitHub()
        self.keeper = tickkeeper.TickKeeper({"example": (REPO, "main")}, self.dir.name, log=lambda **f: self.lines.append(f),
                                            notice=lambda b, line, at, kind="tick_keeper": self.notices.append((b, line, kind)),
                                            send=self.github, clock=lambda: self.now, jwt=lambda app_id, key, now: "eyJhb.jwt.sig",
                                            schedules=tickkeeper.schedules_of({"example": (REPO, "main")}))

    def watch_dispatches(self):
        return [c for c in self.github.dispatches() if "planner-watch.yml" in c[1]]

    def test_a_late_schedule_is_started_once_on_the_default_branch(self):
        self.assertEqual(self.check(), "ticking")
        (call,) = self.watch_dispatches()
        self.assertEqual((call[1], call[2], call[3]), (f"/repos/{REPO}/actions/workflows/planner-watch.yml/dispatches", "Bearer ghs_k", {"ref": "main"}))
        line = [x for x in self.lines if x.get("result") == "schedule_dispatched"][-1]
        self.assertEqual((line["workflow"], line["ref"], line["minutes"]), ("planner-watch.yml", "main", 180))
        self.assertEqual(self.notices, [], "a log line, not a must-see one")
        # Read again only after half its period, whatever the tick's passes do.
        self.github.watch_runs = [(self.now, "queued")]
        self.check(5)
        self.check(5)
        self.assertEqual(len(self.watch_dispatches()), 1)
        self.check(6)
        self.assertEqual(len(self.watch_dispatches()), 1, "a queued run is left alone")
        self.assertNotIn(TOKEN, json.dumps(self.lines))

    def test_a_schedule_that_ran_on_time_is_left_alone(self):
        self.github.watch_runs = [(NOW - 35 * 60, "completed")]
        self.check()
        self.assertEqual(self.watch_dispatches(), [])

    def test_never_while_the_agents_are_switched_off(self):
        self.github.ticks = [NOW - 60 * 60]
        self.github.switch = "false"
        self.assertEqual(self.check(), "switched_off")
        self.assertEqual(self.github.dispatches(), [])

    def test_a_403_backs_the_business_off(self):
        self.github.fail[f"/repos/{REPO}/actions/workflows/planner-watch.yml/runs"] = (429, {"retry-after": "600"}, b"{}")
        self.check()
        self.assertEqual(self.watch_dispatches(), [])
        self.assertEqual(self.check(5), "backing_off")

    def test_none_kept_without_the_setting(self):
        keeper = tickkeeper.TickKeeper({"example": (REPO, "main")}, self.dir.name, log=lambda **f: None, send=self.github,
                                       clock=lambda: self.now, jwt=lambda app_id, key, now: "eyJhb.jwt.sig")
        keeper.check("example")
        self.assertEqual(self.watch_dispatches(), [])
        self.assertEqual(tickkeeper.SCHEDULES, (("planner-watch.yml", 30 * 60), ("sessions-tick.yml", 20 * 60)))

    def copies(self):
        return [c for c in self.github.dispatches() if "sessions-tick.yml" in c[1]]

    def test_the_ledgers_copy_run_is_started_when_the_newest_is_over_half_an_hour_old(self):
        """2026-12-23: a round cut off at its limit never reached its last step, which starts this run."""
        self.github.watch_runs = [(NOW, "completed")]
        for minutes, status, started in ((29, "completed", 0), (31, "in_progress", 0), (31, "pending", 0), (31, "cancelled", 1)):
            with self.subTest(minutes=minutes, status=status):
                self.github.calls.clear()
                self.keeper.keep["example"].schedules_read_at = {}
                self.keeper.keep["example"].read_at = -1e12
                self.github.copy_runs = [(self.now - minutes * 60, status)]
                self.check(0)
                self.assertEqual(len(self.copies()), started)
        (call,) = self.copies()
        self.assertEqual((call[1], call[3]), (f"/repos/{REPO}/actions/workflows/sessions-tick.yml/dispatches", {"ref": "main"}))

    def test_one_late_schedule_does_not_stand_in_the_others_way(self):
        self.github.copy_runs = [(NOW - 45 * 60, "completed")]
        self.check()
        self.assertEqual((len(self.watch_dispatches()), len(self.copies())), (1, 1))
