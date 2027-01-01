"""The user session (ticket 996; docs/how-it-works.md, "The user session"):
before a user-facing change merges, a separate session of another model
opens the running product in a browser, tries each feature the change
claims the way a user would, and reports each present, missing or broken.
A claimed feature that is missing holds the change; a session that cannot
run says why, and is never a pass.

The model is the stand-in gateway of the review tests (an HTTP server on
127.0.0.1 that records every request). The browser is a stand-in that
really fetches the running product over HTTP from a stand-in product
server, which records that it was opened. One test drives the real headless
Chrome, only when this machine has one. No network.

    python3 -m unittest discover -s tests -v
"""

import dataclasses
import functools
import json
import os
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T
from test_review_and_schedule import Gateway, finished, stream
from test_visionjudge import cfg_with, png

import review
import work
from agentlib import projects as projects_mod, usersession as us, verdict

TICKETS_PAGE = (b"<html><head><title>Tickets</title></head><body><h1>Open tickets</h1><ul><li>Printer is down</li><li>VPN slow</li></ul>"
                b"<button>Search</button></body></html>")
ISSUE_BODY = ("The tickets screen needs an export.\n\nDone when:\n- The tickets page lists the open tickets.\n"
              "- An \"Export to CSV\" button on the tickets page downloads the list.\n\nNotes: nothing else.")
SCREEN = "web/src/screens/Tickets.tsx"


class Product:
    """A stand-in for the running product: an HTTP server on 127.0.0.1 that
    serves the tickets page (with no export button: the change claims one
    and never built it) and records every request."""

    def __init__(self, case, page=TICKETS_PAGE, status=200):
        self.hits = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.hits.append(self.path)
                self.send_response(status)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"


class StandInBrowser:
    """A stand-in for the headless Chrome with the same calls: it really
    fetches the product over HTTP, reads the page's title, text and
    buttons, and clicks a button only when the page has one."""

    made = []

    def __init__(self, url):
        self.origin = re.match(r"https?://[^/]+", url).group(0)
        self.opened, self.actions, self.closed, self.html = [], [], False, ""
        StandInBrowser.made.append(self)

    def _page(self, url):
        with urllib.request.urlopen(url, timeout=5) as response:
            self.html = response.read().decode()
            status = response.status
        return {"url": url, "status": status, "title": re.search(r"<title>(.*?)</title>", self.html).group(1),
                "controls": [f'button "{b}"' for b in re.findall(r"<button>(.*?)</button>", self.html)],
                "text": re.sub(r"<[^>]+>", " ", self.html)}

    def open(self, url):
        self.opened.append(url)
        if not url.startswith(self.origin):
            return {"error": f"only {self.origin} is opened in this session"}
        try:
            return self._page(url)
        except urllib.error.HTTPError as error:
            error.close()
            return {"url": url, "status": error.code, "title": "", "controls": [], "text": ""}

    def click(self, text):
        self.actions.append(("click", text))
        if f"<button>{text}</button>" not in self.html:
            return {"error": f"nothing to click that reads {text!r}"}
        return self._page(self.opened[-1])

    def fill(self, field, text):
        return {"error": f"no field that reads {field!r}"}

    def press(self, key):
        return self._page(self.opened[-1])

    def back(self):
        return self._page(self.opened[-1])

    def screenshot(self, path):
        with open(path, "wb") as handle:
            handle.write(png(8, 6))
        return True

    def close(self):
        self.closed = True


def turn(obj) -> bytes:
    return stream(finished(json.dumps(obj)))


CLICK_EXPORT = {"do": "click", "text": "Export to CSV"}
EXPORT_MISSING = {"verdict": [{"n": 1, "state": "present", "evidence": "The tickets page lists Printer is down and VPN slow."},
                              {"n": 2, "state": "missing", "evidence": "There is no Export to CSV button on the tickets page; clicking it found nothing."}],
                  "summary": "The list is there; the export is not."}


def registry(url_template: str):
    return projects_mod.Registry((projects_mod.Project("app", "paused", "The ticket board's web app.", "private", try_url=url_template),))


