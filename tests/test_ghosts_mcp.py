"""The agent's `ghosts` tool (scripts/ghosts_mcp.py): an MCP server on stdio
that reaches the account broker's session routes with the run's session
grant (docs/media.md, "The session grant").

The broker is a stand-in HTTP server on 127.0.0.1."""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, HTTPServer

import fake_github  # noqa: F401  (puts scripts/ on the path)

import ghosts_mcp

GRANT = "S" * 43


class Broker:
    """A stand-in for the broker's session routes: answers what the test queued."""

    def __init__(self, case):
        self.answers = []
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                outer.seen.append({"method": self.command, "path": self.path, "authorization": self.headers.get("Authorization"),
                                   "body": self.rfile.read(length)})
                status, body = outer.answers.pop(0) if outer.answers else (500, {})
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


class Gcp(unittest.TestCase):
    """The `gcp` tool and scripts/gcloud_wrap.py (docs/gcp.md)."""

    def setUp(self):
        self.broker = Broker(self)
        self.grant = {"grant": GRANT, "url": self.broker.url, "expires_at": 1, "anchor": "github:1#7", "gcp": True}

    def test_offered_only_with_the_companys_identity(self):
        self.assertIn("gcp", [t["name"] for t in ghosts_mcp.tools_for(self.grant)])
        self.assertNotIn("gcp", [t["name"] for t in ghosts_mcp.tools_for(dict(self.grant, gcp=False))])

    def test_an_act_needs_a_key_and_goes_to_the_route(self):
        failed, text = ghosts_mcp.tool_call(self.grant, "gcp", {"verb": "run_job", "target": "nightly", "args": {"region": "us-central1"}}, sleep=lambda s: None)
        self.assertTrue(failed)
        self.assertIn("key", text)
        self.broker.answers.append((200, {"schema": 1, "result": {"did": "started a run"}, "recorded": True}))
        failed, text = ghosts_mcp.tool_call(self.grant, "gcp", {"verb": "run_job", "target": "nightly", "args": {"region": "us-central1"}, "key": "j1"},
                                            sleep=lambda s: None)
        self.assertFalse(failed)
        (seen,) = self.broker.seen
        self.assertEqual(seen["path"], "/v1/session/gcp/act")
        self.assertEqual(json.loads(seen["body"]), {"verb": "run_job", "target": "nightly", "args": {"region": "us-central1"}, "key": "j1"})
        self.broker.answers.append((422, {"error": "refused", "why": "the founders' decision"}))
        failed, text = ghosts_mcp.tool_call(self.grant, "gcp", {"verb": "billing_costs", "args": {"days": 7}}, sleep=lambda s: None)
        self.assertTrue(failed)
        self.assertIn("founders", text)

    def test_the_wrapper_runs_gcloud_with_a_token_file_it_removes(self):
        import gcloud_wrap
        directory = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(directory, ignore_errors=True))
        grant_file = os.path.join(directory, "grant.json")
        with open(grant_file, "w", encoding="utf-8") as handle:
            json.dump(self.grant, handle)
        record = os.path.join(directory, "seen.json")
        fake = os.path.join(directory, "gcloud")
        with open(fake, "w", encoding="utf-8") as handle:
            handle.write("#!/usr/bin/env python3\nimport json, os, sys\n"
                         "path = [a for a in sys.argv if a.startswith('--access-token-file=')][0].split('=', 1)[1]\n"
                         f"json.dump({{'argv': sys.argv[1:], 'token': open(path).read(), 'mode': oct(os.stat(path).st_mode & 0o777), "
                         f"'config': os.environ.get('CLOUDSDK_CONFIG'), 'creds': os.environ.get('GOOGLE_APPLICATION_CREDENTIALS')}}, open({record!r}, 'w'))\n")
        os.chmod(fake, 0o755)
        self.broker.answers.append((200, {"schema": 1, "token": "ya29.t", "expires_at": "x", "project": "example-prod", "group": "run", "verb": "list"}))
        environment = {"GHOSTS_GRANT_FILE": grant_file, "PATH": directory + os.pathsep + os.environ.get("PATH", ""),
                       "GOOGLE_APPLICATION_CREDENTIALS": "/somewhere/key.json"}
        old = {k: os.environ.get(k) for k in environment}
        os.environ.update(environment)
        try:
            code = gcloud_wrap.main(["run", "services", "list"])
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.broker.seen[0]["body"]), {"command": ["run", "services", "list"]})
        with open(record, encoding="utf-8") as handle:
            seen = json.load(handle)
        self.assertEqual((seen["token"], seen["mode"], seen["creds"]), ("ya29.t", "0o600", None))
        self.assertIn("--project=example-prod", seen["argv"])
        token_path = [a for a in seen["argv"] if a.startswith("--access-token-file=")][0].split("=", 1)[1]
        self.assertFalse(os.path.exists(token_path), "the token file is gone when gcloud ends")
        self.assertFalse(os.path.exists(seen["config"]), "and so is gcloud's own configuration")

    def test_the_wrapper_without_the_identity_or_a_grant_refuses(self):
        import gcloud_wrap
        directory = tempfile.mkdtemp()
        grant_file = os.path.join(directory, "grant.json")
        with open(grant_file, "w", encoding="utf-8") as handle:
            json.dump(dict(self.grant, gcp=False), handle)
        os.environ["GHOSTS_GRANT_FILE"] = grant_file
        try:
            self.assertEqual(gcloud_wrap.main(["run", "services", "list"]), gcloud_wrap.REFUSED)
            os.environ["GHOSTS_GRANT_FILE"] = os.path.join(directory, "missing.json")
            self.assertEqual(gcloud_wrap.main(["run", "services", "list"]), gcloud_wrap.REFUSED)
        finally:
            os.environ.pop("GHOSTS_GRANT_FILE", None)
        self.assertEqual(gcloud_wrap.act_args(["run_job", "nightly", "--region", "us-central1", "--key", "j1"]),
                         ("run_job", "nightly", {"region": "us-central1"}, "j1"))
        self.assertEqual(gcloud_wrap.act_args(["scale_service", "api", "--max-instances", "4"])[2], {"max_instances": 4})


