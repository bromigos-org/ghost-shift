"""An admin system that does not answer in time (admin.py): the other company's admin
system at times took more than 15 seconds to answer the first request of a
read (2026-11-30 to 12-02). The broker raised a bare TimeoutError: a 500 to
the job, every query of the read lost, and a log line naming no route.

Now a request with no HTTP answer is an AdminError with a reason code; a
login (the token, the session's `initialize`) gets LOGIN_SECONDS and one more
try after a timeout; a query whose call times out fails alone; the broker's
lines name the reads and the reason, and an unexpected error the route.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin  # noqa: E402
import test_admin  # noqa: E402
from test_admin import MCP_URL, TOKEN_URL  # noqa: E402


class Base(test_admin.Admin):
    """test_admin.Admin's stand-in admin system, without its tests (they run there)."""
    locals().update({name: None for name in dir(test_admin.Admin) if name.startswith("test_")})


def setUpModule():
    test_admin.setUpModule()


class Send(unittest.TestCase):
    """`_send` turns "no HTTP answer" into an AdminError with a reason code."""

    def opener(self, error):
        class Opener:
            def open(self, _request, timeout):
                raise error
        return Opener()

    def test_no_answer_is_a_reason_never_a_bare_exception(self):
        for error, reason in ((TimeoutError("timed out"), "timeout"), (urllib.error.URLError(TimeoutError()), "timeout"),
                              (urllib.error.URLError("Name or service not known"), "unreachable"), (ConnectionResetError(), "connection_failed")):
            with self.subTest(error=type(error).__name__), unittest.mock.patch.object(admin.urllib.request, "build_opener", lambda *_a: self.opener(error)):
                with self.assertRaises(admin.AdminError) as caught:
                    admin._send("POST", TOKEN_URL, {}, b"", 15)
                self.assertEqual(caught.exception.reason, reason)


class Reads(Base):
    def slow(self, step, times=1, tool=None):
        """The stand-in admin system times out on `step` (`token`, `initialize`, a tool's call) `times` times."""
        real, left, seen = self.fake, {"n": times}, []

        def send(method, url, headers, body, timeout):
            sent = json.loads(body) if url == MCP_URL and body else {}
            what = "token" if url == TOKEN_URL else sent.get("method")
            if what == "tools/call":
                what = sent["params"]["name"]
            seen.append((what, timeout))
            if what == (tool or step) and left["n"] > 0:
                left["n"] -= 1
                raise admin.AdminError("timeout")
            return real(method, url, headers, body, timeout)
        self.broker.admin.send = send
        return seen

    def line(self):
        return next(l for l in reversed(self.lines) if l.get("event") == "admin_read")

    def test_a_slow_login_is_given_its_time_and_one_more_try(self):
        for step in ("token", "initialize"):
            with self.subTest(step=step):
                self.broker.admin._tokens.clear()
                seen = self.slow(step)
                status, answer = self.answer()
                self.assertEqual(status, 200, self.lines[-1])
                self.assertEqual({r["status"] for r in answer["results"].values()}, {"ok"})
                self.assertEqual([t for what, t in seen if what == step], [admin.LOGIN_SECONDS] * 2, "asked twice, each with LOGIN_SECONDS")
                self.assertGreater(admin.LOGIN_SECONDS, 15)

    def test_a_login_that_never_answers_names_its_step_and_the_reads(self):
        self.broker.admin._tokens.clear()
        self.slow("initialize", times=2)
        status, answer = self.answer(body=b'{"schema": 1, "queries": ["comment_trends", "dm_rules"]}')
        self.assertEqual((status, answer["reason"]), (502, "initialize_timeout"), "a 502 with its reason, never a 500")
        line = self.line()
        self.assertEqual((line["decision"], line["reason"]), ("failed", "initialize_timeout"))
        self.assertEqual(line["queries"], {"comment_trends": {"status": "failed", "why": "initialize_timeout"},
                                           "dm_rules": {"status": "failed", "why": "initialize_timeout"}})
        self.assertFalse([l for l in self.lines if l.get("event") == "error"], "no bare error line")

    def test_a_slow_call_fails_its_own_query_only(self):
        self.slow("", tool="list_dm_rules", times=1)
        status, answer = self.answer()
        self.assertEqual(status, 200)
        self.assertEqual(answer["results"]["comment_trends"]["status"], "ok")
        self.assertEqual(answer["results"]["dm_rules"], {"status": "failed", "why": "timeout"})
        self.assertEqual(self.line()["queries"]["dm_rules"]["why"], "timeout")

    def test_any_surprise_in_one_query_fails_that_query(self):
        real = self.broker.admin._call

        def call(site, query, *args, **kwargs):
            if query.name == "dm_rules":
                raise ValueError("a surprise")
            return real(site, query, *args, **kwargs)
        self.broker.admin._call = call
        status, answer = self.answer()
        self.assertEqual(status, 200)
        self.assertEqual(answer["results"]["dm_rules"], {"status": "failed", "why": "error_ValueError"})
        self.assertEqual(answer["results"]["comment_trends"]["status"], "ok")


class Unnamed(unittest.TestCase):
    """`shape.unnamed: drop`, per query: a field the admin system adds later
    is taken out and its path reported; the default still refuses."""

    def query(self, unnamed):
        cfg = {"businesses": {"example": dict(test_admin.CONFIG["businesses"]["example"])}}
        cfg["businesses"]["example"]["queries"] = [dict(test_admin.CONFIG["businesses"]["example"]["queries"][0])]
        if unnamed:
            cfg["businesses"]["example"]["queries"][0]["shape"] = dict(cfg["businesses"]["example"]["queries"][0]["shape"], unnamed=unnamed)
        return admin.parse_admin_config(json.dumps(cfg), {"example"})["example"].queries[0]

    def test_drop_or_refuse(self):
        answer = {"days": [{"date": "2026-11-28", "comments": 4, "reasonCode": "ga_quota"}]}
        dropped = []
        self.assertEqual(admin.check_shape(json.loads(json.dumps(answer)), self.query(""), dropped=None), "$.days[0].reasonCode: a field the shape does not name")
        held = json.loads(json.dumps(answer))
        self.assertEqual(admin.check_shape(held, self.query("drop"), dropped=dropped), "")
        self.assertEqual((held, dropped), ({"days": [{"date": "2026-11-28", "comments": 4}]}, ["$.days[0].reasonCode"]))
        self.assertEqual(self.query("").unnamed, "refuse")
        with self.assertRaises(admin.AdminConfigError):
            self.query("keep")


class ErrorLine(unittest.TestCase):
    def test_an_unexpected_error_names_its_route_never_its_query_string(self):
        import broker as broker_mod
        with open(broker_mod.__file__, encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('event="error", reason=type(error).__name__, method=str(method)[:8],', source)
        self.assertIn('route = target.split("?", 1)[0][:80]', source)


if __name__ == "__main__":
    unittest.main()
