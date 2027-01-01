"""The lab's pins at the forge, the broker's side (forgepins.py; docs/lab-pins.md, "At the forge"): a stand-in
forge that answers as Forgejo 15.0.13 did, GitHub's build reads and the lab's registry.

Run: python3 -m unittest discover -s broker/tests -v
"""

import base64
import json
import os
import re
import sys
import unittest
import urllib.parse
from email.message import Message
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import forgepins as fp  # noqa: E402
import queuepod  # noqa: E402
import test_broker  # noqa: E402
from test_session_grant import SessionCase  # noqa: E402
from test_shift_controller import OWN, FakeApiServer, projected, review_answer  # noqa: E402

ROUND, QUEUE, OTHER = projected("round"), projected("queue"), projected("elsewhere")
A, B, C, TIP = "a" * 40, "b" * 40, "c" * 40, "d" * 40
D1, D2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64
HOME, WORK, STORE = "example-org/lab-infra", "example-org-work/lab-infra", "192.0.2.5:5000"
SOURCES = "sources:\n  - name: lead\n    pins:\n      - {file: helm/lead/values.yaml, style: pair}\n      - {file: scripts/pins/follow.py, style: ref}\n"
AFTER = "after:\n- id: x\n  edits:\n  - file: helm/other/values.yaml\n    old: a\n    new: b\n"
NOON = 1_798_000_000.0                                             # 2026-12-23 04:26 UTC: no dump runs


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Case(SessionCase):
    def setUp(self):
        super().setUp()
        self.business = self.broker.settings.businesses[0].name
        config = {"business": self.business, "repository": HOME, "user": "lab-pins", "store": STORE, "store_url": "http://store:5000", "running": "http://lab-pins/v1/running",
                  "reads": ["example-org/agents"], "round": {"namespace": "lab-pins", "service_account": "pin-round", "audience": "agent-broker-pin-round"}}
        self.config = config
        self.api = FakeApiServer()
        self.api.answers.update({ROUND: review_answer(sa="pin-round", ns="lab-pins", audiences=("agent-broker-pin-round",)),
                                 QUEUE: review_answer(sa="merge-queue", ns="merge-queue", audiences=("agent-broker-queue",)),
                                 OTHER: review_answer(sa="default", ns="lab-pins", audiences=("agent-broker-pin-round",))})
        own = os.path.join(self.dir.name, "own-token")
        with open(own, "w", encoding="utf-8") as handle:
            handle.write(OWN)
        os.makedirs(os.path.join(self.dir.name, "forge", self.business))
        for name, text in (("username", "forge-engine"), ("password", "secretword0123456789abcdef0123456789abcdef")):
            with open(os.path.join(self.dir.name, "forge", self.business, name), "w", encoding="utf-8") as handle:
                handle.write(text)
        desk = self.desk = self.broker.forge_pins
        desk.config = fp.parse_config(json.dumps(config), {self.business})
        desk.rounds = queuepod.QueueDesk(queuepod.QueueConfig(desk.config.rounds.sites, token_file=own), review_send=self.api, clock=self.broker.clock)
        sites = queuepod.parse_queue_config(json.dumps({"businesses": {self.business: {"namespace": "merge-queue", "service_account": "merge-queue", "audience": "agent-broker-queue",
                                                                                       "repositories": ["lab-infra", "agents"], "routes": ["pins_may_land"]}}}), {self.business}).sites
        self.broker.queue_pods = queuepod.QueueDesk(queuepod.QueueConfig(sites, token_file=own), review_send=self.api, clock=self.broker.clock)
        self.now, self.calls_on = NOON, []
        desk.url, desk.forge_dir, desk.fetch, desk.clock, desk.live, desk.github = "http://forge", os.path.join(self.dir.name, "forge"), self.fetch, lambda: self.now, lambda: self.calls_on, self
        self.minted, self.sent, self.mirror, self.work_tip = 0, [], False, TIP
        desk.pause, self.ends_late = lambda seconds: None, 0       # after how many looks the deleted branch's end closes the new change too (0: it was done)
        self.syncs, self.stuck, self.second = 0, 0, 0        # asked to move the working copy; how often that does nothing; how often another was first
        self.files = {"pins/sources.yaml": SOURCES, "pins/after.yaml": AFTER, "helm/lead/values.yaml": "tag: a\n", "helm/other/values.yaml": "a\n", "helm/mine/values.yaml": "x\n", "scripts/pins/follow.py": "#\n"}
        self.pulls, self.issues, self.words, self.branch, self.down = [], [], {}, None, None
        self.said = []                                              # the statuses of commit A, oldest first
        self.store, self.github_answers, self.snap = {}, {}, {}
        self.ancestors = {}                                         # (repo, wanted, commit) -> is it in it, at the forge

    # ---- what the broker asks

    def read_token(self, now):
        self.minted += 1
        return "github-read-token", "2026-12-23T05:00:00Z"

    def fetch(self, url, headers, method="GET", limit=0, direct=True, body=None):
        said = Message()
        parts = urllib.parse.urlsplit(url)
        if self.down and url.startswith(self.down):
            raise OSError("away")
        if parts.netloc == "forge":
            self.assertEqual(headers["Authorization"], "Basic " + base64.b64encode(b"forge-engine:secretword0123456789abcdef0123456789abcdef").decode())
            status, answer = self.forge(method, urllib.parse.unquote(parts.path.removeprefix("/api/v1")), dict(urllib.parse.parse_qsl(parts.query)), json.loads(body) if body else None, headers.get("Sudo", ""))
            return status, said, answer if isinstance(answer, bytes) else json.dumps(answer).encode() if answer is not None else b""
        self.assertNotIn("secretword0123456789abcdef0123456789abcdef", str(headers))
        if parts.netloc == "store:5000":
            self.assertEqual((method, set(headers)), ("HEAD", {"Accept"}))
            found = self.store.get(parts.path)
            if found:
                said["Docker-Content-Digest"] = found
            return (200 if found else 404), said, b""
        if parts.netloc == "lab-pins":
            return 200, said, json.dumps(self.snap).encode()
        if parts.netloc == "api.github.com":
            self.assertEqual((headers["Authorization"], direct, method), ("Bearer github-read-token", False, "GET"))
            found = self.github_answers.get(parts.path + ("?" + parts.query if parts.query else ""), self.github_answers.get(parts.path))
            if found is None:
                return 404, said, b""
            if isinstance(found, str):
                said["Location"] = found
                return 302, said, b""
            return 200, said, json.dumps(found).encode()
        self.assertNotIn("Authorization", headers, "a log's redirect goes without the token")
        return 200, said, self.github_answers[url].encode()

    def forge(self, method, path, query, body, sudo):
        self.sent.append((method, path, sudo, body))
        def pull(p):
            return {"user": {"login": "lab-pins"}, "state": "open", "merged": False, "head": {"ref": "lab-follows-main", "sha": B, "repo": {"full_name": WORK}}, "labels": [], "title": "", "body": "", **p}
        if path == f"/repos/{HOME}":
            return 200, {"default_branch": "master", "mirror": self.mirror}
        if path == "/repos/example-org/agents":
            return 200, {"default_branch": "main", "mirror": False}
        if path == "/repos/example-org/agents/branches/main":
            return 200, {"commit": {"id": TIP}}
        if path in (f"/repos/{HOME}/branches/master", f"/repos/{WORK}/branches/master"):
            return 200, {"commit": {"id": TIP if HOME in path else self.work_tip}}
        if path == f"/repos/{WORK}/sync_fork/master":
            self.assertEqual((method, sudo), ("POST", ""))
            self.syncs += 1
            if self.syncs > self.stuck:
                self.work_tip = TIP
            return (204, None) if self.syncs > self.stuck + self.second else (400, None)
        if path.startswith(f"/repos/{HOME}/contents/"):
            self.assertEqual((method, query["ref"]), ("GET", TIP))
            text = self.files.get(path.split("/contents/")[1])
            return (200, {"type": "file", "sha": "blob", "content": base64.b64encode(text.encode()).decode()}) if text is not None else (404, {"message": ""})
        if path == f"/repos/{HOME}/commits/{A}/statuses":
            self.assertEqual(query["sort"], "oldest")
            at = (int(query["page"]) - 1) * 50
            return 200, self.said[at:at + 50]
        if path == f"/repos/{HOME}/statuses/{A}":
            self.assertEqual((method, sudo), ("POST", ""), "as the engine's account, never the bot's")
            self.said.append({"context": body["context"], "status": body["state"], "description": body["description"], "creator": {"login": "forge-engine"}})
            return 201, {}
        if path == f"/repos/{HOME}/pulls":
            if method == "POST":
                self.pulls.append(pull({"number": 100001 + len(self.pulls), "title": body["title"], "body": body["body"], "created_at": "2026-12-23T04:00:00Z"}))
                return 201, self.pulls[-1]
            return 200, [pull(p) for p in self.pulls if pull(p)["state"] == query["state"]]
        found = re.fullmatch(rf"/repos/{HOME}/(pulls|issues)/(\d+)(/comments|/labels)?", path)
        if found:
            one = next((x for x in (self.pulls if found[1] == "pulls" else self.issues) if x["number"] == int(found[2])), {})
            if found[3] == "/comments":
                if method == "GET":
                    return 200, self.words.get(int(found[2]), [])
                return 201, {}
            if found[3] == "/labels":
                return 200, []
            if method == "PATCH":
                one.update(body)
                return 201, one
            if found[1] == "pulls" and self.ends_late:
                self.ends_late -= 1
                if not self.ends_late:
                    one["state"] = "closed"
            return 200, pull(one) if found[1] == "pulls" else one
        if path == f"/repos/{HOME}/issues":
            if method == "POST":
                self.issues.append({"number": 100900, "user": {"login": "lab-pins"}, **body})
                return 201, self.issues[-1]
            return 200, self.issues
        if path == f"/repos/{HOME}/archive/{TIP}.bundle":
            self.assertEqual((method, sudo), ("GET", "ghost-reviewer"))
            return 200, b"# v2 git bundle\n"
        if path == f"/repos/{WORK}/branches/lab-follows-main":
            if method == "GET":
                return (200, {"commit": {"id": "e" * 40}}) if self.branch else (404, None)
            had, self.branch = self.branch, None
            return (204 if had else 500), None          # as Forgejo 15.0.13 answers
        if path == f"/repos/{WORK}/contents":
            self.assertIsNone(self.branch, "a branch that is there cannot be made")
            self.branch = body
            return 201, {}
        found = re.fullmatch(r"/repos/([\w./-]+)/compare/(\w+)\.\.\.(\w+)", path)
        if found:
            self.assertEqual(sudo, "ghost-reviewer")
            known = self.ancestors.get((found[1], found[3], found[2]))
            return (404, None) if known is None else (200, {"total_commits": 0 if known else 2, "commits": [] if known else [{}, {}]})
        raise AssertionError(f"{method} {path}")

    def ask(self, route, body, token=ROUND):
        return self.broker.handle("POST", route, {"authorization": f"Bearer {token}"} if token else {}, "192.0.2.9", json.dumps({"schema": 1, **body}).encode())[:2]

    def act(self, act, **more):
        return self.ask(fp.ACT_ROUTE, {"act": act, **more})

    def propose(self, files=None, **more):
        return self.act("propose", **{"base": TIP, "title": "Lab follows main: lead", "body": "words", "files": files or {"helm/lead/values.yaml": "tag: b\n"}, **more})

    def writes(self):
        return [(m, p, s) for m, p, s, _ in self.sent if m != "GET"]