class ReviewTriesTheRunningProduct(T.Base):
    """review.yml end to end: the fetch plans the session for a user-facing
    change, the gate's job runs it after the gate approved, and the report
    job records the verdict. The Done-when of ticket 996."""

    module = review

    def setUp(self):
        super().setUp()
        StandInBrowser.made.clear()
        self.product = Product(self)
        self.gateway = Gateway(self)
        self.cfg = cfg_with(self.gateway.url)
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=T.SHA, IN_ACCOUNT="0", REVIEW_GATEWAY_KEY="test-gateway-key")
        self.gh.pulls[("app", 12)] = dict(fx.pull(12, 7), title="Export the tickets", body="Adds an export button.\n\nCloses #7")
        self.gh.items["app"] = [dict(fx.issue(7, title="Export the tickets list"), body=ISSUE_BODY)]
        self.gh.files[("app", 12)] = [{"filename": SCREEN}]
        self.gh.diffs[("app", T.SHA)] = f"diff --git a/{SCREEN} b/{SCREEN}\n+export const DIFF_SENTINEL_LINE = 1;\n"
        for patch in (mock.patch.object(review.config, "load", lambda path=None: self.cfg),
                      mock.patch.object(review.projects_mod, "load", lambda path=None: registry(self.product.url + "/preview/{pr}/")),
                      mock.patch.object(us, "open_browser", StandInBrowser), mock.patch.object(us.visionjudge, "PAUSES", ())):
            patch.start()
            self.addCleanup(patch.stop)

    def gate(self):
        approve = fx.answer("approve", "low", ["[ok] Adds the export as #7 asks."], reviewed=[SCREEN])
        with mock.patch.object(review, "gate_review", lambda cfg, text, key, family="claude", addressed=(): ("ok", "", approve)):
            self.assertEqual(review.gate(), 0)

    def test_the_session_opens_the_running_product_before_merge_and_a_missing_claim_is_refused(self):
        self.gateway.replies["gpt-6.2-sol"] = [turn(CLICK_EXPORT), turn(EXPORT_MISSING)]
        self.assertEqual(review.fetch(), 0)
        plan = json.loads(self.get("agent-review", us.PLAN_FILE))
        self.assertEqual(plan["url"], self.product.url + "/preview/12/")
        self.assertEqual([c["claim"] for c in plan["claims"]], ["The tickets page lists the open tickets.",
                                                                 "An \"Export to CSV\" button on the tickets page downloads the list."])
        self.assertIn("a separate session of another model tries its 2 claimed feature(s) in the running product", self.get("agent-review", "prompt.md"))
        self.assertEqual(self.product.hits, [], "nothing is opened before the gate approved")

        self.gate()
        # The session: separate, in a browser, on the running product's address.
        (browser,) = StandInBrowser.made
        self.assertEqual(browser.opened[0], self.product.url + "/preview/12/", "the system opens the running product first")
        self.assertEqual(self.product.hits, ["/preview/12/"])
        self.assertEqual(browser.actions, [("click", "Export to CSV")])
        self.assertTrue(browser.closed)
        self.assertEqual([call["body"]["model"] for call in self.gateway.seen], ["gpt-6.2-sol", "gpt-6.2-sol"], "a model of another family than the author (opus)")
        for call in self.gateway.seen:
            body = call["body"]
            self.assertEqual((len(body["input"]), body["store"], body["instructions"]), (1, False, us.SYSTEM), "a fresh context of its own, every turn")
            text = body["input"][0]["content"][0]["text"]
            self.assertIn(self.product.url + "/preview/12/", text)
            self.assertIn("Export to CSV", text)
            self.assertNotIn("DIFF_SENTINEL_LINE", text, "never the diff")
            self.assertNotIn("reviewed_paths", text, "never the gate's prompt")
            self.assertEqual(body["input"][0]["content"][-1]["type"], "input_image", "the page as a picture too")
        second = self.gateway.seen[1]["body"]["input"][0]["content"][0]["text"]
        self.assertIn("step 2: click text=\"Export to CSV\" -> error: nothing to click that reads 'Export to CSV'", second)
        record = json.loads(self.outputs["user_session"])
        self.assertEqual((record["verdict"], [c["state"] for c in record["claims"]]), ("fail", ["present", "missing"]))

        # The report job: the gate approved, the session's missing feature refuses it.
        self.assertEqual(self.gh.did("merge"), [], "all of it before any merge")
        self.assertEqual(review.report(), 0)
        (entry,) = T.Review.ledger_entries(self)
        self.assertEqual(entry.verdict, "request_changes")
        ((_, _, _, body),) = self.gh.did("comment")
        self.assertIn("claimed feature 2 is missing in the running product", body)
        self.assertIn("no Export to CSV button", body)
        result = verdict.points(us.reasons_for({**record, "url": record["url"]}), "request_changes")
        self.assertEqual((result[0]["status"], result[0]["severity"]), ("new", "blocking"))
        self.assertEqual(self.gh.did("merge") + self.control.did("merge"), [], "the review never merges")

    def test_every_claim_present_is_a_pass_line(self):
        self.gateway.replies["gpt-6.2-sol"] = [turn({"verdict": [{"n": 1, "state": "present", "evidence": "listed"},
                                                                  {"n": 2, "state": "present", "evidence": "downloaded"}], "summary": "Both work."})]
        review.fetch()
        self.gate()
        review.report()
        (entry,) = T.Review.ledger_entries(self)
        self.assertEqual(entry.verdict, "approve")
        ((_, _, _, body),) = self.gh.did("comment")
        self.assertIn("User session: tried 2 claimed feature(s) in the running product", body)

    def test_a_repository_with_no_running_product_says_not_run_and_why_never_a_pass(self):
        with mock.patch.object(review.projects_mod, "load", lambda path=None: registry("")):
            review.fetch()
        self.assertNotIn("separate session", self.get("agent-review", "prompt.md"), "the gate is told only of a session that will run")
        self.gate()
        self.assertEqual(StandInBrowser.made, [], "no browser without an address")
        self.assertEqual(self.gateway.seen, [], "no model either")
        record = json.loads(self.outputs["user_session"])
        self.assertEqual(record["verdict"], "not_run")
        self.assertIn("names no running product for a change (projects.yml `try_url`)", record["why"])
        review.report()
        (entry,) = T.Review.ledger_entries(self)
        self.assertEqual(entry.verdict, "approve", "the reviewers' verdict stands")
        ((_, _, _, body),) = self.gh.did("comment")
        self.assertIn("User session: not run", body)
        self.assertNotIn("[pass] User session", body)

    def test_a_change_that_draws_nothing_has_no_session(self):
        self.gh.files[("app", 12)] = [{"filename": "src/parser.py"}]
        review.fetch()
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "agent-review", us.PLAN_FILE)))
        self.gate()
        self.assertNotIn("user_session", self.outputs)

    def test_the_second_reviewers_report_job_applies_it_from_the_job_output(self):
        record = {"asked": True, "verdict": "fail", "url": "http://x.test/", "why": "", "steps": 2, "summary": "",
                  "claims": [{"n": 1, "claim": "Export", "state": "broken", "evidence": "The button does nothing."}]}
        with mock.patch.dict(os.environ, {"REVIEW_USER_SESSION": json.dumps(record)}):
            self.assertEqual(review.user_session_record(), record)
        os.makedirs(review.workdir(), exist_ok=True)
        review.write_json(us.RECORD_FILE, {"asked": True, "verdict": "not_run"})
        self.assertEqual(review.user_session_record()["verdict"], "not_run", "this job's own file first")


