import json
import threading
import unittest
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import fake_github as fx
from agentlib import effectivescope, runtime
from agentlib.github import GitHub, GitHubError


def page(nodes=(), more=False, cursor=None):
    return {"data": {"repository": {"issues": {"nodes": list(nodes),
            "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}}


def node(number=90):
    return {"number": number, "title": runtime.ledger_title("Unstick", fx.NOW), "state": "OPEN",
            "author": {"__typename": "Bot", "login": "github-actions"}}


class Discovery(unittest.TestCase):
    def setUp(self):
        self.pages = [(200, page())]
        self.listed = []
        self.calls = []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status, data):
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?")[0]
                fixture.calls.append(("GET", path))
                if path.endswith("/comments"):
                    self.reply(200, [{"id": int(path.split("/")[-2]), "body": "preserved"}])
                else:
                    self.reply(200, fixture.listed)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fixture.calls.append(("POST", body))
                self.reply(*fixture.pages.pop(0))

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.gh = GitHub("local-fixture", api=f"http://127.0.0.1:{self.server.server_port}")

    def read(self, strict=True):
        return runtime.ledger_comments(self.gh, fx.cfg(), "Unstick", fx.NOW, direct=True, strict=strict)

    def test_transport_and_graphql_errors_are_not_empty_authoritative_ledgers(self):
        for response in ((403, {"message": "unavailable"}), (200, {"errors": [{"message": "unavailable"}]})):
            with self.subTest(response=response):
                self.pages = [response]
                with self.assertRaises(GitHubError):
                    self.read()
                self.assertFalse(getattr(self.gh, "_state_issues_read", False))

    def test_optional_failure_does_not_poison_later_strict_recovery(self):
        self.pages = [(403, {"message": "unavailable"}), (200, page([node()]))]
        self.assertEqual(self.read(strict=False), [])
        self.assertEqual([row["id"] for row in self.read()], [90])
        self.assertEqual(len([call for call in self.calls if call[0] == "POST"]), 2)

    def test_successful_empty_discovery_does_not_hide_later_shard(self):
        self.pages = [(200, page()), (200, page([node()]))]
        self.assertEqual(self.read(), [])
        self.assertEqual([row["id"] for row in self.read()], [90])

    def test_strict_pagination_merges_every_shard_with_rest(self):
        self.listed = [{"number": 1, "title": runtime.ledger_title("Unstick", fx.NOW),
                        "user": {"login": "github-actions[bot]"}, "comments": 2500}]
        self.pages = [(200, page([node(n) for n in range(90, 190)], True, "next")), (200, page([node(190)]))]
        self.assertEqual([row["id"] for row in self.read()], [1, *range(90, 191)])
        requests = [body for method, body in self.calls if method == "POST"]
        self.assertEqual([body["variables"].get("cursor") for body in requests], [None, "next"])

    def test_malformed_or_incomplete_discovery_never_returns_partial_lines(self):
        broken = [page([node()], True, None), page([node()], "false"), page([dict(node(), number=True)]),
                  page([dict(node(), author="bad")]), {"data": {"repository": {"issues": {"nodes": []}}}},
                  {"data": {"repository": {"issues": {"nodes": None, "pageInfo": {"hasNextPage": False}}}}}]
        for body in broken:
            with self.subTest(body=body):
                self.pages = [(200, body)]
                with self.assertRaises(GitHubError):
                    self.read()
                self.assertFalse(any(method == "GET" and path.endswith("/comments") for method, path in self.calls))

    def test_failed_or_repeated_page_cursor_discards_prior_pages(self):
        for second in ((403, {"message": "unavailable"}), (200, page([node(91)], True, "same"))):
            with self.subTest(second=second):
                self.pages = [(200, page([node()], True, "same")), second]
                with self.assertRaises(GitHubError):
                    self.read()
                self.assertFalse(any(method == "GET" and path.endswith("/comments") for method, path in self.calls))

    def test_pagination_exhaustion_holds_instead_of_returning_first_fifty_pages(self):
        self.pages = [(200, page([node(90 + i)], True, str(i))) for i in range(50)]
        with self.assertRaises(GitHubError):
            self.read()
        self.assertEqual(len([call for call in self.calls if call[0] == "POST"]), 50)

    def test_optional_discovery_still_accepts_its_original_first_page_shape(self):
        self.pages = [(200, {"data": {"repository": {"issues": {"nodes": [node()]}}}})]
        self.assertEqual([row["id"] for row in self.read(strict=False)], [90])
        request, = [body for method, body in self.calls if method == "POST"]
        self.assertNotIn("cursor", request["variables"])

    def test_missing_discovery_method_is_typed_unavailable_only_when_strict(self):
        missing = SimpleNamespace(issues=lambda *args, **kwargs: [])
        self.assertEqual(runtime.ledger_comments(missing, fx.cfg(), "Unstick", fx.NOW), [])
        with self.assertRaises(GitHubError):
            runtime.ledger_comments(missing, fx.cfg(), "Unstick", fx.NOW, strict=True)

    def test_canonical_scope_reads_require_discovery(self):
        inputs = {"repo": "app", "issue": 7, "epoch": fx.EPOCH, "task_hash": "a" * 32}
        reads = (lambda: effectivescope.has_narrowing(self.gh, fx.cfg(), "app", 7),
                 lambda: effectivescope.published(self.gh, fx.cfg(), inputs, fx.SHA),
                 lambda: effectivescope.held(self.gh, fx.cfg(), inputs))
        for read in reads:
            with self.subTest(read=read):
                self.pages = [(403, {"message": "unavailable"})]
                with self.assertRaises(GitHubError):
                    read()
