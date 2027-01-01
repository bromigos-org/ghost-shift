"""What a business's egress App can read (broker StopPort POST /v1/github/app,
egress.EgressDesk.app_reads; docs/security.md, "What the egress App can
read"): the connections receiver asks, for a signed-in owner of the business
it checked, with the stop bell's token, and the broker answers the
repository names the App can read, the names its status feed lists that it
cannot, and the App's permissions, from GitHub's own answers. Never a token,
a key or an id; its GitHub calls count on the business's cost line. GitHub
is a fake that answers as GitHub's REST API does. No network."""

import io
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import egress  # noqa: E402
import test_broker  # noqa: E402

BELL = "s" * 48
APP_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
LISTING_TOKEN = "ghs_listing" + "z" * 30


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Feeds:
    def __init__(self, repos=("app", "site"), control="example-org/control"):
        self.repos, self.control = (None if repos is None else list(repos)), control

    def document(self, business=None):
        if self.repos is None:
            return json.dumps({"schema": 1, "feeds": []}).encode()
        feed = {"business": business, "control_repo": self.control, "repos": self.repos}
        return json.dumps({"schema": 1, "feeds": [{"business": business, "received_at": "x", "feed": feed}]}).encode()


class FakeGitHub:
    """GET /app/installations/{id} (the App's JWT), POST .../access_tokens
    (the JWT), GET /installation/repositories (the installation token)."""

    def __init__(self, names=("app", "docs")):
        self.calls, self.names, self.permissions = [], list(names), {"contents": "read", "metadata": "read"}
        self.selection = "selected"
        self.installations = [{"id": 555, "account": {"login": "someone-else"}, "repository_selection": "all"},
                              {"id": 987654321, "account": {"login": "example-org"}, "repository_selection": "all"}]
        self.fail = {}
        self.limits = []
        self.pad = ""                    # what else GitHub says of a repository (about 5-7 KB of it)

    def __call__(self, method, url, headers, body, timeout, limit=egress.ANSWER_MAX):
        self.calls.append((method, url, headers.get("Authorization", "")[:12], json.loads(body) if body else None))
        self.limits.append(limit)
        path = url.replace(egress.GITHUB_API, "")
        for prefix, status in self.fail.items():
            if path.startswith(prefix):
                return status, b'{"message":"Not Found"}'
        if method == "GET" and path == "/app/installations/987654321":
            return 200, json.dumps({"id": 987654321, "account": {"login": "example-org"}, "permissions": self.permissions,
                                    "repository_selection": self.selection, "app_slug": "example-lab-reader"}).encode()
        if method == "GET" and path == "/app":
            return 200, json.dumps({"id": 123456, "slug": "example-lab-reader", "name": "Example lab reader",
                                    "owner": {"login": "example-org"}}).encode()
        if method == "GET" and path == "/app/installations?per_page=100":
            return 200, json.dumps(self.installations).encode()
        if method == "POST" and path == "/app/installations/987654321/access_tokens":
            return 201, json.dumps({"token": LISTING_TOKEN, "expires_at": "2027-01-15T09:00:00Z", "permissions": {"metadata": "read"}}).encode()
        if method == "GET" and path.startswith("/installation/repositories?per_page=100&page="):
            page = int(path.rsplit("=", 1)[1])
            chunk = self.names[(page - 1) * 100:page * 100]
            return 200, json.dumps({"total_count": len(self.names), "repositories": [
                dict({"name": n, "full_name": f"example-org/{n}", "owner": {"login": "example-org"}, "private": True},
                     **({"description": self.pad} if self.pad else {})) for n in chunk]}).encode()
        return 404, b'{"message":"Not Found"}'


class Wire:
    """The desk's own egress._github_send with its socket swapped for the
    fake: GitHub's answer is read as the desk reads it, limits and all."""

    def __init__(self, github):
        self.github = github

    def open(self, request, timeout):
        status, raw = self.github(request.get_method(), request.full_url, dict(request.header_items()), request.data, timeout)
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "error", {}, io.BytesIO(raw))
        answer = io.BytesIO(raw)
        answer.status = status
        return answer