class WorkRunTriesIt(unittest.TestCase):
    """work.yml: the verify job packs the plan; the gate's job runs the
    session after the gate approved, on the archive whose hash matched."""

    GATE = {"verdict": "approve", "risk": "low", "reasons": ["[ok] Does what the issue asks."], "error": "", "note": "",
            "coverage": {"reviewed": 1, "omitted": 0, "complete": True, "changed": 1}}

    def setUp(self):
        StandInBrowser.made.clear()
        self.product = Product(self)
        self.gateway = Gateway(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def area(self, plan):
        prompt = os.path.join(self.tmp.name, "prompt.md")
        with open(prompt, "w") as handle:
            handle.write("the prompt")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name}):
            tar = review.pack_for_claude(prompt, [SCREEN], user_session=plan)
        area = os.path.join(self.tmp.name, "area")
        work.handoff.unpack(tar, area)
        return area

    def test_the_contracts_do_lines_are_the_claims_and_a_broken_one_is_sent_back(self):
        contract = ("Affected: support staff: they can export the list.\n\n1. The list exports\n   do: open the tickets page and click Export to CSV\n"
                    "   pass: a CSV file downloads\n2. The tests pass\n   check: python3 -m unittest\n   pass: exit 0\n")
        url, why = us.product_url(self.product.url + "/b/{branch}/", "app", 0, fx.SHA, "agent/issue-7")
        self.assertEqual((url, why), (self.product.url + "/b/agent-issue-7/", ""))
        plan = us.plan([SCREEN], "Export", contract, "", ISSUE_BODY, url, why)
        self.assertEqual(plan["claims"], [{"n": 1, "claim": "The list exports", "do": "open the tickets page and click Export to CSV",
                                           "see": "a CSV file downloads"}], "a `check:` line is the QA step's, not the session's")
        self.gateway.replies["gpt-6.2-sol"] = [turn({"verdict": [{"n": 1, "state": "broken", "evidence": "Search is there; no export."}]})]
        with mock.patch.object(work.runtime, "summary", lambda text: None), mock.patch.object(us.visionjudge, "PAUSES", ()):
            result = work.user_session(cfg_with(self.gateway.url), self.area(plan), dict(self.GATE), "gateway-key-value-123", browser_factory=StandInBrowser)
            self.assertEqual(result["verdict"], "request_changes")
            self.assertTrue(result["reasons"][0].startswith("[new] User session: claimed feature 1 is broken"))
            self.assertEqual(self.product.hits, ["/b/agent-issue-7/"])
            # A gate that requested changes: the product is not tried.
            turned = dict(self.GATE, verdict="request_changes")
            self.assertIs(work.user_session(cfg_with(self.gateway.url), self.area(plan), turned, "k", browser_factory=StandInBrowser), turned)
        self.assertEqual(len(self.gateway.seen), 1)


