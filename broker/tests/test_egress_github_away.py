"""A GitHub that hangs, fails or comes back while a run's grant is resolved
(broker/egress.py `start_token`, `wait_token`; docs/security.md, "The egress
grant"). The lane's proxy gives a resolve 5 seconds. Until 2026-12-22 the
broker waited up to 10 for GitHub first, so a GitHub that hung cost the run
everything its grant carries, its held model key included.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import http.server
import json
import os
import socket
import sys
import threading
import time
import unittest
from email.utils import formatdate
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import egress  # noqa: E402
import test_broker  # noqa: E402
import test_egress  # noqa: E402
from test_egress import BUSINESSES, EGRESS, FakeGitHub  # noqa: E402

PROXY_PATIENCE = 5.0        # lab-infra helm/egress-proxy/files/addon.py RESOLVE_TIMEOUT


def setUpModule():
    test_egress.setUpModule()


class Held:
    """A GitHub whose answer waits until the test lets it go."""

    def __init__(self):
        self.go, self.asked, self.github = threading.Event(), threading.Semaphore(0), FakeGitHub()

    def __call__(self, *args):
        self.asked.release()
        if not self.go.wait(20):
            raise egress.MintError("github_unreachable")
        return self.github(*args)


class Away(test_egress.EgressCase):
    def setUp(self):
        super().setUp()
        held = {"example": {"purposes": ["author"], "held": {"token": "api.anthropic.com"}}}
        self.broker.egress.config = egress.parse_egress_config(json.dumps({**EGRESS, "businesses": held}), BUSINESSES)

    def run_grant(self, run_id="777001"):
        return self.grant(run_id=run_id, repository="example-org/app", issue=4)["egress"]["grant"]

    def waits(self, wait):
        """A resolve waits for a mint so, in this test."""
        patched = patch.object(egress._Mint, "wait", wait)
        patched.start()
        self.addCleanup(patched.stop)

    def whole_but_for_github(self, answer, why):
        self.assertNotIn("github_token", answer)
        self.assertNotIn("token_expires_at", answer)
        self.assertEqual(answer["missing"], {"github_token": why})
        self.assertEqual((answer["run"], answer["repository"], answer["branches"]), ("777001", "example-org/app", ["agent/issue-4"]))
        self.assertEqual([(c["field"], c["value"]) for c in answer["credentials"]], [("token", test_broker.ACCOUNT_ONE)], "the model key itself")

    def test_a_github_that_takes_the_call_and_never_answers_costs_the_github_token_alone(self):
        with socket.create_server(("127.0.0.1", 0)) as silent, patch.object(egress, "GITHUB_API", f"http://127.0.0.1:{silent.getsockname()[1]}"), \
                patch.object(egress, "MINT_SECONDS", 6.0):
            self.broker.egress.send = egress._github_send
            grant, began = self.run_grant(), time.monotonic()
            status, answer = self.resolve(grant)
            self.assertLess(time.monotonic() - began, PROXY_PATIENCE - 1)
            self.assertEqual(status, 200)
            self.whole_but_for_github(answer, "github_slow")
            self.assertEqual((self.egress_line()["reason"], self.egress_line()["token"]), ("github_slow", False))
            # The next one doesn't wait for the same mint again.
            began = time.monotonic()
            self.whole_but_for_github(self.resolve(grant)[1], "github_slow")
            self.assertLess(time.monotonic() - began, 1)
            self.assertTrue(self.broker.egress.grants.find(grant, self.now).minting.done.wait(10))

    def test_what_github_says_late_is_there_for_the_next_resolve_and_was_asked_for_once(self):
        github = self.broker.egress.send = Held()
        grant = self.run_grant()
        with patch.object(egress, "GITHUB_WAIT_SECONDS", 0.05):
            self.whole_but_for_github(self.resolve(grant)[1], "github_slow")
            self.whole_but_for_github(self.resolve(grant)[1], "github_slow")
        github.go.set()
        # It ends with nobody waiting for it: what it brought is kept all the same.
        self.assertTrue(self.broker.egress.grants.find(grant, self.now).minting.done.wait(5))
        answer = self.resolve(grant)[1]
        self.assertTrue(answer["github_token"].startswith("ghs_minted"))
        self.assertNotIn("missing", answer)
        self.assertEqual(len(github.github.calls), 1)

    def test_resolves_at_once_share_one_mint(self):
        github = self.broker.egress.send = Held()
        grant, answers, waiting, real = self.run_grant(), [], threading.Semaphore(0), egress._Mint.wait

        def wait(mint):
            if not github.go.is_set():
                self.assertFalse(mint.done.is_set(), "every one of the four finds the mint still under way")
                waiting.release()
            return real(mint)
        self.waits(wait)
        threads = [threading.Thread(target=lambda: answers.append(self.resolve(grant)[1])) for _ in range(4)]
        for thread in threads:
            thread.start()
        for _ in threads:
            self.assertTrue(waiting.acquire(timeout=5))
        github.go.set()
        for thread in threads:
            thread.join(10)
        self.assertEqual({a.get("github_token") for a in answers}, {answers[0]["github_token"]})
        self.assertEqual((len(answers), len(github.github.calls)), (4, 1))

    def test_a_github_that_fails_is_asked_again_but_not_at_once(self):
        grant = self.run_grant()
        self.github.status = 503
        self.whole_but_for_github(self.resolve(grant)[1], "github_503")
        self.now += egress.GITHUB_RETRY_SECONDS - 1
        self.whole_but_for_github(self.resolve(grant)[1], "github_503")
        self.assertEqual(len(self.github.calls), 1)
        self.github.status = 201
        self.now += 1
        self.assertIn("github_token", self.resolve(grant)[1])
        self.assertEqual(len(self.github.calls), 2)

    def test_the_earlier_token_serves_while_github_is_away_and_not_once_it_refuses_or_ends(self):
        grant = self.run_grant()
        first = self.resolve(grant)[1]
        held = self.broker.egress.grants.find(grant, self.now)
        held.expires_at = first["token_expires_at"] + 3600.0
        self.now = first["token_expires_at"] - egress.TOKEN_MARGIN

        def away(*_args):
            raise egress.MintError("github_unreachable")
        self.broker.egress.send = away
        answer = self.resolve(grant)[1]
        self.assertEqual((answer["github_token"], answer["token_expires_at"]), (first["github_token"], first["token_expires_at"]))
        self.assertNotIn("missing", answer)
        self.assertEqual((self.egress_line()["reason"], self.egress_line()["github"]), ("kept", "github_unreachable"))
        # Its last two minutes are not handed out: the proxy keeps an answer for one.
        self.now = first["token_expires_at"] - egress.TOKEN_LAST_USE
        self.whole_but_for_github(self.resolve(grant)[1], "github_unreachable")

    def test_the_earlier_token_is_not_kept_in_use_once_the_app_is_taken_away(self):
        grant = self.run_grant()
        first = self.resolve(grant)[1]
        self.broker.egress.grants.find(grant, self.now).expires_at = first["token_expires_at"] + 3600.0
        self.now = first["token_expires_at"] - egress.TOKEN_MARGIN
        self.github.status = 503
        self.assertEqual(self.resolve(grant)[1]["github_token"], first["github_token"])
        os.unlink(os.path.join(self.broker.egress.app_dir, "example", egress.APP_FILES[0]))
        answer = self.resolve(grant)[1]         # in the pause: GitHub is not asked again yet
        self.assertNotIn("github_token", answer)
        self.assertEqual(self.egress_line()["reason"], "no_app")

    def test_a_token_github_refused_never_comes_back(self):
        grant = self.run_grant()
        first = self.resolve(grant)[1]
        self.broker.egress.grants.find(grant, self.now).expires_at = first["token_expires_at"] + 3600.0
        self.now = first["token_expires_at"] - egress.TOKEN_MARGIN
        self.github.status = 401            # GitHub answers, and the App is not let in any more
        self.whole_but_for_github(self.resolve(grant)[1], "github_401")

        def away(*_args):
            raise egress.MintError("github_unreachable")
        self.broker.egress.send = away
        self.now += egress.GITHUB_RETRY_SECONDS
        self.assertGreater(first["token_expires_at"] - self.now, egress.TOKEN_LAST_USE, "the old token would still be good")
        self.whole_but_for_github(self.resolve(grant)[1], "github_unreachable")

    def test_a_late_refusal_nobody_waited_for_ends_the_earlier_token_too(self):
        grant = self.run_grant()
        first = self.resolve(grant)[1]
        held = self.broker.egress.grants.find(grant, self.now)
        held.expires_at = first["token_expires_at"] + 3600.0
        self.now = first["token_expires_at"] - egress.TOKEN_MARGIN
        github = self.broker.egress.send = Held()
        github.github.status = 401
        with patch.object(egress, "GITHUB_WAIT_SECONDS", 0.05):
            self.assertEqual(self.resolve(grant)[1]["github_token"], first["github_token"], "GitHub has said nothing yet")
            github.go.set()
            self.assertTrue(held.minting.done.wait(5))
            self.broker.egress.send = Held()        # and from here on it hangs
            self.now += egress.GITHUB_RETRY_SECONDS
            self.whole_but_for_github(self.resolve(grant)[1], "github_slow")
            self.broker.egress.send.go.set()

    def refusing(self, status):
        """A GitHub that sends `status` and then nothing of the text it promised."""
        server, conns = socket.create_server(("127.0.0.1", 0)), []

        def refuse():
            conn = server.accept()[0]
            conns.append(conn)
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 %d No\r\nContent-Length: 500\r\n\r\n" % status)
        threading.Thread(target=refuse, daemon=True).start()
        self.addCleanup(lambda: [c.close() for c in (*conns, server)])
        return f"http://127.0.0.1:{server.getsockname()[1]}"

    def test_a_refusal_counts_at_once_though_its_text_never_comes(self):
        for status in (401, 403, 404, 422):
            with self.subTest(status=status):
                self.broker.egress.send = self.github
                grant = self.run_grant(f"777{status}")
                first = self.resolve(grant)[1]
                self.broker.egress.grants.find(grant, self.now).expires_at = first["token_expires_at"] + 3600.0
                was, self.now = self.now, first["token_expires_at"] - egress.TOKEN_MARGIN
                self.broker.egress.send = egress._github_send
                with patch.object(egress, "GITHUB_API", self.refusing(status)):
                    began, answer = time.monotonic(), self.resolve(grant)[1]
                self.assertLess(time.monotonic() - began, 2)
                self.assertNotIn("github_token", answer, "not the earlier one either")
                self.assertEqual(answer["missing"], {"github_token": f"github_{status}"})
                self.now = was
        self.assertEqual(egress._github_send("GET", self.refusing(500), {}, None, 0.3), (500, b""))

    def test_a_refusal_while_the_forge_is_waited_for_counts(self):
        grant = self.run_grant()
        first = self.resolve(grant)[1]
        held = self.broker.egress.grants.find(grant, self.now)
        held.expires_at = first["token_expires_at"] + 3600.0
        self.now = first["token_expires_at"] - egress.TOKEN_MARGIN
        github = self.broker.egress.send = Held()
        github.github.status = 401
        forge = egress._Mint(self.now)

        def waits():                        # the forge's wait outlasts GitHub's, and the refusal comes in it
            github.go.set()
            self.assertTrue(held.minting.done.wait(5))
        forge.wait = waits
        self.broker.egress.start_forge = lambda *_args: forge
        with patch.object(egress, "GITHUB_WAIT_SECONDS", 0.05):
            answer = self.resolve(grant)[1]
        self.assertNotIn("github_token", answer)
        self.assertEqual(answer["missing"], {"github_token": "github_401"})

    def test_a_grant_that_ends_while_github_is_asked_gives_nothing(self):
        github, real = Held(), egress._Mint.wait
        self.broker.egress.send = github
        grant = self.run_grant()
        ends = self.broker.egress.grants.find(grant, self.now).expires_at

        def ends_meanwhile(mint):
            self.now = ends
            github.go.set()
            return real(mint)
        self.waits(ends_meanwhile)
        self.assertEqual(self.resolve(grant), egress.FORBIDDEN)

    def test_the_pause_after_a_failure_counts_from_its_end(self):
        github = self.broker.egress.send = Held()
        github.github.status = 503
        grant = self.run_grant()
        with patch.object(egress, "GITHUB_WAIT_SECONDS", 0.05):
            self.resolve(grant)
            self.now += 40                      # GitHub took that long to fail
            github.go.set()
            self.assertTrue(self.broker.egress.grants.find(grant, self.now).minting.done.wait(5))
            self.now += egress.GITHUB_RETRY_SECONDS - 1
            self.resolve(grant)
            self.assertEqual(len(github.github.calls), 1)
            self.now += 1
            self.broker.egress.grants.find(grant, self.now)
            self.resolve(grant)
            self.assertTrue(self.broker.egress.grants.find(grant, self.now).minting.done.wait(5))
        self.assertEqual(len(github.github.calls), 2)

    LIMITS = ((429, {}, 60), (429, {"Retry-After": "90"}, 90), (403, {"Retry-After": "120"}, 120),
              (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "+300"}, 300), (429, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "-5"}, 15),
              (429, {"Retry-After": "999999"}, 3600), (429, {"Retry-After": "soon"}, 60), (403, {"Retry-After": "date"}, 200), (403, {"X-RateLimit-Remaining": "0"}, 60))
    REFUSALS = ((401, {}), (403, {}), (404, {}), (403, {"X-RateLimit-Remaining": "4999", "X-RateLimit-Reset": "+300"}), (401, {"Retry-After": "60"}))

    @staticmethod
    def dated(headers):
        """`+300` as GitHub writes it: that long from now, in seconds since 1970."""
        return {k: str(int(time.time()) + int(v)) if v[0] in "+-" else formatdate(time.time() + 200, usegmt=True) if v == "date" else v for k, v in headers.items()}

    def limiting(self, status, headers):
        """A real server that answers so; a list of the requests it got."""
        got = []

        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.do_POST()

            def do_POST(self):
                got.append(self.path)
                self.rfile.read(int(self.headers["Content-Length"] or 0))
                self.send_response(status)
                for name, value in {**headers, "Content-Length": "0"}.items():
                    self.send_header(name, value)
                self.end_headers()

            def log_message(self, *_args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}", got

    def test_a_rate_limit_ends_no_token_and_is_waited_out_as_long_as_it_says(self):
        for n, (status, headers, wait) in enumerate(self.LIMITS):
            with self.subTest(status=status, headers=headers):
                self.setUp()
                grant, new = self.run_grant(f"77800{n}"), self.grant(run_id=f"77900{n}", repository="example-org/app", issue=5)["egress"]["grant"]
                first = self.resolve(grant)[1]
                for value in (grant, new):
                    self.broker.egress.grants.find(value, self.now).expires_at = first["token_expires_at"] + 9000.0
                self.now = first["token_expires_at"] - egress.TOKEN_MARGIN
                said = int(time.time()) + wait      # a header names a whole second
                url, got = self.limiting(status, self.dated(headers))
                self.broker.egress.send = egress._github_send
                with patch.object(egress, "GITHUB_API", url):
                    self.assertEqual(self.resolve(grant)[1]["github_token"], first["github_token"], "it works still")
                    line = self.egress_line()
                    self.assertEqual((line["reason"], line["github"], line["status"]), ("kept", "github_limited", status))
                    self.assertGreaterEqual(line["wait"], said - time.time(), "never sooner than it said")
                    self.assertLessEqual(line["wait"], wait + 1)
                    # The App's limit: no other run of the business asks either.
                    self.assertEqual(self.resolve(new)[1]["missing"], {"github_token": "github_limited"})
                    self.assertEqual(self.broker.egress.app_reads("example", self.now)[:2], (None, "github_limited"))
                    self.now += line["wait"] - 1
                    self.resolve(grant)
                    self.resolve(new)
                    self.assertEqual(len(got), 1, "not before it said")
                    self.now += 1
                    self.resolve(new)
                    self.assertEqual(len(got), 2, "and then at once")

    def test_a_limit_met_by_the_apps_listing_pauses_the_runs_too(self):
        url, got = self.limiting(429, {"Retry-After": "90"})
        self.broker.egress.send = egress._github_send
        with patch.object(egress, "GITHUB_API", url):
            self.assertEqual(self.broker.egress.app_reads("example", self.now)[:2], (None, "github_limited"))
            self.assertEqual(self.resolve(self.run_grant())[1]["missing"], {"github_token": "github_limited"})
        self.assertEqual(len(got), 1)

    def test_of_two_limits_at_once_the_longer_holds(self):
        both, longer_told = threading.Barrier(2), threading.Event()

        def limited(_method, url, *_args):
            first = both.wait(5) == 0           # both asked before either was told
            if not first:
                longer_told.wait(5)
            raise egress.MintError("github_limited", "github_limited", status=429, wait=300 if first else 20)
        self.broker.egress.send = limited
        values = [self.run_grant(f"77800{n}") for n in (1, 2)]
        threads = [threading.Thread(target=self.resolve, args=(value,)) for value in values]
        for thread in threads:
            thread.start()
        for _ in range(100):
            if self.broker.egress.limited:
                break
            time.sleep(0.02)
        longer_told.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(self.broker.egress.limited, {"example": self.now + 300})

    def test_a_refusal_is_no_rate_limit(self):
        for n, (status, headers) in enumerate(self.REFUSALS):
            with self.subTest(status=status, headers=headers):
                self.setUp()
                grant = self.run_grant(f"77800{n}")
                first = self.resolve(grant)[1]
                self.broker.egress.grants.find(grant, self.now).expires_at = first["token_expires_at"] + 3600.0
                self.now = first["token_expires_at"] - egress.TOKEN_MARGIN
                self.broker.egress.send = egress._github_send
                with patch.object(egress, "GITHUB_API", self.limiting(status, self.dated(headers))[0]):
                    answer = self.resolve(grant)[1]
                self.assertNotIn("github_token", answer)
                self.assertEqual(answer["missing"], {"github_token": f"github_{status}"})
                self.assertEqual(self.broker.egress.limited, {})

    def test_a_token_with_no_time_left_is_never_handed_out(self):
        self.github.raw = json.dumps({"token": "ghs_" + "s" * 36, "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now + 60)),
                                      "account": {"login": "example-org"}}).encode()
        self.assertNotIn("github_token", self.resolve(self.run_grant())[1])

    def test_a_repository_held_back_while_github_was_asked_gets_no_token(self):
        github, real = Held(), egress._Mint.wait
        self.broker.egress.send = github
        grant = self.run_grant()

        def held_back_meanwhile(mint):
            if not github.go.is_set():
                self.assertFalse(mint.done.is_set())
                self.broker.egress.held_back = lambda business, repository: True
                github.go.set()
            return real(mint)
        self.waits(held_back_meanwhile)
        answer = self.resolve(grant)[1]
        self.assertTrue(self.broker.egress.grants.find(grant, self.now).minting.answer[0], "GitHub gave one")
        self.assertNotIn("github_token", answer)
        self.assertNotIn("missing", answer)
        self.assertEqual(self.egress_line()["reason"], "control_repository")

    def test_a_mint_that_was_given_up_on_changes_nothing_when_it_ends(self):
        github = self.broker.egress.send = Held()
        grant = self.run_grant()
        held = self.broker.egress.grants.find(grant, self.now)
        with patch.object(egress, "GITHUB_WAIT_SECONDS", 0.05), patch.object(egress, "MINT_STUCK_SECONDS", 0):
            self.resolve(grant)
            old = held.minting
            # The old one has made its call, and waits in it. Before that it would make it to the GitHub below, and end well.
            self.assertTrue(github.asked.acquire(timeout=15))
            self.broker.egress.send = self.github
            self.broker.egress.wait_token, real = (lambda g, m: (m and m.done.wait(5), real(g, m))[1]), self.broker.egress.wait_token
            token = self.resolve(grant)[1]["github_token"]
        self.assertIsNot(held.minting, old)
        github.github.calls.extend([None] * 7)          # so that its token is another one
        github.go.set()
        self.assertTrue(old.done.wait(5))
        self.assertTrue(old.answer[0] and old.answer[0] != token)
        self.assertEqual(real(held, old)[0], token)
        self.assertEqual(self.resolve(grant)[1]["github_token"], token)

    def test_there_is_an_end_to_how_many_are_under_way(self):
        with patch.object(egress, "_MINTS", threading.BoundedSemaphore(1)), patch.object(egress, "GITHUB_WAIT_SECONDS", 0.05):
            github = self.broker.egress.send = Held()
            first = self.run_grant()
            self.whole_but_for_github(self.resolve(first)[1], "github_slow")
            second = self.resolve(self.grant(run_id="777002", repository="example-org/app", issue=5)["egress"]["grant"])[1]
            self.assertEqual(second["missing"], {"github_token": "github_busy"})
            github.go.set()
            self.assertTrue(self.broker.egress.grants.find(first, self.now).minting.done.wait(5))

    def test_a_run_with_nothing_to_ask_github_for_is_missing_nothing(self):
        answer = self.resolve(self.grant(run_id="777009")["egress"]["grant"])[1]
        self.assertNotIn("missing", answer)
        self.assertEqual(self.egress_line()["reason"], "no_repository")


if __name__ == "__main__":
    unittest.main()