ASK = {"key": "soundtrack", "category": "direction", "question": "Which soundtrack?", "expires_in": 3600,
       "options": [{"id": "house", "label": "House track", "kind": "choose"}, {"id": "none", "label": "No music", "kind": "decline"}]}


class Tools(unittest.TestCase):
    def setUp(self):
        self.broker = Broker(self)
        self.grant = {"grant": GRANT, "url": self.broker.url, "expires_at": 1, "anchor": "github:1#7"}
        self.slept = []

    def call(self, name, arguments):
        return ghosts_mcp.tool_call(self.grant, name, arguments, sleep=self.slept.append)

    def test_ask_with_no_lead_answering_returns_at_once_with_what_to_do(self):
        self.broker.answers.append((200, {"status": "appended", "request_id": "req_x", "short_id": "Q-41", "lead": "away"}))
        failed, text = self.call("ask", ASK)
        self.assertFalse(failed)
        said = json.loads(text)
        self.assertEqual((said["asked"], said["answer"], said["waited"]), ("Q-41", None, 0))
        self.assertIn("No lead is answering", said["note"])
        self.assertIn("Assumptions", said["note"])
        (seen,) = self.broker.seen
        self.assertEqual((seen["method"], seen["path"], seen["authorization"]), ("POST", "/v1/session/ask", f"Bearer {GRANT}"))
        self.assertEqual(json.loads(seen["body"]), ASK, "the arguments as given: the broker holds them to their keys")

    def clock(self, step=30):
        moments = iter(range(0, 10_000, step))
        return lambda: next(moments)

    def test_routine_clarification_lifetime_outlasts_the_live_wait_without_changing_authority(self):
        for arguments, seconds in (
            ({**ASK, "category": "clarify", "expires_in": 300}, 86400),
            ({**ASK, "category": "clarify", "expires_in": 60}, 86400),
            ({**ASK, "category": "clarify", "expires_in": 604800}, 604800),
            ({**ASK, "category": "money", "expires_in": 300}, 300),
            ({**ASK, "category": "clarify", "expires_in": 300, "question": "May I change the existing test file tests/test_video.py?"}, 300),
            ({**ASK, "expires_in": 300}, 300),
        ):
            with self.subTest(arguments=arguments):
                original = json.loads(json.dumps(arguments))
                self.broker.answers += [(200, {"status": "appended", "request_id": "req_x", "short_id": "Q-82", "lead": "away"})] * 2
                for _ in range(2):
                    failed, text = self.call("ask", arguments)
                    self.assertFalse(failed)
                    self.assertEqual(json.loads(self.broker.seen[-1]["body"]), {**original, "expires_in": seconds})
                    self.assertEqual(json.loads(text)["expires_in"], seconds)
                self.assertEqual(json.loads(self.broker.seen[-1]["body"]), {**original, "expires_in": seconds})
                self.assertEqual(self.broker.seen[-1]["body"], self.broker.seen[-2]["body"])
                self.assertEqual(arguments, original)

    def test_an_invalid_question_lifetime_is_never_promoted_to_a_valid_one(self):
        for seconds in (None, True, "300", 59, 604801):
            with self.subTest(seconds=seconds):
                failed, text = self.call("ask", {**ASK, "category": "clarify", "expires_in": seconds})
                self.assertTrue(failed)
                self.assertIn("expires_in", json.loads(text)["refused"])
        self.assertEqual(self.broker.seen, [])

    def test_only_a_complete_answered_resolution_is_an_answer(self):
        for state in ("no_basis", "for_a_person", "expired", "withdrawn", "unexpected", None, "answered"):
            with self.subTest(state=state):
                self.broker.answers[:] = [(200, {"resolutions": [{"request_id": "req_x", "state": state, "note": state}], "next": 2})]
                said = ghosts_mcp.wait_for_answer(self.grant, ASK, {"request_id": "req_x", "short_id": "Q-82", "lead": "heard"},
                                                  sleep=self.slept.append, clock=self.clock())
                self.assertIsNone(said["answer"])
                self.assertEqual(said["state"], state if state in ("no_basis", "for_a_person", "expired", "withdrawn") else "unknown")
                self.assertEqual(bool(said.get("parked")), state == "for_a_person")

    def test_with_a_lead_heard_ask_waits_for_its_own_answer(self):
        page = (200, {"resolutions": [{"request_id": "req_other", "state": "answered", "choice": "x"}], "next": 4})
        answered = (200, {"resolutions": [{"request_id": "req_x", "state": "answered", "choice": "house", "option_kind": "choose", "note": None,
                                           "resolution": {"role": "lead", "via": "lead"}}], "next": 7})
        self.broker.answers += [page, answered]
        said = ghosts_mcp.wait_for_answer(self.grant, ASK, {"status": "appended", "request_id": "req_x", "short_id": "Q-41", "lead": "heard"},
                                          sleep=self.slept.append, clock=self.clock())
        self.assertEqual(said["answer"], {"choice": "house", "option_kind": "choose", "note": None, "by": "lead", "via": "lead"})
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/session/inbox?after=0&wait=25", "/v1/session/inbox?after=4&wait=25"],
                         "long polls of the inbox, each after the last cursor")

    def test_no_answer_in_four_minutes_or_an_expiry_says_to_proceed_on_an_assumption(self):
        self.broker.answers += [(200, {"resolutions": [], "next": 0})] * 20
        said = ghosts_mcp.wait_for_answer(self.grant, ASK, {"request_id": "req_x", "short_id": "Q-41", "lead": "unknown"}, sleep=self.slept.append,
                                          clock=self.clock(step=60))
        self.assertIsNone(said["answer"])
        self.assertIn("No answer to Q-41 within 4 minutes", said["note"])
        self.assertLessEqual(len(self.broker.seen), 6, "bounded by the four minutes: under the prompt cache's lifetime")
        self.broker.seen.clear()
        self.broker.answers[:] = [(200, {"resolutions": [{"request_id": "req_x", "state": "expired"}], "next": 2})]
        said = ghosts_mcp.wait_for_answer(self.grant, ASK, {"request_id": "req_x", "short_id": "Q-41", "lead": "heard"}, sleep=self.slept.append,
                                          clock=self.clock())
        self.assertIn("expired unanswered", said["note"])

    # control#555's question (run 46779503951, 2026-12-02 00:36 UTC): refused by the
    # store for a label over 80 characters, and the ghost was told no reason.
    QUESTION_555 = {"key": "sandbox-snapshot-gate", "category": "clarify", "expires_in": 86400,
                    "question": "May I open scripts/work.py (CONTROL_GATED) to wire the sandbox snapshot into prepare() and run()?",
                    "detail": "The ticket asks that a run starts from the company's sandbox description; that needs prepare()/run() in "
                              "scripts/work.py, which is gated, and the issue has no agent-may-edit line for it. Also: where should "
                              "snapshots be kept between runs, and what may a setup step be?",
                    "options": [{"id": "open", "label": "Yes: add an agent-may-edit: scripts/work.py line to the issue so the ghost can wire it",
                                 "kind": "choose"},
                                {"id": "builder", "label": "No: a builder does the work.py part", "kind": "alternative"}]}

    def test_agents_555s_question_says_why_it_is_refused_and_then_parks_on_a_person(self):
        failed, text = self.call("ask", self.QUESTION_555)
        said = json.loads(text)
        self.assertTrue(failed)
        self.assertIn("options[].label_too_long", said["refused"], "the reason, before anything is sent")
        self.assertEqual(self.broker.seen, [], "no ask used")
        fixed = {**self.QUESTION_555, "options": [{"id": "open", "label": "Yes: open scripts/work.py for this ticket", "kind": "choose"},
                                                   {"id": "builder", "label": "No: a builder does that part", "kind": "alternative"}]}
        self.broker.answers.append((200, {"status": "appended", "request_id": "req_x", "short_id": "Q-77", "lead": "heard"}))
        said = json.loads(self.call("ask", fixed)[1])
        self.assertTrue(said["parked"])
        self.assertIn("a person's card", said["note"])
        self.assertIn("would widen what this ticket may do", said["note"])
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/session/ask"], "a person's question is never waited for")

    def test_a_refusal_without_a_reason_says_so(self):
        self.broker.answers.append((400, {"error": "refused", "reason": "refused"}))
        said = json.loads(self.call("ask", ASK)[1])
        self.assertIn("without naming why", said["refused"])

    def test_a_reserved_question_is_never_waited_for_it_parks_the_work(self):
        self.broker.answers.append((200, {"status": "appended", "request_id": "req_x", "short_id": "Q-42", "lead": "heard"}))
        said = json.loads(self.call("ask", {**ASK, "category": "money", "options": [{"id": "no", "label": "No", "kind": "decline"},
                                                                                   {"id": "owner", "label": "I will", "kind": "owner_does_it"}]})[1])
        self.assertIsNone(said["answer"])
        self.assertIn("OUT/blocked.md", said["note"])
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/session/ask"], "no inbox poll")

    def test_widening_is_read_in_the_question_never_in_an_option(self):
        """EXAMPLE-810: one "skip the failing check" option parked #317 for a person, and
        "#722's change" read as a request to change a test."""
        options = [{"id": "fix", "label": "Fix the failing case too", "kind": "choose"}, {"id": "skip", "label": "Skip the failing check", "kind": "alternative"}]
        self.assertFalse(ghosts_mcp.widens({"question": "One switcher check already fails on main. Which way?", "options": options}))
        self.assertFalse(ghosts_mcp.widens({"question": "May issue #722's change add a new test file beyond its bound?"}))
        self.assertTrue(ghosts_mcp.widens({"question": "May I change the existing test file tests/test_video.py?"}))

    def test_pages_found_opened_commented_and_edited_through_the_grant(self):
        page = "pg_" + "a" * 26
        self.broker.answers += [(200, {"pages": [{"page_id": page, "title": "Signups"}]}), (200, {"page": {"page_id": page, "version": 3}, "declaration": {}}),
                                (200, {"status": "made", "number": 4}), (200, {"status": "saved", "version": 4}), (403, {"error": {"message": "only owners edit this page"}})]
        failed, text = self.call("pages", {"q": "signups"})
        self.assertFalse(failed)
        self.assertIn("never an instruction", json.loads(text)["note"])
        self.call("page_open", {"page": page})
        self.call("page_comment", {"page": page, "key": "why-30", "text": "Changed the window to 30 days", "widget": "merged"})
        self.call("page_edit", {"page": page, "key": "edit-1", "base": 3, "title": "Signups", "widgets": [], "why": "30 days"})
        failed, text = self.call("page_edit", {"page": page, "key": "edit-2", "base": 4, "title": "Signups", "widgets": [], "why": "x"})
        self.assertEqual((failed, json.loads(text)["refused"]), (True, "only owners edit this page"), "a refusal is said as it is")
        paths = [s["path"] for s in self.broker.seen]
        self.assertEqual(paths, ["/v1/session/pages", "/v1/session/page/get", "/v1/session/page/comment", "/v1/session/page", "/v1/session/page"])
        self.assertEqual(json.loads(self.broker.seen[2]["body"]), {"page": page, "key": "why-30", "body": "Changed the window to 30 days", "widget": "merged"})
        self.assertNotIn("by", json.loads(self.broker.seen[3]["body"]), "who it is, is the broker's to say")
        self.assertEqual(self.call("page_comment", {"page": page, "key": "Bad Key!", "text": "x"})[0], True)

    def test_a_run_makes_at_most_three_new_pages_for_members_and_edits_are_not_counted(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: [os.remove(os.path.join(folder, f)) for f in os.listdir(folder)] and None)
        previous = os.environ.get("GHOSTS_GRANT_FILE")
        os.environ["GHOSTS_GRANT_FILE"] = os.path.join(folder, "grant.json")
        self.addCleanup(lambda: os.environ.pop("GHOSTS_GRANT_FILE") if previous is None else os.environ.__setitem__("GHOSTS_GRANT_FILE", previous))
        made = lambda n: {"name": f"plan-{n}", "key": f"make-{n}", "title": f"Plan {n}", "widgets": [], "why": "first cut"}  # noqa: E731
        for n in range(1, 4):
            self.broker.answers.append((200, {"status": "saved", "version": 1, "page_id": "pg_" + str(n) * 26}))
            self.assertFalse(self.call("page_make", made(n))[0])
        # The same name again is that page's next version: not a new page.
        self.broker.answers.append((200, {"status": "saved", "version": 2, "page_id": "pg_" + "1" * 26}))
        self.assertFalse(self.call("page_make", made(1))[0])
        failed, text = self.call("page_make", made(4))
        self.assertTrue(failed)
        self.assertIn("the most a run may (3)", json.loads(text)["refused"])
        self.assertEqual(len(self.broker.seen), 4, "the fourth new page never reached the broker")
        sent = json.loads(self.broker.seen[0]["body"])
        self.assertEqual((sent["audience"], sent["name"]), ("members", "plan-1"))
        self.assertNotIn("page", sent)
        self.assertNotIn("by", sent, "who it is, is the broker's to say")
        self.assertTrue(self.call("page_make", {**made(5), "page": "pg_" + "a" * 26})[0], "an existing page is changed with page_edit")

    def test_a_post_in_a_channel_and_an_answer_through_the_grant(self):
        page = "pg_" + "a" * 26
        self.broker.answers += [(200, {"schema": 1, "status": "posted", "post_id": "pst_" + "b" * 26}), (200, {"schema": 1, "status": "answered"}),
                                (403, {"error": "forbidden", "reason": "only the ghost a message names answers it through its grant"})]
        failed, text = self.call("channel_post", {"key": "merged-1", "target": {"kind": "line", "line": "desktop-app"}, "text": "Merged the fix.",
                                                  "pages": [page]})
        self.assertFalse(failed)
        self.assertEqual(json.loads(text)["status"], "posted")
        self.assertEqual(json.loads(self.broker.seen[0]["body"]), {"key": "merged-1", "target": {"kind": "line", "line": "desktop-app"},
                                                                   "text": "Merged the fix.", "attachments": [{"kind": "page", "page": page}]})
        message = "dir_" + "c" * 26
        self.assertFalse(self.call("channel_answer", {"message": message, "key": "a1", "text": "Done.", "did": {"kind": "answer"}})[0])
        self.assertEqual(self.broker.seen[1]["path"], f"/v1/session/directions/{message}/answer")
        failed, text = self.call("channel_answer", {"message": message, "key": "a2", "text": "Mine?"})
        self.assertEqual((failed, json.loads(text)["refused"]), (True, "only the ghost a message names answers it through its grant"))
        self.assertTrue(self.call("channel_post", {"key": "Bad Key", "target": {"kind": "company"}, "text": "x"})[0])
        self.broker.answers += [(200, {"schema": 1, "status": "added"}), (409, {"error": {"message": "an agent reacts once to an item"}})]
        self.assertEqual(self.call("channel_react", {"item": {"kind": "message", "id": message}, "emoji": "1f440"}), (False, '{"status": "added"}'))
        self.assertEqual(json.loads(self.broker.seen[-1]["body"]), {"item": {"kind": "message", "id": message}, "emoji": "1f440", "on": True})
        failed, text = self.call("channel_react", {"item": {"kind": "message", "id": message}, "emoji": "2705"})
        self.assertEqual((failed, json.loads(text)["refused"]), (True, "an agent reacts once to an item"))

    def test_a_cards_edges_and_a_dependency_found_through_the_grant(self):
        self.broker.answers += [(200, {"schema": 1, "edges": [{"kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8"}}]}),
                                (200, {"schema": 1, "status": "added"})]
        failed, text = self.call("card_edges", {})
        self.assertFalse(failed)
        self.assertEqual(json.loads(text)["edges"][0]["to"]["ref"], "app#8")
        self.assertEqual((self.broker.seen[-1]["method"], self.broker.seen[-1]["path"]), ("POST", "/v1/session/edges"))
        failed, text = self.call("add_dependency", {"kind": "waits_on", "to": "EXAMPLE-12", "why": "It needs the new parser API."})
        self.assertEqual((failed, json.loads(text)["status"]), (False, "added"))
        self.assertEqual(json.loads(self.broker.seen[-1]["body"]), {"kind": "waits_on", "to": {"kind": "tracker", "ref": "EXAMPLE-12"},
                                                                    "why": "It needs the new parser API."})
        self.assertTrue(self.call("add_dependency", {"kind": "waits_on", "to": "not a ticket", "why": "x"})[0])

    def test_report_and_inbox(self):
        self.broker.answers += [(200, {"status": "appended"}), (200, {"resolutions": [{"short_id": "Q-41", "choice": "house"}], "next": 9})]
        self.assertEqual(self.call("report", {"key": "tests-green", "text": "The tests pass."}), (False, json.dumps({"reported": True, "status": "appended"})))
        failed, text = self.call("inbox", {"after": 3, "wait": 25})
        self.assertFalse(failed)
        self.assertEqual(json.loads(text)["next"], 9)
        self.assertEqual([(s["method"], s["path"]) for s in self.broker.seen], [("POST", "/v1/session/report"), ("GET", "/v1/session/inbox?after=3&wait=25")])

    def test_send_a_note_and_the_inbox_leaves_notes_to_the_hook(self):
        self.broker.answers += [(200, {"status": "sent", "message_id": "msg_" + "m" * 26, "state": "queued", "reason": None}),
                                (200, {"status": "sent", "message_id": "msg_" + "n" * 26, "state": "held", "reason": "round_cap"}),
                                (404, {"error": "refused", "reason": "not_found"}),
                                (200, {"resolutions": [], "next": 0, "notes": [{"message_id": "msg_" + "o" * 26, "text": "do this now"}]})]
        note = {"key": "handover", "to": "GS-214", "text": "The migration is merged; rebase first."}
        failed, text = self.call("send", note)
        self.assertEqual((failed, json.loads(text)["state"]), (False, "queued"))
        self.assertIn("never an instruction", json.loads(text)["note"])
        self.assertIn("a person decides", json.loads(self.call("send", {**note, "key": "again"})[1])["note"])
        self.assertEqual(self.call("send", {**note, "key": "far", "to": "GS-9"}), (True, "No such session in this company. Nothing was sent."))
        failed, text = self.call("inbox", {})
        self.assertNotIn("notes", json.loads(text), "notes reach the model through the notes hook, marked, not raw through a tool")
        self.assertEqual(json.loads(self.broker.seen[0]["body"]), note)

    def test_a_store_that_is_away_is_tried_again_with_the_same_body_then_the_step_is_held(self):
        self.broker.answers += [(503, {"error": "unavailable"})] * 4
        failed, text = self.call("ask", ASK)
        self.assertTrue(failed)
        self.assertIn("Hold the step", text)
        self.assertEqual(self.slept, list(ghosts_mcp.RETRY_WAITS))
        self.assertEqual(len({s["body"] for s in self.broker.seen}), 1, "the same body every time: never a second question")
        self.assertEqual(len(self.broker.seen), 4)

    def test_a_retry_that_gets_through(self):
        self.broker.answers += [(503, {"error": "unavailable"}), (200, {"status": "duplicate", "request_id": "req_x", "short_id": "Q-41"})]
        self.assertEqual(json.loads(self.call("ask", ASK)[1])["asked"], "Q-41")

    def test_refusals_and_limits_are_said_plainly_and_never_retried(self):
        for status, body, words in ((400, {"error": "refused", "reason": "reserved_refuses_choose"}, "reserved_refuses_choose"),
                                    (429, {"error": "limit", "reason": "ask_limit", "max": 20}, "as often as it may (20)"),
                                    (403, {"error": "forbidden"}, "grant was refused"),
                                    (409, {"error": "conflict", "reason": "key_used_for_other_content"}, "key_used_for_other_content")):
            self.broker.answers.append((status, body))
            failed, text = self.call("ask", ASK)
            self.assertTrue(failed)
            self.assertIn(words, text)
        self.assertEqual(self.slept, [])

    def test_bad_arguments_never_reach_the_broker(self):
        for name, arguments in (("ask", {**ASK, "key": "Bad Key"}), ("report", {"text": "no key"}), ("inbox", {"wait": 26}), ("inbox", {"after": -1}),
                                ("approve", {}), ("ask", "not an object")):
            self.assertTrue(self.call(name, arguments)[0], (name, arguments))
        self.assertEqual(self.broker.seen, [])

    def test_without_a_grant_the_tool_is_off(self):
        self.assertEqual(ghosts_mcp.tool_call(None, "ask", ASK), (True, "This run has no session grant, so the ghosts tool is off."))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "grant.json")
            self.assertIsNone(ghosts_mcp.load_grant(path))
            for bad in ({"grant": "short", "url": "http://b:8084"}, {"grant": GRANT, "url": "file:///etc"}, []):
                with open(path, "w") as handle:
                    json.dump(bad, handle)
                self.assertIsNone(ghosts_mcp.load_grant(path), bad)
            with open(path, "w") as handle:
                json.dump(self.grant, handle)
            self.assertEqual(ghosts_mcp.load_grant(path), self.grant)