class Round(Case):
    def test_a_change_becomes_one_commit_on_its_branch_and_its_pull_request(self):
        status, answer = self.propose({"helm/lead/values.yaml": "tag: b\n", "helm/other/values.yaml": "b\n", "pins/after.yaml": "after: []\n"})
        self.assertEqual((status, answer["number"]), (200, 100001))
        self.assertEqual(self.writes(), [("POST", f"/repos/{WORK}/contents", "lab-pins"), ("POST", f"/repos/{HOME}/pulls", "lab-pins")])
        self.assertEqual((self.branch["branch"], self.branch["new_branch"]), ("master", "lab-follows-main"))
        self.assertEqual([(f["operation"], f["path"], f["sha"], base64.b64decode(f["content"])) for f in self.branch["files"]],
                         [("update", "helm/lead/values.yaml", "blob", b"tag: b\n"), ("update", "helm/other/values.yaml", "blob", b"b\n"), ("update", "pins/after.yaml", "blob", b"after: []\n")])
        self.assertEqual([b["head"] for m, p, _, b in self.sent if (m, p) == ("POST", f"/repos/{HOME}/pulls")], ["example-org-work:lab-follows-main"])

    def test_the_one_before_is_closed_first(self):
        self.propose()
        self.assertEqual(self.propose({"helm/lead/values.yaml": "tag: c\n"})[1]["number"], 100002)
        self.assertEqual([p["state"] for p in self.pulls], ["closed", "open"])

    def test_a_change_the_old_branchs_end_closed_is_opened_again(self):
        """A real 15.0.13 did it, in the second the new one was made, in this account's own name."""
        for looks in (1, 3):
            self.ends_late = looks
            status, made = self.propose()
            self.assertEqual((status, self.pulls[-1]["state"]), (200, "open"))
            self.assertEqual(self.writes()[-1], ("PATCH", f"/repos/{HOME}/pulls/{made['number']}", "lab-pins"))

    def test_a_working_copy_that_moved_meanwhile_is_no_failure(self):
        """The forge says 400 to whoever moves it second, and right after a merge it may not follow at once."""
        for stuck, second, good in ((0, 1, 200), (2, 0, 200), (9, 0, 503)):
            self.work_tip, self.syncs, self.stuck, self.second = A, 0, stuck, second
            self.assertEqual(self.propose()[0], good, (stuck, second))

    def test_a_working_copy_that_is_behind_is_brought_on_by_the_engines_account(self):
        self.work_tip = A
        self.assertEqual(self.propose()[0], 200)
        self.assertEqual(self.writes()[0], ("POST", f"/repos/{WORK}/sync_fork/master", ""))

    def test_what_is_not_the_bots_is_never_pushed(self):
        self.files["pins/after.yaml"] = AFTER + "# - file: helm/mine/values.yaml\n"
        for path, why in (("helm/mine/values.yaml", "not_the_bots_file:"), ("pins/sources.yaml", "not_the_bots_file:"), ("scripts/pins/follow.py", "not_the_bots_file:"),
                          (".forgejo/workflows/a.yml", "not_the_bots_file:")):
            status, answer = self.propose({"helm/lead/values.yaml": "tag: b\n", path: "y\n"})
            self.assertEqual((status, answer["why"]), (503, why + path))
        del self.files["helm/other/values.yaml"]
        self.assertEqual(self.propose({"helm/other/values.yaml": "b\n"})[1]["why"], "no_such_file:helm/other/values.yaml")
        self.assertEqual(self.propose({"helm/lead/values.yaml": "tag: a\n"})[1]["why"], "nothing_changes")
        for files in ({}, {"../x": "y"}, {"helm/lead/values.yaml": 1}, {"a/../../x": "y"}, {"helm/lead/values.yaml": "x" * (fp.MAX_TEXT + 1)}):
            self.assertEqual(self.act("propose", base=TIP, title="Lab follows main: x", body="b", files=files)[0], 400, str(files)[:50])
        for more in (dict(title="Something else"), dict(title="Lab follows main: a\nb"), dict(base="master"), dict(body=None), dict(branch="master")):
            self.assertEqual(self.propose(**more)[0], 400, more)
        self.assertEqual(self.writes(), [])

    def test_only_onto_main_as_it_is_and_only_where_main_lives_at_the_forge(self):
        self.assertEqual(self.propose(base=A), (503, {"error": "unavailable", "why": "main_moved"}))
        self.mirror = True
        for asked in (self.propose(), self.act("look"), self.act("ticket", title="t", body="b"), self.act("close", number=1, comment="c")):
            self.assertEqual(asked[1]["why"], "not_home")
        self.assertEqual(self.writes(), [])

    def test_the_repositorys_history_up_to_one_commit(self):
        self.assertEqual(self.ask(fp.READ_ROUTE, {"from": "history", "path": TIP}), (200, b"# v2 git bundle\n"))
        for more in ({"path": "master"}, {"path": TIP + "/../x"}, {"path": TIP, "params": {}}, {}):
            self.assertEqual(self.ask(fp.READ_ROUTE, {"from": "history", **more})[0], 400, more)
        for token in (QUEUE, OTHER, None):
            self.assertEqual(self.ask(fp.READ_ROUTE, {"from": "history", "path": TIP}, token)[0], 403)

    def test_no_other_pod_and_nothing_without_a_configuration(self):
        for token in (None, QUEUE, OTHER, projected("nobody"), "x"):
            for route in (fp.ACT_ROUTE, fp.READ_ROUTE):
                self.assertEqual(self.ask(route, {"act": "look"}, token)[0], 403, token)
        self.assertEqual(self.ask(fp.LAND_ROUTE, {}, ROUND)[0], 403)
        self.api.down = True
        self.desk.rounds._reviewed.clear()
        self.assertEqual(self.act("look")[0], 503)
        self.assertEqual(self.broker.handle("GET", fp.ACT_ROUTE, {}, "192.0.2.9", b"")[0], 405)
        self.desk.config = None
        self.assertEqual(self.act("look")[0], 404)
        self.assertEqual(self.sent, [])

    def test_a_look_says_how_the_last_ones_ended(self):
        self.pulls = [{"number": 1, "state": "closed", "merged": True}, {"number": 2, "state": "closed", "body": "b"}, {"number": 3, "state": "closed", "user": {"login": "somebody"}},
                      {"number": 4, "state": "open", "created_at": "2026-12-23T04:00:00Z"}, {"number": 5, "state": "open", "head": {"ref": "agent/issue-1", "repo": {"full_name": WORK}}}]
        self.words[2] = [{"user": {"login": "forge-queue"}, "body": 'Not landed\n\n<!-- forge-main {"op": "closed", "why": "the lab\'s checks failed twice on it"} -->'},
                         {"user": {"login": "lab-pins"}, "body": '<!-- forge-main {"why": "mine"} -->'}]
        self.issues = [{"number": 9, "user": {"login": "lab-pins"}, "title": "t", "body": "b"}, {"number": 10, "user": {"login": "x"}}]
        found = self.act("look")[1]
        self.assertEqual((found["base"], found["tip"]), ("master", TIP))
        self.assertEqual([(p["number"], p["merged"], p["why"]) for p in found["closed"]], [(1, True, ""), (2, False, "the lab's checks failed twice on it")])
        self.assertEqual(([p["number"] for p in found["open"]], [i["number"] for i in found["tickets"]]), ([4], [9]))

    def test_it_closes_and_files_only_its_own(self):
        self.pulls = [{"number": 4}, {"number": 5, "user": {"login": "somebody"}}]
        self.issues = [{"number": 9, "user": {"login": "lab-pins"}}, {"number": 10, "user": {"login": "x"}}]
        self.assertEqual(self.act("close", number=4, comment="c")[0], 200)
        self.assertEqual(self.act("ticket_done", number=9, comment="c")[0], 200)
        self.assertEqual((self.pulls[0]["state"], self.issues[0]["state"]), ("closed", "closed"))
        self.assertEqual(self.act("ticket", title="t", body="b"), (200, {"schema": 1, "number": 100900}))
        self.assertEqual(self.sent[-1], ("POST", f"/repos/{HOME}/issues/100900/labels", "", {"labels": ["bug", "agent-ready"]}))
        before = len(self.writes())
        self.assertEqual(self.act("close", number=5, comment="c")[1]["why"], "not_its_own")
        self.assertEqual(self.act("ticket_done", number=10, comment="c")[1]["why"], "not_its_own")
        for more in (dict(number=True, comment="c"), dict(number=4, comment=""), dict(number=4), dict(number=4, comment="c", branch="x")):
            self.assertEqual(self.act("close", **more)[0], 400)
        self.assertEqual(self.act("merge", number=4)[0], 400)
        self.assertEqual(len(self.writes()), before)

    def test_it_says_what_the_lab_made_of_a_commit(self):
        """The engine calls a change live by these (agentlib/shipping.py), so each is the lab's round's and of a commit of main."""
        self.ancestors[HOME, A, TIP] = True
        row = lambda context, state="success", said="runs the pin": {"context": context, "state": state, "said": said}  # noqa: E731
        says = lambda *rows, commit=A, comment="": self.act("says", commit=commit, rows=list(rows), comment=comment)  # noqa: E731
        self.assertEqual(says(row("lab/running"), row("lab/running/lead", "pending", "rolling\n to it")), (200, {"schema": 1, "written": 2}))
        self.assertEqual([(s["context"], s["status"], s["description"]) for s in self.said], [("lab/running", "success", "runs the pin"), ("lab/running/lead", "pending", "rolling to it")])
        self.assertEqual(says(row("lab/running"), row("lab/running/lead"))[1]["written"], 1, "what is said already is not said again")
        self.said.append({"context": "lab/running", "status": "failure", "description": "x", "creator": None})
        self.said.append({"context": "lab/running", "status": "failure", "description": "x", "creator": {"login": "somebody"}})
        self.assertEqual(says(row("lab/running"))[1]["written"], 0, "another's word is neither its own nor in its way")
        self.said[:0] = [{"context": f"c{n}", "status": "success", "description": "", "creator": None} for n in range(60)]
        self.assertEqual(says(row("lab/running"))[1]["written"], 0, "on every page")
        before = len(self.writes())
        for bad in (row("Lab checks / validate (lab) (push)"), row("lab/running/"), row("lab/verify/x"), row("lab/running", "warning"), {"context": "lab/running", "state": "success"},
                    {**row("lab/running"), "target_url": "x"}, "x"):
            self.assertEqual(says(bad)[0], 400, bad)
        self.assertEqual((says()[0], says(row("lab/running"), row("lab/running"))[0], says(row("lab/running"), commit="master")[0]), (400, 400, 400))
        self.assertEqual(says(row("lab/verify"), commit=B)[1]["why"], "forge_404")
        self.ancestors[HOME, B, TIP] = False
        self.assertEqual(says(row("lab/verify"), commit=B)[1]["why"], "not_on_main")
        self.mirror = True
        self.assertEqual(says(row("lab/running", "failure"))[1]["why"], "not_home")
        self.assertEqual(self.act("says", commit=A, rows=[row("lab/running")])[0], 400)
        self.assertEqual(self.ask(fp.ACT_ROUTE, {"act": "says", "commit": A, "rows": [row("lab/running")], "comment": ""}, QUEUE)[0], 403, "the round's pod alone")
        self.assertEqual(len(self.writes()), before)

    def test_the_labs_last_word_is_told_once_on_the_change_that_landed(self):
        self.ancestors[HOME, A, TIP] = True
        self.pulls = [{"number": 7, "state": "closed", "merged": True, "merge_commit_sha": B, "user": {"login": "x"}}, {"number": 8, "state": "closed", "merged": True, "merge_commit_sha": A, "user": {"login": "x"}}]
        says = lambda state: self.act("says", commit=A, rows=[{"context": "lab/verify", "state": state, "said": state}], comment="1 of 1 passed")[1]["written"]  # noqa: E731
        told = lambda: [(p, s, b["body"]) for m, p, s, b in self.sent if m == "POST" and p.endswith("/comments")]  # noqa: E731
        self.assertEqual((says("pending"), told()), (1, []))
        self.assertEqual((says("success"), says("success")), (1, 0))
        self.assertEqual(told(), [(f"/repos/{HOME}/issues/8/comments", "lab-pins", "1 of 1 passed")])

    def test_what_it_reads_of_github_and_the_forge(self):
        path = "/repos/example-org/agents/actions/workflows/lead.yml/runs"
        self.github_answers[path] = {"workflow_runs": []}
        read = lambda **more: self.ask(fp.READ_ROUTE, {"from": "github", "path": path, **more})  # noqa: E731
        self.assertEqual(read(params={"branch": "main", "per_page": "1"}), (200, {"schema": 1, "status": 200, "text": '{"workflow_runs": []}'}))
        read()
        self.assertEqual(self.minted, 1, "one token for the hour")
        logs = "/repos/example-org/agents/actions/jobs/7/logs"
        self.github_answers.update({logs: "https://logs.example/x?sig=1", "https://logs.example/x?sig=1": "pushed"})
        self.assertEqual(read(path=logs)[1]["text"], "pushed")
        self.assertEqual(read(path="/repos/example-org/agents/compare/" + A + "..." + B)[1]["status"], 404)
        self.github_answers[path] = {"workflow_runs": [1]}
        self.assertIn("[1]", read()[1]["text"], "a list of runs is read each time")
        del self.github_answers[logs]
        self.assertEqual(read(path=logs)[1]["text"], "pushed", "a finished job's log is kept")
        with mock.patch.object(fp, "MAX_KEPT", 3):
            self.github_answers["/repos/example-org/agents/actions/runs/5/jobs"] = {"jobs": []}
            read(path="/repos/example-org/agents/actions/runs/5/jobs", params={})
            self.assertEqual(self.desk._kept, {}, "not for more than its room")
        commits = "/repos/example-org/agents/commits"
        self.github_answers[commits] = [{"sha": B}]
        self.assertIn(B, read(path=commits, params={"sha": A, "path": "lead/answering.py", "per_page": "1"})[1]["text"], "a path's last commit")
        for params in ({"sha": "main"}, {"sha": A, "path": "../x"}, {"sha": A, "author": "x"}):
            self.assertEqual(read(path=commits, params=params)[0], 400, params)
        for more in (dict(path="/repos/example-org/lab-infra/actions/runs/1/jobs"), dict(path="/repos/example-org/agents/contents/x"), dict(path="/repos/example-org/agents/../lab-infra/actions/runs/1/jobs"),
                     dict(path=path + "?x=1"), dict(params={"actor": "x"}), dict(params={"per_page": 1}), dict(path="/user"), {"from": "gitlab"}):
            self.assertEqual(read(**more)[0], 400, more)
        for repo, status in (("example-org/agents", 200), ("example-org/other", 400), ("other/agents", 400)):
            self.ancestors[repo, B, A] = True
            self.assertEqual(self.ask(fp.READ_ROUTE, {"from": "forge", "path": f"repos/{repo}/compare/{A}...{B}"})[0], status, repo)
        for path in ("contents/x", "pulls", "pulls/1", f"git/trees/{A}", f"git/blobs/{A}"):
            self.assertEqual(self.ask(fp.READ_ROUTE, {"from": "forge", "path": f"repos/example-org/agents/{path}"})[0], 400, path)

    def test_what_it_reads_about_a_build_the_forge_made(self):
        def status(where, path, **more):
            return self.ask(fp.READ_ROUTE, {"from": where, "path": path, **more})[0]
        repo = "repos/example-org/agents"
        with mock.patch.object(self.desk, "_send", return_value=(200, b"{}")) as sent:
            self.assertEqual(status("forge", f"{repo}/actions/runs", params={"head_sha": A, "event": "push", "limit": "50", "page": "1"}), 200)
            self.assertEqual(sent.call_args.args[:4], ("GET", f"/{repo}/actions/runs?head_sha={A}&event=push&limit=50&page=1", None, fp.forgereads.READER))
            self.assertEqual(status("forge", f"{repo}/actions/tasks", params={"limit": "50", "page": "2"}), 200)
            self.assertEqual(status("forge", f"{repo}/raw/.forgejo/workflows/lead.yml", params={"ref": A}), 200)
            self.assertEqual(status("forge", f"{repo}/commits", params={"sha": A, "stat": "false", "verification": "false", "files": "false", "limit": "50", "page": "1"}), 200)
            self.assertEqual(status("forge", f"{repo}/commits", params={"sha": "some-branch"}), 400)
            asked = sent.call_count
            for path, params in ((f"{repo}/actions/secrets", {}), (f"{repo}/actions/runs/1/jobs", {}), (f"{repo}/raw/broker/broker.py", {"ref": A}), (f"{repo}/raw/.forgejo/workflows/../x.yml", {"ref": A}),
                                 (f"{repo}/raw/.forgejo/workflows/lead.yml", {"ref": "main"}), (f"{repo}/actions/runs", {"actor": "x"}), (f"{repo}/actions/runs", {"limit": 5}), (f"{repo}/actions/runs?x=1", {}),
                                 ("repos/example-org/other/actions/runs", {}), ("repos/other/agents/actions/runs", {})):
                self.assertEqual(status("forge", path, params=params), 400, (path, params))
            self.assertEqual(sent.call_count, asked)
        with mock.patch.object(self.desk, "fetch", return_value=(200, {}, '{"a" :  "\u00e9"}\n'.encode())) as sent:
            self.assertEqual(self.ask(fp.READ_ROUTE, {"from": "store", "path": f"engine/lead/manifests/sha-{A}", "accept": "application/vnd.oci.image.index.v1+json, */*"})[1]["text"], '{"a" :  "\u00e9"}\n', "as the registry sent it")
            self.assertEqual(sent.call_args.args, (f"http://store:5000/v2/engine/lead/manifests/sha-{A}", {"Accept": "application/vnd.oci.image.index.v1+json, */*"}))
            for path in ("engine/lead/tags/list", f"engine/lead/manifests/{D1}", f"engine/lead/blobs/{D1}"):
                self.assertEqual(status("store", path), 200, path)
            for path in ("engine/lead/manifests/latest", "ghcr.io/x/lead/tags/list", f"engine/../lead/blobs/{D1}", "_catalog", f"engine/lead/blobs/{D1}?x=1", None):
                self.assertEqual(status("store", path), 400, path)
            self.assertEqual(status("store", "engine/lead/tags/list", accept="a\r\nX: y"), 400)
            self.assertEqual(status("store", "engine/lead/tags/list", params={}), 400)
            sent.return_value = (404, {}, b"no")
            self.assertEqual(self.ask(fp.READ_ROUTE, {"from": "store", "path": "engine/lead/tags/list"})[1], {"schema": 1, "status": 404, "text": ""})
            sent.return_value = (200, {}, b"\xff\xfe")
            self.assertNotEqual(status("store", "engine/lead/tags/list"), 200, "never a changed answer")