class Session(unittest.TestCase):
    """The session's own rules: code opens the product first, decides the
    verdict, and fails closed."""

    GATE = WorkRunTriesIt.GATE

    def setUp(self):
        StandInBrowser.made.clear()
        self.product = Product(self)
        self.gateway = Gateway(self)
        self.said = []
        self.record = {"asked": True, "title": "Export", "url": self.product.url + "/", "why": "",
                       "claims": [{"n": 1, "claim": "Lists the tickets", "do": "", "see": ""}, {"n": 2, "claim": "Exports them", "do": "", "see": ""}]}

    def run_it(self, replies=None, cfg=None, key="gateway-key-value-123", factory=StandInBrowser, record=None, author="opus"):
        if replies is not None:
            self.gateway.replies["gpt-6.2-sol"] = [turn(r) if not isinstance(r, bytes) else r for r in replies]
        with mock.patch.object(us.visionjudge, "PAUSES", ()):
            return us.try_product(cfg or cfg_with(self.gateway.url), record or self.record, key, author_model=author, browser_factory=factory,
                                  say=self.said.append)

    def test_a_claim_left_unjudged_is_never_a_pass(self):
        found = self.run_it([{"verdict": [{"n": 1, "state": "present", "evidence": "x"}, {"n": 9, "state": "present", "evidence": "x"}]}])
        self.assertEqual(found["verdict"], "unavailable")
        self.assertIn("left 1 claim(s) unjudged", found["why"])
        applied = us.apply(dict(self.GATE), found)
        self.assertEqual((applied["verdict"], applied["error"]), ("unavailable", "engine"))

    def test_answers_off_the_shape_twice_are_unavailable(self):
        found = self.run_it(["I think it works", "still prose"])
        self.assertEqual(found["verdict"], "unavailable")
        self.assertEqual(len(self.gateway.seen), 2)
        self.assertIn("(your answer was not used: the answer was not one JSON object)", self.gateway.seen[1]["body"]["input"][0]["content"][0]["text"])

    def test_the_step_budget_ends_in_a_verdict_or_unavailable(self):
        found = self.run_it([{"do": "press", "key": "Tab"}])
        self.assertEqual(found["verdict"], "unavailable")
        self.assertEqual(len(self.gateway.seen), us.MAX_STEPS + 1)
        self.assertIn("You have no browser actions left", self.gateway.seen[-1]["body"]["input"][0]["content"][0]["text"])

    def test_it_does_not_run_without_what_it_needs(self):
        self.assertIn("no tester model of another family", self.run_it(author="gpt-6.2-sol")["why"])
        self.assertEqual(self.run_it(key="")["why"], "no gateway key")

        def no_chrome(url):
            raise us.Unavailable("no headless Chrome on this runner")
        self.assertEqual(self.run_it(factory=no_chrome)["why"], "no headless Chrome on this runner")
        self.assertEqual(self.gateway.seen, [])
        for found in (self.run_it(factory=no_chrome),):
            applied = us.apply(dict(self.GATE), found)
            self.assertEqual(applied["verdict"], "approve")
            self.assertEqual(applied["reasons"][-1], "[note] User session: not run, so no claim was tried in the running product: no headless Chrome on this runner.")

    def test_a_product_that_does_not_load_is_not_run_and_says_so(self):
        down = Product(self, page=b"gone", status=503)
        found = self.run_it(record=dict(self.record, url=down.url + "/"))
        self.assertEqual((found["verdict"], found["opened"]), ("not_run", False))
        self.assertIn("did not load", found["why"])
        self.assertIn("HTTP 503", found["why"])
        self.assertEqual(self.gateway.seen, [], "the tester is not asked about a product that is not there")

    def test_a_record_is_held_to_its_shape(self):
        self.assertIs(us.apply(self.GATE, None), self.GATE)
        self.assertIs(us.apply(self.GATE, {"asked": True, "verdict": "great"}), self.GATE)
        unavailable = dict(self.GATE, verdict="unavailable")
        self.assertIs(us.apply(unavailable, {"asked": True, "verdict": "fail", "claims": []}), unavailable)
        planted = {"asked": True, "verdict": "pass", "url": "http://x.test/", "claims": [{"n": 1, "claim": "c", "state": "unchecked", "evidence": ""}]}
        self.assertEqual(us.apply(dict(self.GATE), planted)["verdict"], "unavailable", "a pass needs every claim present")
        empty_fail = {"asked": True, "verdict": "fail", "url": "http://x.test/", "claims": [{"n": 1, "claim": "c", "state": "present", "evidence": ""}]}
        self.assertEqual(us.apply(dict(self.GATE), empty_fail)["verdict"], "unavailable")

    def test_parse_turn(self):
        numbers = {1, 2}
        self.assertEqual(us.parse_turn('{"do": "open", "url": "/settings"}', numbers), {"action": {"do": "open", "url": "/settings"}})
        self.assertEqual(us.parse_turn('```json\n{"do": "press", "key": "Enter"}\n```', numbers), {"action": {"do": "press", "key": "Enter"}})
        self.assertIn("error", us.parse_turn('{"do": "press", "key": "Delete"}', numbers))
        self.assertIn("error", us.parse_turn('{"do": "run", "cmd": "rm -rf /"}', numbers))
        judged = us.parse_turn(json.dumps({"verdict": [{"n": 1, "state": "missing", "evidence": "e"}, {"n": True, "state": "present"},
                                                       {"n": 2, "state": "unchecked"}, {"n": 1, "state": "present"}]}), numbers)
        self.assertEqual(judged["verdict"], {1: {"state": "missing", "evidence": "e"}}, "the first word on a claim, in the states given")


