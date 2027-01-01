"""scripts/feed_mirror.py: the tick's step that leaves a copy of the status
feed with the account broker in the lab.

The broker is a stand-in HTTP server on 127.0.0.1; GitHub's identity-token
endpoint is a stand-in function, as in test_account_token.py. The feed is a
file, as the status step leaves it (tests/test_status.py has that side). The
broker's own side (who may leave a feed, and who may read it) is tested in
broker/tests."""

import contextlib
import io
import json
import os
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import fake_github as fx

import feed_mirror
from agentlib import brokerclient, config, feed, runtime

IDENTITY = "aGVhZGVy.Y2xhaW1z.c2lnbmF0dXJl"
REQUEST_TOKEN = "runner-request-token"
REQUEST_URL = "https://runner.example.invalid/idtoken?api-version=2.0"
CONTROL_TOKEN = "the-workflows-own-token"   # in the job's other steps; this one is never given it
# Text other people wrote, with every character the feed escapes in the issue.
TITLE = "Fix <the> `thing` & tell @everyone é"
FEED = {"schema": 1, "generated_at": "2026-11-27T20:00:00Z", "business": "Acme", "control_repo": "acme/control",
        "working": [{"repo": "app", "issue": 7, "title": TITLE}], "warnings": []}


class Broker:
    """A stand-in for the account broker: answers what the test queued."""

    def __init__(self, case):
        self.answers = []
        self.seen = []
        # What its /healthz says (None: no /healthz, as the stand-in had none before ticket 1243).
        self.health = None
        self.health_asked = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.health_asked += 1
                if self.path != "/healthz" or outer.health is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                body = json.dumps(outer.health).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                outer.seen.append({"path": self.path, "authorization": self.headers.get("Authorization"), "type": self.headers.get("Content-Type"),
                                   "body": self.rfile.read(length)})
                status, body, extra = outer.answers.pop(0) if outer.answers else (200, b'{"status":"stored"}', {})
                self.send_response(status)
                for key, value in extra.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def queue(self, status, body=None, **headers):
        self.answers.append((status, json.dumps(body).encode() if isinstance(body, (dict, list)) else (body or b""), headers))


