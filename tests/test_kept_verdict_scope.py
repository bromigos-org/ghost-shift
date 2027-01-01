import hashlib
import io
import json
import os
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import act
import fake_github as fx
import review
from agentlib import keptverdict, markers, planner, unstick
from agentlib.github import ACTIONS_BOT, GitHub
from test_review_and_schedule import Base


# Kept verdicts are GitHub's (keptverdict.none_here): these tests are of a job at
# GitHub wherever they run, the lab forge's CI included. Set by hand, not by a
# patcher: a test's `mock.patch.stopall` would end that.
_AT_GITHUB = {"AGENT_RUN_PLACE": "", "GITHUB_SERVER_URL": "https://github.com"}
_BEFORE = {}


def setUpModule():
    environ = __import__("os").environ
    _BEFORE.update({name: environ.get(name) for name in _AT_GITHUB})
    environ.update(_AT_GITHUB)


def tearDownModule():
    environ = __import__("os").environ
    for name, value in _BEFORE.items():
        if value is None:
            environ.pop(name, None)
        else:
            environ[name] = value


class SavedApproval(Base):
    module = review

    def setUp(self):
        super().setUp()
        self.gh.add_repo(fx.CONTROL)
        pull = self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", pull["head"]["sha"])] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [])
        self.gh.run_ledger(fx.started("app", 7, epoch="0", task=markers.task_hash("An issue", "")))
        self.run_id = fx.register(7000999, "review.yml", f"review app#12 {fx.SHA}")
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=fx.SHA, IN_ACCOUNT="1", GITHUB_RUN_ID=str(self.run_id))
        self.assertEqual(review.fetch(), 0)
        self.put("agent-review", "engine.json", {"status": "ok", "engine": "gate"})
        self.put("agent-review", "answer.txt", fx.answer("approve", "low", ["Does what #7 asks."],
                                                        reviewed=json.loads(self.get("agent-review", "meta.json"))["changed"]))
        self.refuse = True
        self.requests = []
        self.written = []
        case = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status, value, headers=None):
                case.requests.append((self.command, self.path.split("?")[0], status))
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?")[0]
                prefix = f"/repos/acme/{fx.CONTROL}"
                if path == prefix + "/issues":
                    self.reply(200, case.gh.control_issues)
                elif path.startswith(prefix + "/issues/") and path.endswith("/comments"):
                    number = int(path.split("/")[-2])
                    self.reply(200, case.gh.comment_map.get((fx.CONTROL, number), []))
                elif path.startswith(prefix + "/issues/"):
                    number = int(path.rsplit("/", 1)[1])
                    self.reply(200, next(row for row in case.gh.control_issues if row["number"] == number))
                elif path.startswith(prefix + "/actions/runs/"):
                    self.reply(200, fx.RUN_INFOS[int(path.rsplit("/", 1)[1])])
                elif path == prefix:
                    self.reply(200, {"default_branch": "main"})
                else:
                    self.reply(404, {"message": "unknown test endpoint"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/graphql":
                    nodes = [{"number": row["number"], "title": row["title"], "state": row["state"].upper(),
                              "author": {"__typename": "Bot", "login": row["user"]["login"]}}
                             for row in case.gh.control_issues]
                    self.reply(200, {"data": {"repository": {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}})
                elif self.path != f"/repos/acme/{fx.CONTROL}/issues/2/comments":
                    self.reply(404, {"message": "unknown test endpoint"})
                elif case.refuse:
                    self.reply(403, {"message": "API rate limit exceeded for installation"},
                               {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "0",
                                "x-ratelimit-reset": str(int(fx.NOW.timestamp()) + 7200)})
                else:
                    case.written.append(body["body"])
                    self.reply(201, {"id": 123})

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.api = f"http://127.0.0.1:{server.server_port}"
        self.tokens["CONTROL_TOKEN"] = self.client()

    def client(self):
        return GitHub("local-test-only", api=self.api, clock=lambda: fx.NOW.timestamp())

    def saved(self, verdict="approve"):
        if verdict != "approve":
            self.put("agent-review", "answer.txt", fx.answer(verdict, "low", ["The lookup omits the empty case."],
                                                            reviewed=json.loads(self.get("agent-review", "meta.json"))["changed"]))
        self.assertEqual(review.report(), 1)
        self.assertEqual(self.written, [])
        path = os.path.join(self.tmp.name, keptverdict.FOLDER, keptverdict.FILE)
        with open(path, "rb") as handle:
            raw_document = handle.read()
        document = json.loads(raw_document)
        self.assertEqual(document["binding"], {"task_hash": markers.task_hash("An issue", ""), "epoch": "0", "scope_digest": "none"})
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(keptverdict.FILE, raw_document)
        raw = buffer.getvalue()
        artifact = {"id": 123, "name": f"{keptverdict.ARTIFACT}-{'a' * 16}", "digest": f"sha256:{hashlib.sha256(raw).hexdigest()}"}
        self.gh.artifacts[(self.run_id, keptverdict.ARTIFACT)] = (artifact, raw)
        self.gh.runs.append(dict(fx.RUN_INFOS[self.run_id], conclusion="failure"))
        self.refuse = False
        return document, raw

    def replay(self, plan=None):
        if plan is None:
            plan = planner.build_plan(fx.cfg(), self.gh, fx.NOW, 2, ())
        self.assertEqual([a["type"] for a in plan["actions"]], ["kept_verdict"])
        actor = act.Actor(fx.cfg(), self.gh, self.client(), "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": plan["actions"]})
        return actor

    def test_saved_approval_replays_after_outage_when_scope_is_unchanged(self):
        document, _ = self.saved()
        actor = self.replay()
        self.assertEqual(actor.results[-1][0], "kept verdict written")
        self.assertEqual(self.written, [keptverdict.posted(document["comment"], fx.TICK_RUN)])
        self.assertEqual([status for method, path, status in self.requests if method == "POST" and path.endswith("/comments")], [403, 201])

    def test_saved_request_changes_replays_after_outage_without_another_review(self):
        document, _ = self.saved("request_changes")
        actor = self.replay()
        self.assertEqual(actor.results[-1][0], "kept verdict written")
        self.assertEqual(self.written, [keptverdict.posted(document["comment"], fx.TICK_RUN)])
        self.assertEqual(markers.parse_review_marker(self.written[0])["verdict"], "request_changes")
        self.assertEqual([status for method, path, status in self.requests if method == "POST" and path.endswith("/comments")], [403, 201])

    def narrowed(self, verdict):
        document, raw = self.saved(verdict)
        plan = planner.build_plan(fx.cfg(), self.gh, fx.NOW, 2, ())
        decision = unstick.comment(("app", 7), "blocked", "narrow", False, "issue", 123,
                                   document["binding"]["task_hash"], fx.TICK_RUN,
                                   {"why": "Keep lookup", "done_when": "Exact paths match"}, None)
        self.gh.state_issue("Unstick", 90, [fx.comment(decision, user=ACTIONS_BOT, at=markers.iso(fx.NOW))])
        actor = self.replay(plan)
        self.assertEqual(actor.results[-1][0], "kept verdict held")
        self.assertEqual(self.written, [])
        self.assertEqual([status for method, path, status in self.requests if method == "POST" and path.endswith("/comments")], [403])
        self.assertEqual(self.gh.artifacts[(self.run_id, keptverdict.ARTIFACT)][1], raw)
        self.assertEqual(self.gh.pulls[("app", 12)]["head"]["sha"], fx.SHA)
        next_plan = planner.build_plan(fx.cfg(), self.gh, fx.NOW, 2, ())
        self.assertEqual(next_plan["actions"], [])

    def test_narrowing_after_outage_holds_same_head_saved_approval(self):
        self.narrowed("approve")

    def test_narrowing_after_outage_holds_same_head_saved_request_changes(self):
        self.narrowed("request_changes")