class Lane(Case):
    PIN = {"source": "lead", "repo": "example-org/agents", "workflow": "lead.yml", "job": "Publish the image", "old_image": "ghcr.io/example-org/lead", "old_commit": A,
           "image": f"{STORE}/engine/lead", "commit": B, "digest": D1}
    ENTRY = {"id": "watch-on", "source": "lead", "repo": "example-org/agents", "contains": C, "wait": "pinned", "commit": B, "digest": D1, "workloads": []}

    def why(self, *pins, entries=(), **more):
        status, answer = self.ask(fp.LAND_ROUTE, {"repo": "lab-infra", "number": 100001, "sha": TIP, "pins": list(pins), "entries": list(entries), **more}, QUEUE)
        return answer["why"] if status == 200 else (status, answer.get("why"))

    def there(self):
        self.store[f"/v2/engine/lead/manifests/sha-{B}"] = D1
        self.ancestors["example-org/agents", B, TIP] = True

    def test_an_image_in_the_labs_registry(self):
        self.assertEqual(self.why(self.PIN), f"lead: the lab's registry has no engine/lead of {B[:12]}")
        self.there()
        self.assertEqual(self.why(self.PIN), "")
        self.store[f"/v2/engine/lead/manifests/sha-{B}"] = D2
        self.assertIn("another image", self.why(self.PIN))
        self.ancestors["example-org/agents", B, TIP] = False
        self.assertIn("is not on the default branch", self.why({**self.PIN, "digest": D2}))
        self.ancestors["example-org/agents", B, TIP] = True
        self.assertEqual(self.why({**self.PIN, "digest": ""}), "")
        self.down = "http://store"
        self.assertEqual(self.why(self.PIN), (503, "no_answer"))
        self.assertIn("in no registry", self.why({**self.PIN, "image": "docker.io/library/redis", "job": "Build (and on main, push) the image"}))
        self.assertIn("in no registry", self.why({**self.PIN, "image": "ghcr.io/other/x", "repo": "other/x"}))

    def test_an_image_only_github_built_is_vouched_for_by_its_build(self):
        pin = {**self.PIN, "image": "ghcr.io/example-org/lead"}
        self.assertEqual(self.why(pin), (503, "github_404"))
        runs = "/repos/example-org/agents/actions/workflows/lead.yml/runs"
        self.github_answers.update({runs: {"workflow_runs": []}, "/repos/example-org/agents": {"default_branch": "main"}})
        self.assertIn("no build of", self.why(pin))
        run = {"id": 7, "head_sha": B, "conclusion": "success", "event": "push", "head_branch": "main"}
        self.github_answers.update({runs: {"workflow_runs": [run]}, "/repos/example-org/agents/actions/runs/7/jobs": {"jobs": [{"id": 8, "name": "Tests", "conclusion": "success"}, {"id": 9, "name": "Publish the image", "conclusion": "success"}]},
                                    "/repos/example-org/agents/check-runs/9/annotations": [{"title": "lab-pin", "message": f"ghcr.io/example-org/lead:sha-{B}@{D1}"}],
                                    "/repos/example-org/agents/actions/jobs/9/logs": "https://logs.example/9", "https://logs.example/9": f"sha-{B}: digest: {D2} size: 1\n"})
        self.assertEqual((self.why(pin), self.why({**pin, "digest": ""})), ("", ""))
        self.assertIn("says it pushed", self.why({**pin, "digest": D2}), "its log names no image, and its notice says another digest")
        self.github_answers["/repos/example-org/agents/check-runs/9/annotations"] = []
        self.assertEqual(self.why({**pin, "digest": D2}), "")
        self.github_answers["https://logs.example/9"] += f"sha-{B}: digest: {D1} size: 1\n"
        self.assertIn("says it pushed", self.why({**pin, "digest": D2}), "two images in one log")
        self.assertIn("says it pushed", self.why({**pin, "digest": ""}))
        self.assertIn("says it pushed", self.why({**pin, "digest": "sha256:" + "3" * 64}))
        self.github_answers["https://logs.example/9"] = f"sha-{B}: digest: {D1} size: 1\n"
        self.assertEqual(self.why(pin), "")
        for other in ({"event": "pull_request"}, {"head_branch": "merge-queue/1"}, {"head_branch": None}):
            self.github_answers[runs] = {"workflow_runs": [{**run, **other}]}
            self.assertIn("no build of", self.why(pin), other)

    def test_a_setting_waits_for_the_commit_it_needs(self):
        self.there()
        self.ancestors["example-org/agents", C, B] = False
        self.assertIn("does not contain", self.why(self.PIN, entries=[self.ENTRY]))
        self.ancestors["example-org/agents", C, B] = True
        self.assertEqual(self.why(self.PIN, entries=[self.ENTRY]), "")
        del self.ancestors["example-org/agents", C, B]               # a commit the forge has not
        self.assertEqual(self.why(self.PIN, entries=[self.ENTRY]), (503, "github_404"))
        for word, good in (("ahead", True), ("identical", True), ("behind", False), ("diverged", False)):
            self.github_answers[f"/repos/example-org/agents/compare/{C}...{B}"] = {"status": word}
            self.assertEqual(self.why(self.PIN, entries=[self.ENTRY]) == "", good, word)

    def test_a_setting_that_waits_until_the_lab_runs_it(self):
        entry = {**self.ENTRY, "contains": B, "wait": "running", "workloads": [{"namespace": "lead", "name": "lead", "container": "lead"}]}
        good = {"ready": True, "imageID": f"x@{D1}"}
        def runs(**more):
            pods = more.pop("pods", [{"phase": "Running", "containers": {"lead": good}}])
            self.snap = {"deployments": {"lead/lead": {"containers": {"lead": f"x@{D1}"}, "replicas": 1, "updated": 1, "total": 1, "generation": 2, "observedGeneration": 2, "pods": pods, **more}}}
            return self.why(entries=[entry])
        self.assertEqual(runs(), "")
        self.assertEqual(runs(pods=[{"phase": "Failed", "containers": {}}, {"phase": "Running", "containers": {"lead": good}}]), "")
        for more in (dict(containers={"lead": f"x@{D2}"}), dict(updated=0), dict(replicas=0), dict(observedGeneration=1), dict(pods=[]), dict(pods=[{"phase": "Running", "containers": {"lead": {**good, "ready": False}}}]),
                     dict(pods=[{"phase": "Running", "containers": {"lead": {**good, "imageID": f"x@{D2}"}}}])):
            self.assertRegex(runs(**more), "watch-on: lead/lead is (not on it yet|still rolling to it)", more)
        runs()
        self.snap["errors"] = {"lead": "x"}
        self.assertIn("not on it yet", self.why(entries=[entry]))
        self.snap = {}
        self.assertIn("not on it yet", self.why(entries=[entry]))
        self.assertIn("nothing in the lab runs it", self.why(entries=[{**entry, "workloads": []}]))
        self.down = "http://lab-pins"
        self.assertEqual(self.why(entries=[entry]), (503, "no_answer"))

    def test_not_in_a_call_and_not_while_the_dumps_run(self):
        self.there()
        self.calls_on = ["example"]
        self.assertIn("a call is on", self.why(self.PIN))
        self.desk.live = None
        self.assertEqual(self.why(self.PIN), (503, "no_desk_state"))
        self.desk.live, self.now = (lambda: []), NOON - NOON % 86400 + 11.5 * 3600
        self.assertIn("nightly dumps", self.why(self.PIN))

    def test_only_for_its_repository_and_in_shape(self):
        self.there()
        self.assertEqual(self.why(self.PIN, repo="agents")[0], 403)
        for pins, entries, more in (([], [], {}), ([{**self.PIN, "digest": "x"}], [], {}), ([{**self.PIN, "image": "a b"}], [], {}), ([{**self.PIN, "workflow": "../x"}], [], {}), ([self.PIN], [], {"sha": "x"}),
                                    ([], [{**self.ENTRY, "wait": "never"}], {}), ([], [{**self.ENTRY, "workloads": [{"namespace": "a/b", "name": "x", "container": "x"}]}], {}), ([self.PIN], [], {"more": 1})):
            self.assertEqual(self.why(*pins, entries=entries, **more)[0], 400, (pins, entries, more))
        self.assertEqual(self.writes(), [])


class Config(Case):
    def test_a_mistake_is_said(self):
        for change in (dict(repository="lab-infra"), dict(user="Lab Pins"), dict(store="store"), dict(store_url="https://x"), dict(running="http://x/y"), dict(reads=[]), dict(reads=["x"]), dict(more=1),
                       dict(round={}), dict(round={"namespace": "a", "service_account": "b", "audience": "kubernetes"}), dict(business="nobody")):
            with self.assertRaises(fp.PinsConfigError, msg=change):
                fp.parse_config(json.dumps({**self.config, **change}), {self.business})
        for text in ("{", "[]", "{}"):
            with self.assertRaises(fp.PinsConfigError):
                fp.parse_config(text, {self.business})


if __name__ == "__main__":
    unittest.main()