class Step(unittest.TestCase):
    """The step, as tick.yml runs it."""

    def setUp(self):
        self.broker = Broker(self)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.file = os.path.join(self.dir.name, "feed.json")
        self.identity_answer = (200, {"value": IDENTITY})
        self.identity_asked = []

    def left(self, document):
        """The status step left this in the file (text, or a document)."""
        with open(self.file, "wb") as handle:
            handle.write(document if isinstance(document, bytes) else json.dumps(document, separators=(",", ":")).encode("ascii"))

    def run_step(self, source="broker", cfg=None, arguments=None, **changes):
        cfg = cfg or config.parse(fx.BUSINESS + f"\naccounts:\n  source: {source}\n")
        variables = {"AGENT_BROKER_URL": self.broker.url, "AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}",
                     "GITHUB_EVENT_NAME": "schedule", "ACTIONS_ID_TOKEN_REQUEST_URL": REQUEST_URL, "ACTIONS_ID_TOKEN_REQUEST_TOKEN": REQUEST_TOKEN}
        variables.update(changes)
        real = brokerclient.answer

        def answer(request, **more):
            if request.full_url.startswith("https://runner.example.invalid/"):
                self.identity_asked.append(request)
                if isinstance(self.identity_answer, Exception):
                    raise self.identity_answer
                return self.identity_answer
            return real(request, **more)

        load = cfg if callable(cfg) else (lambda *args, **kwargs: cfg)
        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), mock.patch.object(brokerclient, "answer", answer), mock.patch.object(feed_mirror.config, "load", load), \
                contextlib.redirect_stdout(out):
            for name in ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "AGENT_BROKER_URL", "CONTROL_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
                if not variables.get(name):
                    os.environ.pop(name, None)
            code = feed_mirror.main([self.file] if arguments is None else arguments)
        return code, out.getvalue()

    def warned(self, printed, words, identity=False):
        """One warning with these words, no error, and nothing else. `identity`:
        the step got as far as holding an identity token."""
        lines = printed.splitlines()
        warnings = [line for line in lines if line.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, printed)
        self.assertIn("the status feed was not mirrored into the lab: ", warnings[0])
        self.assertIn(words, warnings[0])
        self.assertNotIn("::error::", printed)
        self.assertNotIn("was left with the account broker", printed)
        # The identity token is in its masking command and nowhere else.
        self.assertEqual([line for line in lines if IDENTITY in line], [f"::add-mask::{IDENTITY}"] if identity else [])
        self.assertNotIn(REQUEST_TOKEN, printed)
        self.assertNotIn(TITLE, printed)

    def test_the_feed_the_tick_built_reaches_the_broker(self):
        self.left(FEED)
        code, printed = self.run_step()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.broker.seen), 1)
        seen = self.broker.seen[0]
        self.assertEqual((seen["path"], seen["authorization"], seen["type"]), ("/v1/feed", f"Bearer {IDENTITY}", "application/json"))
        self.assertEqual(json.loads(seen["body"]), FEED, "the document of the file, whole")
        seen["body"].decode("ascii")
        # The identity token is made out to the broker's own address, as a ticket job's is.
        self.assertEqual(len(self.identity_asked), 1)
        self.assertEqual(self.identity_asked[0].full_url, REQUEST_URL + "&audience=" + self.broker.url.replace(":", "%3A").replace("/", "%2F"))
        self.assertEqual(self.identity_asked[0].get_header("Authorization"), f"Bearer {REQUEST_TOKEN}")
        # It is masked before it is used, and printed nowhere else.
        lines = printed.splitlines()
        self.assertEqual(lines[0], f"::add-mask::{IDENTITY}")
        self.assertEqual(printed.count(IDENTITY), 1)
        self.assertEqual(lines[1], "The status feed of 2026-11-27T20:00:00Z was left with the account broker, for screens inside the lab.")
        self.assertNotIn("::warning::", printed)
        self.assertNotIn(TITLE, printed, "nothing of the feed is printed")

    def test_a_trailing_slash_on_the_address_changes_nothing(self):
        self.left(FEED)
        self.assertEqual(self.run_step(AGENT_BROKER_URL=self.broker.url + "/")[0], 0)
        self.assertEqual(self.broker.seen[0]["path"], "/v1/feed")
        self.assertIn("audience=" + self.broker.url.replace(":", "%3A").replace("/", "%2F"), self.identity_asked[0].full_url)
        self.assertFalse(self.identity_asked[0].full_url.endswith("%2F"))

    def test_it_reads_the_file_and_never_github(self):
        """What goes to the lab's screens is what this tick built: the file
        the status step left. The Status issue is not read back (anyone who
        can edit issues here can change its body), and the step holds no
        GitHub token and talks to nothing but GitHub's identity endpoint and
        the broker."""
        with open(os.path.join(config.repo_root(), "scripts", "feed_mirror.py"), encoding="utf-8") as handle:
            code_lines = [line for line in handle.read().split('"""', 2)[2].splitlines() if not line.lstrip().startswith("#")]
        text = "\n".join(code_lines)
        for banned in ("GitHub(", "github_from_env", "titled_issue", "feedtext", "parse_body", "CONTROL_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "api.github.com", "status.read_feed",
                       "import status", "subprocess"):
            self.assertNotIn(banned, text, banned)
        self.assertFalse(hasattr(feed_mirror, "GitHub"))
        self.left(FEED)
        asked = []
        real = brokerclient._open

        def opened(request, *more):
            asked.append(request.full_url)
            return real(request, *more)

        with mock.patch.object(brokerclient, "_open", opened):
            self.assertEqual(self.run_step(CONTROL_TOKEN="")[0], 0)
        self.assertEqual(asked, [self.broker.url + "/healthz", self.broker.url + "/v1/feed"],
                         "the broker's limit and the feed: nothing else leaves the machine besides the identity token's request")
        self.assertEqual(len(self.identity_asked), 1)

    def test_nothing_happens_without_a_broker(self):
        self.left(FEED)
        for changes in ({"source": "github-secrets"}, {"AGENT_BROKER_URL": ""}, {"AGENT_BROKER_URL": "  "}):
            code, printed = self.run_step(**changes)
            self.assertEqual(code, 0)
            self.assertNotIn("::warning::", printed, "not a problem: there is nothing to mirror to")
            self.assertNotIn("::error::", printed)
        self.assertIn("accounts.source is `github-secrets`", self.run_step(source="github-secrets")[1])
        self.assertIn("AGENT_BROKER_URL is not set", self.run_step(AGENT_BROKER_URL="")[1])
        self.assertEqual((self.broker.seen, self.identity_asked), ([], []), "no identity token is asked for, and nothing is sent")

    def test_a_refusal_is_a_warning_never_a_failed_tick(self):
        self.left(FEED)
        for status, words in ((403, "refused this job's identity"), (400, "did not take the document as a feed"), (429, "a moment ago"),
                              (503, "cannot verify identity tokens right now"), (500, "answered 500"), (302, "answered 302"), (204, "answered 204")):
            self.broker.queue(status, {"error": "x"})
            code, printed = self.run_step()
            self.assertEqual(code, 0, status)
            self.warned(printed, words, identity=True)
        self.assertEqual(len(self.broker.seen), 7, "each tried once: the next tick is the retry")

    def test_a_broker_older_than_this_workflow_says_so_plainly(self):
        """The lab deploys the broker apart from these workflows. A broker
        from before the mirror existed takes no body over 1024 bytes on any
        route and refuses by size first: 413 for a real feed, 404 for a tiny
        one. Neither means the feed is too large."""
        large = {**FEED, "working": [{"repo": "app", "issue": n, "title": "A title of ordinary length"} for n in range(60)]}
        for document, status in ((large, 413), (FEED, 404), (FEED, 413), (large, 404)):
            self.left(document)
            self.broker.queue(status, {"error": "body too large" if status == 413 else "not found"})
            code, printed = self.run_step()
            self.assertEqual(code, 0)
            self.warned(printed, "the account broker in the lab is older than this workflow", identity=True)
            self.assertIn(f"it answered {status}", printed)
            self.assertIn("Nothing is wrong with the feed", printed)
            self.assertNotIn("too large", printed.replace("body too large", ""))
        self.assertGreater(len(feed_mirror.encode(large)), 1024, "a real feed is over the old broker's limit")
        self.assertEqual(feed_mirror.OLDER_BROKER, (404, 413))
        # The old broker's limit, as it still is for every other route.
        with open(os.path.join(config.repo_root(), "broker", "broker.py"), encoding="utf-8") as handle:
            self.assertRegex(handle.read(), r"(?m)^MAX_BODY_BYTES = 1024$")

    def test_a_redirect_is_not_followed(self):
        self.left(FEED)
        other = Broker(self)
        self.broker.queue(307, b"", Location=other.url + "/v1/feed")
        code, printed = self.run_step()
        self.assertEqual(code, 0)
        self.warned(printed, "answered 307", identity=True)
        self.assertEqual(other.seen, [], "the identity token and the feed went to the broker and nowhere else")

    def test_a_broker_that_is_not_there(self):
        self.left(FEED)
        self.broker.server.shutdown()
        self.broker.server.server_close()
        code, printed = self.run_step()
        self.assertEqual(code, 0)
        self.warned(printed, "did not answer", identity=True)

    def test_no_feed_to_send_means_no_identity_token_is_asked_for(self):
        cases = (
            (None, "left no status feed to mirror"),
            (b"", "is not JSON"),
            (b"{not json", "is not JSON"),
            (b"\xff\xfe", "is not JSON"),
            (b"[1]", "holds no feed this script knows"),
            (b'"schema"', "holds no feed this script knows"),
            ({**FEED, "schema": 2}, "holds no feed this script knows"),
            ({**FEED, "schema": 1.5}, "holds no feed this script knows"),
            ({**FEED, "schema": True}, "holds no feed this script knows"),
            ({**FEED, "schema": "1"}, "holds no feed this script knows"),
            ({k: v for k, v in FEED.items() if k != "schema"}, "holds no feed this script knows"),
            (b"x" * (feed_mirror.MAX_FEED_BYTES * 8 + 1), "far larger than a feed"),
        )
        for document, words in cases:
            if os.path.exists(self.file):
                os.remove(self.file)
            if document is not None:
                self.left(document)
            code, printed = self.run_step()
            self.assertEqual(code, 0, words)
            self.warned(printed, words)
        # No file was named, two were, or it is a directory.
        self.left(FEED)
        for arguments, words in (([], "no file was named"), ([self.file, self.file], "no file was named"), ([self.dir.name], "could not be read")):
            code, printed = self.run_step(arguments=arguments)
            self.assertEqual(code, 0)
            self.warned(printed, words)
        self.assertEqual((self.broker.seen, self.identity_asked), ([], []))

    def test_a_feed_larger_than_the_broker_takes_is_not_sent(self):
        self.left({**FEED, "pad": "x" * feed_mirror.MAX_FEED_BYTES})
        code, printed = self.run_step()
        self.assertEqual(code, 0)
        self.warned(printed, "more than the broker takes")
        self.assertEqual((self.broker.seen, self.identity_asked), ([], []))
        # The limit is the broker's own.
        with open(os.path.join(config.repo_root(), "broker", "broker.py"), encoding="utf-8") as handle:
            text = handle.read()
        # What this step sends a broker that does not say its limit (every one
        # before ticket 1243) is no more than the broker takes.
        takes = int(re.search(r"(?m)^MAX_FEED_BYTES = ([0-9]+)$", text).group(1))
        self.assertLessEqual(getattr(feed_mirror, "SILENT_BROKER_FEED_BYTES", feed_mirror.MAX_FEED_BYTES), takes)
        self.assertEqual(int(re.search(r"(?m)^FEED_SCHEMA = ([0-9]+)$", text).group(1)), feed.SCHEMA)

    def big(self, entries: int) -> dict:
        """A feed of `entries` cards in each of three lists, about 2.2 KB a card."""
        card = {"repo": "app", "title": "t" * 200, "why": "w" * 1000, "plain": "p" * 1000}
        return {**FEED, "working": [dict(card, issue=n) for n in range(entries)], "waiting": [dict(card, issue=n) for n in range(entries)],
                "proposed": [dict(card, issue=n) for n in range(entries)]}

    def test_the_copy_follows_what_the_broker_says_it_takes(self):
        """ticket 1243: the file may be 4 MB, the broker in the lab may be one
        from before that took 256 KiB. The copy is cut to what the broker
        says on /healthz, and to 256 KiB when it says nothing, so the file
        never waits on the broker's roll; the file is not changed."""
        document = self.big(90)          # about 600 KB
        self.assertGreater(len(feed_mirror.encode(document)), 590000)
        self.left(document)
        with open(self.file, "rb") as handle:
            before = handle.read()
        # A broker that says it takes 1 MiB gets the whole feed.
        self.broker.health = {"status": "ok", "feed_max_bytes": 1048576}
        code, printed = self.run_step()
        self.assertEqual(code, 0)
        self.assertNotIn("::warning::", printed)
        self.assertEqual(json.loads(self.broker.seen[-1]["body"]), document, "whole")
        # A broker that says nothing (or answers nothing) gets at most 256 KiB, its lists cut evenly and counted.
        for health in (None, {"status": "ok", "started_at": "2026-12-03T06:00:00Z"}, {"feed_max_bytes": "lots"}, {"feed_max_bytes": True}):
            self.broker.health = health
            self.assertEqual(self.run_step()[0], 0)
            sent = self.broker.seen[-1]["body"]
            self.assertLessEqual(len(sent), feed_mirror.SILENT_BROKER_FEED_BYTES, health)
            copy = json.loads(sent)
            self.assertEqual(len(copy["working"]), len(copy["waiting"]), "cut evenly")
            self.assertEqual(len(copy["working"]), len(copy["proposed"]))
            self.assertLess(len(copy["working"]), 90)
            for name in ("working", "waiting", "proposed"):
                self.assertEqual(len(copy[name]) + copy["omitted"][name], 90, "and says what it left out")
        # A broker that says more than this step ever sends gets at most MAX_FEED_BYTES.
        self.broker.health = {"feed_max_bytes": 50 * 1048576}
        self.left(self.big(260))       # about 1.7 MB
        self.assertEqual(self.run_step()[0], 0)
        self.assertLessEqual(len(self.broker.seen[-1]["body"]), feed_mirror.MAX_FEED_BYTES)
        self.assertGreater(len(self.broker.seen[-1]["body"]), feed_mirror.SILENT_BROKER_FEED_BYTES)
        # The file the session step reads is never changed.
        self.left(document)
        self.broker.health = None
        self.run_step()
        with open(self.file, "rb") as handle:
            self.assertEqual(handle.read(), before)
        self.assertEqual((feed_mirror.MAX_FEED_BYTES, feed_mirror.SILENT_BROKER_FEED_BYTES), (1572864, 262144))
        self.assertLessEqual(feed_mirror.MAX_FEED_BYTES, 0.75 * 2 * 1048576, "the Lab board takes 2 MiB of an answer and shows nothing past it: the copy stays well under")

    def test_the_image_jobs_expect_the_brokers_own_limit(self):
        """They compare /healthz word for word, so a new limit went red only in the merge line (24 December 2026)."""
        root = config.repo_root()
        with open(os.path.join(root, "broker", "broker.py"), encoding="utf-8") as handle:
            takes = re.search(r"(?m)^MAX_FEED_BYTES = ([0-9]+)$", handle.read()).group(1)
        for path in (".github/workflows/broker.yml", ".forgejo/workflows/lab-images.yml"):
            if path.startswith(".forgejo/") and not os.path.exists(os.path.join(root, path)):
                continue  # a company's copy without the lab forge
            with open(os.path.join(root, path), encoding="utf-8") as handle:
                self.assertEqual(re.findall(r'"feed_max_bytes":([0-9]+)', handle.read()), [takes], path)

    def test_whatever_goes_wrong_is_a_warning_and_exit_zero(self):
        self.left(FEED)

        def broken_config(*args, **kwargs):
            raise config.ConfigError("business.yml: `org` is missing @bob ::error::boom")

        def stops(*args, **kwargs):
            raise runtime.Stop(1)

        cases = (
            ({"AGENT_BROKER_URL": "http://host/with/a/path"}, "AGENT_BROKER_URL is not an address"),
            ({"AGENT_BROKER_URL": "broker:8080"}, "AGENT_BROKER_URL is not an address"),
            ({"GITHUB_REPOSITORY": "someone/else"}, "business.yml describes acme/control but this is someone/else"),
            ({"GITHUB_REPOSITORY": ""}, "an unknown repository"),
            ({"ACTIONS_ID_TOKEN_REQUEST_URL": ""}, "id-token: write"),
            ({"ACTIONS_ID_TOKEN_REQUEST_TOKEN": ""}, "id-token: write"),
            ({"ACTIONS_ID_TOKEN_REQUEST_URL": "http://runner.example.invalid/x"}, "not an https address"),
            ({"cfg": broken_config}, "ConfigError: business.yml"),
            ({"cfg": stops}, "Stop"),
        )
        for changes, words in cases:
            self.identity_asked.clear()
            code, printed = self.run_step(**changes)
            self.assertEqual(code, 0, words)
            self.warned(printed, words)
            self.assertEqual(self.broker.seen, [], words)
            # Text from outside cannot become a workflow command or a mention.
            self.assertNotIn("@bob", printed)
        # GitHub's identity endpoint says no, or is not there.
        for answer in ((500, {}), (200, {}), (200, {"value": "not a jwt"}), (401, {"value": IDENTITY}), OSError("down")):
            self.identity_asked.clear()
            self.identity_answer = answer
            code, printed = self.run_step()
            self.assertEqual(code, 0)
            self.warned(printed, "GitHub's identity token endpoint")
            self.assertEqual(self.broker.seen, [])
        self.identity_answer = (200, {"value": IDENTITY})
        # A feed whose own time is not a time is still sent; nothing of it is printed as a command.
        self.left({**FEED, "generated_at": "::error::boom\n@bob"})
        code, printed = self.run_step()
        self.assertEqual(code, 0)
        self.assertNotIn("::error::", printed)
        self.assertNotIn("@bob", printed)
        self.assertEqual(len(self.broker.seen), 1)


class Send(unittest.TestCase):
    def test_the_document_is_sent_as_compact_ascii_json(self):
        broker = Broker(self)
        feed_mirror.send(broker.url, IDENTITY, feed_mirror.encode(FEED))
        self.assertEqual(broker.seen[0]["body"], json.dumps(FEED, separators=(",", ":")).encode("ascii"))
        self.assertNotIn(b"\n", broker.seen[0]["body"])

    def test_the_bearer_goes_to_the_address_and_nowhere_else(self):
        # No proxy from the environment: the same opener the ticket and the token steps use.
        broker = Broker(self)
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}):
            feed_mirror.send(broker.url, IDENTITY, feed_mirror.encode(FEED))
        self.assertEqual(len(broker.seen), 1)


if __name__ == "__main__":
    unittest.main()