class Reads(test_broker.Case):
    def setUp(self):
        super().setUp()
        apps = os.path.join(self.dir.name, "egress-app")
        os.makedirs(os.path.join(apps, "example"))
        self.pem = APP_KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())
        for name, value in (("github_app_id", b"123456"), ("github_app_installation_id", b"987654321"), ("github_app_private_key", self.pem)):
            with open(os.path.join(apps, "example", name), "wb") as handle:
                handle.write(value)
        self.apps = apps
        self.github = FakeGitHub()
        self.broker.egress = egress.EgressDesk(None, "", apps, send=self.github, clock=lambda: self.now)
        self.broker.feeds = Feeds()
        self.token_file = os.path.join(self.dir.name, "stop_bell")
        with open(self.token_file, "w", encoding="ascii") as handle:
            handle.write(BELL + "\n")
        self.port = broker.StopPort(broker=self.broker, token_file=self.token_file)

    def ask(self, business="example", token=BELL, body=None):
        body = json.dumps({"business": business}).encode() if body is None else body
        return self.port.handle("POST", "/v1/github/app", {"authorization": f"Bearer {token}"}, "192.0.2.9", body)

    def test_names_and_permissions_from_githubs_answers_and_what_the_feed_lists_that_it_cannot(self):
        status, answer = self.ask()
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer, {"business": "example", "repositories": ["app", "docs"], "missing": ["site"], "compared": True,
                                  "permissions": {"contents": "read", "metadata": "read"}, "calls": 3, "selection": "selected",
                                  "control": "agents", "control_work": False, "control_readable": False, "to_tick": ["app", "site"]})
        said = json.dumps(answer) + json.dumps(self.lines)
        for secret in (LISTING_TOKEN, "987654321", "123456", self.pem.decode()[40:80]):
            self.assertNotIn(secret, said)
        # The listing's own token: metadata read and nothing more.
        mint = [c for c in self.github.calls if c[0] == "POST"]
        self.assertEqual([c[3] for c in mint], [{"permissions": {"metadata": "read"}}])
        self.assertEqual([c[2] for c in self.github.calls], ["Bearer eyJhb", "Bearer eyJhb", "Bearer ghs_l"], "the JWT, then the token")
        self.assertEqual(self.github.limits, [egress.ANSWER_MAX, egress.ANSWER_MAX, egress.LIST_ANSWER_MAX], "a list's page is read whole")
        # Counted on the business's cost line, as the lead's basis reads are.
        self.assertEqual(self.broker.lead.count_basis("example", 0), 3)
        line = [x for x in self.lines if x.get("event") == "github_app"][-1]
        self.assertEqual((line["decision"], line["repositories"], line["missing"]), ("served", 2, 1))

    def test_every_page_and_a_write_permission_is_said_as_it_is(self):
        self.github.names = [f"r{i:03d}" for i in range(150)]
        self.github.permissions = {"contents": "write", "metadata": "read"}
        self.broker.feeds = Feeds(repos=("r001", "r149"))
        status, answer = self.ask()
        self.assertEqual((status, len(answer["repositories"]), answer["missing"], answer["calls"]), (200, 150, [], 4))
        self.assertEqual(answer["permissions"]["contents"], "write", "the App's own permissions, never prettied")

    def test_all_repositories_and_the_control_repository_are_said(self):
        """For the owners' warnings: GitHub's `repository_selection`, the company's
        project list to tick instead, and whether the control repository is a
        work repository (on that list) and whether the App can read it."""
        self.github.selection = "all"
        self.github.names = ["app", "agents", "site", "old"]
        status, answer = self.ask()
        self.assertEqual((status, answer["selection"], answer["to_tick"]), (200, "all", ["app", "site"]))
        self.assertEqual((answer["control"], answer["control_work"], answer["control_readable"]), ("agents", False, True))
        self.broker.feeds = Feeds(repos=("app", "agents"))
        status, answer = self.ask()
        self.assertEqual((answer["control_work"], answer["control_readable"], answer["to_tick"]), (True, True, ["app", "agents"]))

    def ask_held(self, org="example-org", token=BELL):
        return self.port.handle("POST", "/v1/github/held", {"authorization": f"Bearer {token}"}, "192.0.2.9",
                                json.dumps({"business": "example", "org": org}).encode())

    def test_an_app_made_before_is_found_with_its_installation_on_the_organisation(self):
        os.remove(os.path.join(self.apps, "example", "github_app_installation_id"))
        status, answer = self.ask_held()
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer, {"business": "example", "held": True, "alive": True, "app_id": 123456, "slug": "example-lab-reader",
                                  "name": "Example lab reader", "installation": 987654321, "selection": "all", "installation_held": False,
                                  "calls": 2})
        self.assertEqual([c[1].replace(egress.GITHUB_API, "") for c in self.github.calls], ["/app", "/app/installations?per_page=100"])
        self.assertEqual({c[2] for c in self.github.calls}, {"Bearer eyJhb"}, "the App's own JWT, no token minted")
        self.assertEqual(self.broker.lead.count_basis("example", 0), 2, "counted on the business's cost line")
        # Installed elsewhere only, or nowhere: held, with no installation.
        self.github.installations = [{"id": 555, "account": {"login": "someone-else"}}]
        self.assertEqual(self.ask_held()[1]["installation"], None)
        self.github.installations = [{"id": 987654321, "account": {"login": "example-org"}, "suspended_at": "2026-12-01T00:00:00Z"}]
        self.assertEqual(self.ask_held()[1]["installation"], None, "a suspended installation isn't one")
        # Without the id and key: nothing held, and GitHub isn't asked.
        os.remove(os.path.join(self.apps, "example", "github_app_private_key"))
        before = len(self.github.calls)
        self.assertEqual(self.ask_held(), (200, {"business": "example", "held": False, "calls": 0}))
        self.assertEqual(len(self.github.calls), before)

    def test_the_events_app_is_held_with_its_permissions_and_its_installations(self):
        """`kind: events` (the receiver's `bromigos connect github --events`):
        the events App's files, and what GitHub says the App and its
        installation hold, so an App made before Actions write and Variables
        read were added is asked to grant them."""
        events = os.path.join(self.dir.name, "events-app")
        os.makedirs(os.path.join(events, "example"))
        for name, value in (("github_app_id", b"123456"), ("github_app_private_key", self.pem)):
            with open(os.path.join(events, "example", name), "wb") as handle:
                handle.write(value)
        app = {"id": 123456, "slug": "example-lab-events", "name": "Example lab events", "owner": {"login": "example-org"},
               "permissions": {"actions": "write", "actions_variables": "read", "checks": "read", "metadata": "read"},
               "events": ["workflow_run", "check_suite", "check_run", "Bad Name", 7]}
        plain = self.github

        def github(method, url, headers, body, timeout, **more):
            if url.endswith("/app") and method == "GET":
                plain.calls.append((method, url, headers.get("Authorization", "")[:12], None))
                return 200, json.dumps(app).encode()
            return plain(method, url, headers, body, timeout, **more)
        self.broker.egress.send = github
        self.github.installations = [{"id": 987654321, "account": {"login": "example-org"}, "repository_selection": "selected",
                                      "permissions": {"actions": "read", "checks": "read", "metadata": "read"}}]
        ask = lambda body: self.port.handle("POST", "/v1/github/held", {"authorization": f"Bearer {BELL}"}, "192.0.2.9",  # noqa: E731
                                            json.dumps(body).encode())
        # No events App directory given to this broker: nothing held, GitHub not asked.
        self.assertEqual(ask({"business": "example", "org": "example-org", "kind": "events"}), (200, {"business": "example", "held": False, "calls": 0}))
        self.broker.events_app_dir = events
        status, answer = ask({"business": "example", "org": "example-org", "kind": "events"})
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["slug"], answer["installation"], answer["installation_held"]), ("example-lab-events", 987654321, False))
        self.assertEqual(answer["permissions"], app["permissions"])
        self.assertEqual(answer["installation_permissions"], {"actions": "read", "checks": "read", "metadata": "read"})
        self.assertEqual(answer["events"], ["check_run", "check_suite", "workflow_run"], "its subscribed events, names of a fixed shape only")
        # The egress App's answer is as before: no permissions in it.
        egress = ask({"business": "example", "org": "example-org"})[1]
        self.assertNotIn("permissions", egress)
        self.assertNotIn("events", egress)
        self.assertEqual(ask({"business": "example", "org": "example-org", "kind": "other"})[0], 400)
        self.assertNotIn(self.pem.decode()[40:80], json.dumps(self.lines))

    def test_held_asks_only_with_the_bells_token(self):
        self.assertEqual(self.ask_held(token="x" * 48)[0], 403)
        self.assertEqual(self.ask_held(org="-bad")[0], 400)
        self.assertNotIn(self.pem.decode()[40:80], json.dumps(self.lines))

    def test_gone_is_only_githubs_own_answer(self):
        """A 404 or 401 to the App's correctly signed JWT says the App is gone
        (deleted, or its key no longer the App's): the receiver may retire it."""
        for status in (404, 401):
            self.github.fail = {"/app": status}
            self.assertEqual(self.ask_held(), (200, {"business": "example", "held": True, "alive": False, "gone": f"github_{status}",
                                                     "app_id": 123456, "calls": 1}))
        jwt = self.github.calls[-1][2]
        self.assertEqual(jwt, "Bearer eyJhb", "asked with the App's own signed JWT")

    def test_a_copy_that_cannot_be_read_is_never_gone(self):
        """The lab's copy of the id or key can't be read (a half-synced or cut
        file): GitHub isn't asked, the answer is `checked: false` with the
        reason, never `gone`, and the reason is in the log. Each of the three."""
        from cryptography.hazmat.primitives.asymmetric import ec
        app = os.path.join(self.apps, "example")
        ec_pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                                      serialization.NoEncryption())
        cut = self.pem[:len(self.pem) // 2]
        for files, reason, app_id in (({"github_app_id": b"12x456"}, "app_files", None),
                                      ({"github_app_private_key": ec_pem}, "app_key_not_rsa", 123456),
                                      ({"github_app_private_key": cut}, "app_key", 123456)):
            for name, value in (("github_app_id", b"123456"), ("github_app_private_key", self.pem), *files.items()):
                with open(os.path.join(app, name), "wb") as handle:
                    handle.write(value)
            before = len(self.github.calls)
            status, answer = self.ask_held()
            self.assertEqual((status, answer), (200, {"business": "example", "held": True, "checked": False, "unreadable": reason,
                                                      "app_id": app_id, "calls": 0}), reason)
            self.assertNotIn("gone", answer)
            self.assertEqual(len(self.github.calls), before, "GitHub isn't asked")
            line = [x for x in self.lines if x.get("event") == "github_held"][-1]
            self.assertEqual((line["decision"], line["reason"]), ("served", reason))

    def test_a_failure_to_ask_is_never_gone(self):
        """A timeout or network error, a 5xx, a rate limit (403, 429): nothing is
        known, the answer is 503 and the receiver retires nothing."""
        for status in (500, 502, 503, 403, 429):
            self.github.fail = {"/app": status}
            self.assertEqual(self.ask_held(), (503, {"error": "unavailable", "reason": f"github_{status}"}), status)
        self.github.fail = {}

        def unreachable(*_a):
            raise egress.MintError("github_unreachable")
        self.broker.egress.send = unreachable
        self.assertEqual(self.ask_held(), (503, {"error": "unavailable", "reason": "github_unreachable"}))

    def wire(self):
        """The real sender (egress._github_send) in front of the fake."""
        self.broker.egress.send = egress._github_send
        return mock.patch.object(egress.urllib.request, "build_opener", lambda *handlers: Wire(self.github))

    def test_a_page_of_repositories_over_64_kib_is_read_whole(self):
        """GitHub says 5-7 KB of each repository: a page of 100 is far over
        the 64 KiB an object's answer gets. The page is read whole."""
        self.github.names = [f"r{i:03d}" for i in range(150)]
        self.github.pad = "d" * 6000
        self.broker.feeds = Feeds(repos=("r001", "r149"))
        with self.wire():
            status, answer = self.ask()
        self.assertEqual((status, len(answer["repositories"]), answer["missing"], answer["calls"]), (200, 150, [], 4), answer)
        page = json.dumps({"repositories": [{"name": "r000", "description": self.github.pad}] * 100}).encode()
        self.assertGreater(len(page), egress.ANSWER_MAX, "the fake's page is over 64 KiB")

    def test_an_answer_over_its_limit_says_truncated_and_is_never_parsed(self):
        self.github.names = [f"r{i:03d}" for i in range(150)]
        self.github.pad = "d" * 6000
        with self.wire(), mock.patch.object(egress, "LIST_ANSWER_MAX", 128 * 1024):
            status, answer = self.ask()
        self.assertEqual((status, answer), (503, {"error": "unavailable", "reason": "github_answer"}))
        line = [x for x in self.lines if x.get("event") == "github_app"][-1]
        self.assertEqual((line["decision"], line["reason"], line["check"], line["answer_limit"], line["calls"]),
                         ("unavailable", "github_answer", "github_answer_truncated", 128 * 1024, 3))
        self.assertNotIn(LISTING_TOKEN, json.dumps(self.lines))

    def test_a_list_of_installations_over_64_kib_is_read_whole_and_one_over_its_limit_says_truncated(self):
        others = [{"id": 1000 + i, "account": {"login": f"other-{i}"}, "repository_selection": "all",
                   "permissions": {f"p{j:02d}": "read" for j in range(40)}, "events": ["push"] * 300} for i in range(99)]
        self.github.installations = others + [{"id": 987654321, "account": {"login": "example-org"}, "repository_selection": "selected"}]
        self.assertGreater(len(json.dumps(self.github.installations)), egress.ANSWER_MAX)
        with self.wire():
            status, answer = self.ask_held()
        self.assertEqual((status, answer["installation"], answer["selection"]), (200, 987654321, "selected"), answer)
        with self.wire(), mock.patch.object(egress, "LIST_ANSWER_MAX", 100 * 1024):
            status, answer = self.ask_held()
        self.assertEqual((status, answer), (503, {"error": "unavailable", "reason": "github_answer"}))
        line = [x for x in self.lines if x.get("event") == "github_held"][-1]
        self.assertEqual((line["check"], line["answer_limit"]), ("github_answer_truncated", 100 * 1024))

    def test_an_objects_answer_keeps_its_64_kib_limit(self):
        """Only a list's page gets more: an installation or a token answer
        over 64 KiB says truncated, and the listing is never asked."""
        self.github.permissions = {f"p{j:04d}": "read" for j in range(5000)}
        with self.wire():
            status, answer = self.ask()
        self.assertEqual((status, answer["reason"]), (503, "github_answer"))
        line = [x for x in self.lines if x.get("event") == "github_app"][-1]
        self.assertEqual((line["check"], line["answer_limit"], line["calls"]), ("github_answer_truncated", egress.ANSWER_MAX, 1))

    def test_without_a_feed_it_lists_and_says_it_could_not_compare(self):
        self.broker.feeds = Feeds(repos=None)
        status, answer = self.ask()
        self.assertEqual((status, answer["missing"], answer["compared"]), (200, [], False))

    def test_a_token_answer_that_fails_a_check_names_the_check(self):
        real = self.github.__call__
        bad = "ghs_" + "q" * 30 + "+"

        def send(method, url, headers, body, timeout, **more):
            if method == "POST" and url.endswith("/access_tokens"):
                return 201, json.dumps({"token": bad, "expires_at": "2027-01-15T09:00:00Z"}).encode()
            return real(method, url, headers, body, timeout, **more)
        self.broker.egress.send = send
        status, answer = self.ask()
        self.assertEqual((status, answer["reason"]), (503, "github_answer"))
        line = [x for x in self.lines if x.get("event") == "github_app"][-1]
        self.assertEqual((line["check"], line["token_length"], line["token_outside"]), ("github_answer_token_shape", 35, ["plus"]))
        self.assertNotIn(bad, json.dumps(self.lines))

    def test_without_the_app_or_with_githubs_refusal_it_says_why_and_no_more(self):
        self.github.fail = {"/app/installations/987654321": 404}
        status, answer = self.ask()
        self.assertEqual((status, answer), (503, {"error": "unavailable", "reason": "github_404"}))
        os.remove(os.path.join(self.apps, "example", "github_app_installation_id"))
        status, answer = self.ask()
        self.assertEqual((status, answer), (503, {"error": "unavailable", "reason": "no_app"}))

    def test_only_the_bells_token_and_a_business_of_this_broker(self):
        self.assertEqual(self.ask(token="x" * 48)[0], 403)
        self.assertEqual(self.port.handle("POST", "/v1/github/app", {}, "192.0.2.9", b'{"business":"example"}')[0], 403)
        self.assertEqual(self.ask(business="other")[0], 404)
        self.assertEqual(self.ask(body=b'{"business":"example","more":1}')[0], 400)
        self.assertEqual(self.port.handle("GET", "/v1/github/app", {"authorization": f"Bearer {BELL}"}, "", b"")[0], 405)
        self.assertEqual(self.github.calls, [], "nothing asked of GitHub for a refused request")
        os.remove(self.token_file)
        self.assertEqual(self.ask()[0], 503)


if __name__ == "__main__":
    unittest.main()