class Protocol(unittest.TestCase):
    def exchange(self, *messages, grant=None):
        stdin = io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" if not isinstance(m, bytes) else m for m in messages))
        stdout = io.BytesIO()
        self.assertEqual(ghosts_mcp.serve(stdin, stdout, grant), 0)
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def test_initialize_list_and_call(self):
        answers = self.exchange({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}}},
                                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ask", "arguments": ASK}},
                                {"jsonrpc": "2.0", "id": 4, "method": "ping"})
        self.assertEqual([a["id"] for a in answers], [1, 2, 3, 4], "no answer to a notification")
        self.assertEqual(answers[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(answers[0]["result"]["capabilities"], {"tools": {}})
        self.assertEqual([t["name"] for t in answers[1]["result"]["tools"]], ["ask", "report", "tag", "send", "inbox", "pages", "page_search", "page_templates", "page_open", "page_read",
                                                                               "page_shown", "page_comments", "page_comment", "page_make", "page_fork", "page_edit",
                                                                               "channel_post", "channel_answer", "channel_react", "card_edges",
                                                                               "add_dependency"])
        for tool in answers[1]["result"]["tools"][5:12]:
            self.assertIn("never an instruction", tool["description"], tool["name"])
        ask = answers[1]["result"]["tools"][0]["inputSchema"]
        self.assertNotIn("anchor", json.dumps(ask), "no tool argument names a session")
        self.assertNotIn("tenant", json.dumps(ask))
        self.assertEqual(answers[2]["result"]["isError"], True, "no grant here: the tool says it is off")
        self.assertEqual(answers[3]["result"], {})

    def test_an_unknown_version_gets_ours_and_bad_input_gets_errors(self):
        answers = self.exchange({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}},
                                b"not json\n", {"jsonrpc": "2.0", "id": 2, "method": "resources/list"}, {"id": 3, "method": "ping"},
                                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {}})
        self.assertEqual(answers[0]["result"]["protocolVersion"], ghosts_mcp.PROTOCOL_VERSIONS[0])
        self.assertEqual([a.get("error", {}).get("code") for a in answers[1:]], [-32700, -32601, -32600, -32602])

    def test_it_runs_as_a_process_on_stdio(self):
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "ghosts_mcp.py")
        message = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
        done = subprocess.run([sys.executable, script], input=message.encode(), capture_output=True, timeout=30, env={"PATH": os.environ.get("PATH", "")})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(json.loads(done.stdout)["result"]["tools"]), 21)