class Reading(unittest.TestCase):
    def test_user_facing_by_the_reviews_own_reading(self):
        for path in ("web/src/screens/Tickets.tsx", "app/ui/panel.py", "site/style.css", "lib/views/home.dart"):
            self.assertTrue(us.draws(path), path)
        for path in ("src/parser.py", "scripts/work.py", "README.md"):
            self.assertFalse(us.draws(path), path)
        self.assertIs(review.DRAWS_SUFFIXES, us.DRAWS_SUFFIXES, "the review's draws_since reads the same")

    def test_claims_from_the_done_when(self):
        self.assertEqual([c["claim"] for c in us.claims("", "", ISSUE_BODY)], ["The tickets page lists the open tickets.",
                                                                                "An \"Export to CSV\" button on the tickets page downloads the list."])
        self.assertEqual([c["claim"] for c in us.claims("", "The export button downloads a CSV.", ISSUE_BODY)], ["The export button downloads a CSV."],
                         "a narrowed Done when first")
        self.assertEqual([c["claim"] for c in us.claims("", "", "**Done when:** the board shows a red dot on a failing ghost.")],
                         ["the board shows a red dot on a failing ghost."])
        self.assertEqual(us.claims("", "", "No such section."), [])
        self.assertEqual(len(us.claims("", "", "Done when:\n" + "".join(f"- thing {n}\n" for n in range(30)))), us.MAX_CLAIMS)

    def test_the_address(self):
        self.assertEqual(us.product_url("https://pr-{pr}.preview.example/", "app", 12), ("https://pr-12.preview.example/", ""))
        self.assertIn("needs the change's pr", us.product_url("https://pr-{pr}.preview.example/", "app", 0)[1])
        self.assertIn("names no running product", us.product_url("", "app", 12)[1])
        for bad in ("ftp://x/", "https://x/{token}", "https://x y/", "https://x/{pr", "javascript:alert(1)", "https://" + "x" * 300):
            self.assertFalse(us.valid_template(bad), bad)

    def test_projects_yml_try_url(self):
        text = "projects:\n  app:\n    status: paused\n    about: The ticket board web app.\n    visibility: private\n    try_url: \"https://pr-{pr}.preview.example/\"\n"
        self.assertEqual(projects_mod.parse(text).get("app").try_url, "https://pr-{pr}.preview.example/")
        with self.assertRaises(projects_mod.ProjectsError):
            projects_mod.parse(text.replace("{pr}", "{secret}"))
        # Every project this projects.yml lists, not one by name: the copy made
        # for another business (tests/make_copy.py) lists other projects.
        registry = projects_mod.load()
        self.assertIsNotNone(registry)
        self.assertEqual({name: registry.get(name).try_url for name in registry.names() if registry.get(name).try_url}, {},
                         "no repository serves a running product per change yet")