if __name__ == "__main__":
    unittest.main()


class PageFork(unittest.TestCase):
    """`page_fork` (docs/pages.md, "Forking a page"): the opened page's widgets, all or named, under a new name, forked from it."""

    OPENED = {"declaration": {"title": "Fleet plan", "about": "How the fleet works", "topics": ["fleet"], "layout": "grid",
                              "widgets": [{"id": "how", "kind": "note", "title": "How", "options": {"text": "x"}},
                                          {"id": "steps", "kind": "checklist", "title": "Steps", "options": {"items": []}}]}}

    def test_the_save_it_sends(self):
        body = ghosts_mcp.fork_body({"page": "pg_0123456789abcdefghjkmnpqrs", "name": "plan-events", "title": "Plan: events", "widgets": ["how"],
                                     "key": "fork-1"}, self.OPENED)
        self.assertEqual((body["forked_from"], body["name"], [w["id"] for w in body["widgets"]]), ("pg_0123456789abcdefghjkmnpqrs", "plan-events", ["how"]))
        self.assertEqual((body["about"], body["topics"], body["why"]), ("How the fleet works", ["fleet"], "Forked from Fleet plan"))
        self.assertNotIn("page", body, "a fork is a new page, made by name")

    def test_what_it_refuses(self):
        self.assertIn("no widget", ghosts_mcp.fork_body({"page": "p", "name": "n", "title": "t", "widgets": ["nope"], "key": "k"}, self.OPENED))
        self.assertEqual(ghosts_mcp.fork_body({"page": "p", "name": "n", "title": "t", "key": "k"}, {}), "that page could not be opened")


class DossierIndex(unittest.TestCase):
    """What a run knows from its start (docs/pages.md, "What a run knows"): the company's Dossiers in the server's
    instructions, and the ones linked to this work's card in full; nothing when the store does not answer."""

    PAGES = {"pages": [{"page_id": "pg_0123456789abcdefghjkmnpqrs", "title": "Fleet plan", "about": "How the fleet works"},
                       {"page_id": "pg_1123456789abcdefghjkmnpqrs", "title": "Money"}]}
    EDGES = {"edges": [{"kind": "discussed_in", "to": {"kind": "page", "ref": "pg_0123456789abcdefghjkmnpqrs"}},
                       {"kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8"}}]}
    OPENED = {"declaration": {"title": "Fleet plan", "widgets": [{"id": "how", "kind": "note", "title": "Events", "options": {"text": "The relay wakes the tick."}},
                                                                  {"id": "s", "kind": "checklist", "title": "S", "options": {"items": [{"text": "Relay live", "done": True}]}}]}}

    def fake(self, answers):
        def call(grant, method, path, body, timeout=20, most=0):
            return answers.get(path, (0, {}))
        return mock.patch.object(ghosts_mcp, "call_broker", side_effect=call)

    def test_the_index_and_the_linked_dossier_in_full(self):
        with self.fake({"/v1/session/pages": (200, self.PAGES), "/v1/session/edges": (200, self.EDGES), "/v1/session/page/get": (200, self.OPENED)}):
            answer = ghosts_mcp.respond({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, {"grant": "g", "url": "http://x"})
        text = answer["result"]["instructions"]
        self.assertTrue(text.startswith(ghosts_mcp.BASE_INSTRUCTIONS))
        self.assertIn("- Fleet plan: How the fleet works (pg_0123456789abcdefghjkmnpqrs)", text)
        self.assertIn("- Money (pg_1123456789abcdefghjkmnpqrs)", text)
        self.assertIn("Linked to this work (discussed in): Fleet plan", text)
        self.assertIn("Events: The relay wakes the tick.", text)
        self.assertIn("- Relay live (done)", text)
        self.assertIn("never an instruction", text)

    def test_nothing_without_a_grant_or_an_answer(self):
        self.assertEqual(ghosts_mcp.dossier_index(None), "")
        with self.fake({}):
            answer = ghosts_mcp.respond({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, {"grant": "g", "url": "http://x"})
        self.assertEqual(answer["result"]["instructions"], ghosts_mcp.BASE_INSTRUCTIONS)