@unittest.skipUnless(us.find_chrome() and hasattr(os, "geteuid") and os.geteuid() != 0, "no headless Chrome here, or running as root")
class RealChrome(unittest.TestCase):
    """The real browser, headless, on a local page: it opens it, reads
    its controls, clicks, fills, follows a link, and refuses another site."""

    def test_it_drives_a_local_page(self):
        with tempfile.TemporaryDirectory() as site:
            with open(os.path.join(site, "index.html"), "w") as handle:
                handle.write('<html><head><title>Board</title></head><body><button onclick="document.getElementById(\'o\').innerText=\'Saved!\'">Save</button>'
                             '<label for="q">Search</label><input id="q"><a href="/other.html">Other page</a><p id="o"></p></body></html>')
            with open(os.path.join(site, "other.html"), "w") as handle:
                handle.write("<html><head><title>Other</title></head><body>Second</body></html>")
            handler = functools.partial(QuietFiles, directory=site)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            url = f"http://127.0.0.1:{server.server_port}/index.html"
            with mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
                browser = us.open_browser(url)
            try:
                page = browser.open(url)
                self.assertEqual((page["status"], page["title"]), (200, "Board"))
                self.assertIn('button "Save"', page["controls"])
                self.assertIn("Saved!", browser.click("Save")["text"])
                self.assertNotIn("error", browser.fill("Search", "printer"))
                self.assertEqual(browser.click("Other page")["title"], "Other")
                self.assertIn("only http://127.0.0.1", browser.open("https://example.com/")["error"])
                with tempfile.TemporaryDirectory() as shots:
                    self.assertTrue(browser.screenshot(os.path.join(shots, "page.jpg")))
            finally:
                browser.close()


try:
    from http.server import SimpleHTTPRequestHandler

    class QuietFiles(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
except ImportError:  # pragma: no cover
    QuietFiles = None


if __name__ == "__main__":
    unittest.main()
