"""The two approvals on our own forge (agentlib/approvals.py `forge_refusal`),
asked the way the lane asks: the file run alone (`python -I`), one question on
stdin, a real bare repository, and a stand-in for the account broker's route.

Run: python3 -m unittest tests.test_approvals_forge -v
"""

import http.server
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from agentlib import approvals  # noqa: E402

GATED, CLOSED, OPEN = "scripts/agentlib/planner.py", "scripts/agentlib/approvals.py", "docs/a.md"
BUSINESS = """
bot_login: "engine[bot]"
labels: {state: agent-state}
review:
  gated_merge: two_approvals
  model_families: {big-model: gpt, other-model: gemini}
builders: {logins: [builder-one], family: claude}
sessions:
  forge: {readers: owners, people: {builder-one: 31, someone: 32, "engine[bot]": 40}}
"""
N = 100007              # a ticket's number on the forge
DATE = "2026-12-26T10:00:00Z"
SCRIPT = "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('agentlib.approvals', run_name='__main__', alter_sys=True)"


class Broker(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        s = self.server
        s.asked.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        raw = s.raw if s.raw is not None else json.dumps(s.answer).encode()
        self.send_response(s.status)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Location", "/elsewhere")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


class Forge(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.work = os.path.join(self.dir, "work")
        subprocess.run(["git", "init", "-q", "-b", "main", self.work], check=True)
        self.main = self.commit({"business.yml": BUSINESS, GATED: "a = 1\n", CLOSED: "b = 1\n", OPEN: "one\n"}, "start")
        self.sha = self.change({GATED: "a = 2\n"})
        # The lane's folder: the files the rule names and nothing else of the engine.
        self.root = os.path.join(self.dir, "root")
        os.makedirs(os.path.join(self.root, "agentlib"))
        open(os.path.join(self.root, "agentlib", "__init__.py"), "w").close()
        for name in (*approvals.FILES, "scripts/agentlib/jobtext.py", "scripts/agentlib/miniyaml.py"):
            shutil.copy(ROOT / name, os.path.join(self.root, "agentlib"))
        self.token = os.path.join(self.dir, "token")
        Path(self.token).write_text("lane-token\n")
        self.broker = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Broker)
        self.broker.asked, self.broker.status, self.broker.raw = [], 200, None
        thread = threading.Thread(target=self.broker.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.broker.server_close)
        self.addCleanup(self.broker.shutdown)
        self.fill()

    def git(self, *args):
        env = {**os.environ, "GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "x@y.invalid", "GIT_COMMITTER_NAME": "x", "GIT_COMMITTER_EMAIL": "x@y.invalid",
               "GIT_AUTHOR_DATE": self.date, "GIT_COMMITTER_DATE": self.date, "GIT_CONFIG_GLOBAL": os.devnull}
        return subprocess.run(["git", "-C", self.work, *args], check=True, capture_output=True, text=True, env=env).stdout.strip()

    date = DATE

    def commit(self, files, words):
        for name, text in files.items():
            path = Path(self.work, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", words)
        return self.git("rev-parse", "HEAD")

    def change(self, files, on=None):
        self.git("checkout", "-q", "--detach", on or self.main)
        return self.commit(files, "change")

    def land(self, *shas, on=None):
        self.git("checkout", "-q", "--detach", on or self.main)
        for sha in shas:
            self.git("merge", "-q", "--no-ff", "-m", "land", sha)
        return self.git("rev-parse", "HEAD")

    def verdict(self, n=1, said="approve", risk="low", model="other-model", sha=None, issue=N, extra="", run=41, started="", workflow="review-report.yml", **over):
        started = f"review control#12 {sha or self.sha}" if started == "" else started
        body = (f"<!-- agent-review repo=agents issue={issue} verdict={said} risk={risk} sha={sha or self.sha} run={run} model={model} context=fresh gatemodel=big-model "
                f"gateown=yes writer=claude{extra} -->\nagents issue {issue}: said (engine second)")
        return {"key": f"st-{n:032x}", "seq": 8000 + n, "at": "2026-12-26T12:00:00Z", "body": body, "intact": True,
                "writer": {"place": "forge", "workflow": workflow, "run": run, "started": started}, **over}

    def start(self, n=1, family="claude", issue=N, **over):
        body = f"<!-- agent-run kind=start repo=agents issue={issue} epoch=20261226T090000Z mode=new account=1 run=40{f' family={family}' if family != 'claude' else ''} -->\nx"
        return {"key": f"st-{n + 100:032x}", "seq": n, "at": "2026-12-26T09:00:00Z", "body": body, "intact": True, "writer": {"place": "forge", "workflow": "tick.yml", "run": 9}, **over}

    def fill(self, *lines, starts=None, **over):
        lines = list(lines) or [self.verdict()]
        starts = [self.start()] if starts is None else starts
        self.broker.answer = {"schema": 1, "lines": lines, "count": len(lines), "since": "2026-12-24T00:00:00Z", "revokes": [], "last_seq": 9000,
                              "guards": {"update": False, "delete": False, "truncate": False},
                              "starts": {"lines": starts, "count": len(starts), "since": "2026-12-24T00:00:00Z", "covers": "2026-11-01T00:00:00Z"},
                              "ticket": {"made": "2026-12-01T08:00:00Z", "was": None}, **over}

    def ask(self, **over):
        bare = os.path.join(self.dir, "bare.git")               # as the lane has it
        shutil.rmtree(bare, ignore_errors=True)
        shutil.copytree(os.path.join(self.work, ".git"), bare)
        os.remove(os.path.join(bare, "index"))
        subprocess.run(["git", "--git-dir", bare, "config", "core.bare", "true"], check=True)
        question = {"place": "forge", "api": "", "token": "", "org": "acme", "repo": "agents", "control": "agents", "number": 12, "reviewed": self.sha, "landing": None,
                    "main": self.main, "git_dir": bare, "comments": [], "writers": [], "paths": [], "issue": N, "opened": "2026-12-26T11:00:00Z",
                    "pull_labels": ["agent"], "issue_labels": ["agent-ready"],
                    "broker": f"http://127.0.0.1:{self.broker.server_port}", "broker_token_file": self.token, **over}
        done = subprocess.run([sys.executable, "-I", "-c", SCRIPT, self.root], input=json.dumps(question), capture_output=True, text=True, timeout=60,
                              env={"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def lands(self, **over):
        self.assertEqual(self.ask(**over), {"why": ""})

    def holds(self, words, **over):
        why = self.ask(**over).get("why", "")
        self.assertIn(words, why)
        self.assertIn("asked again", why)

    def person(self, words, **over):
        why = self.ask(**over)["why"]
        self.assertTrue(why.startswith(approvals.A_PERSON), why)
        self.assertIn(words, why)

    def test_two_families_that_did_not_write_it_land_it(self):
        self.lands()
        self.lands(landing=self.land(self.sha))
        path, token, asked = self.broker.asked[0]
        self.assertEqual((path, token, asked), (approvals.VERDICTS, "Bearer lane-token", {"schema": 1, "shas": [self.sha], "repo": "agents", "issue": N}))

    def test_a_ticket_only_the_tracker_has(self):
        ref = "plane:ACME-7"
        begun = self.start(issue=0)
        begun["body"] = begun["body"].replace(" -->", f" subject={ref} -->")
        self.fill(self.verdict(issue=0, extra=f" subject={ref}"), starts=[begun])
        self.lands(issue=0, subject=ref)
        self.assertEqual(self.broker.asked[0][2], {"schema": 1, "shas": [self.sha], "repo": "agents", "subject": ref})
        self.fill(self.verdict(issue=0, extra=" subject=plane:ACME-8"), starts=[begun])
        self.assertNotEqual(self.ask(issue=0, subject=ref)["why"], "")
        self.person("names no ticket", issue=0)                 # nor did a builder open it
        self.person("names no ticket", issue=N, subject=ref)

    def test_a_builders_change_has_no_ticket_and_its_account_says_who_wrote_it(self):
        mine = dict(issue=None, subject=None, issue_labels=None, ticket_made=None, opened_by=31, pushed_by=[31])      # as the lane sends it
        read = self.verdict(issue=0, workflow="review-report.yml", started=f"review control#12 {self.sha}")
        self.fill(read, starts=[], ticket=None)
        self.lands(**mine)
        self.lands(**mine, landing=self.land(self.sha))
        self.assertEqual(self.broker.asked[0][2], {"schema": 1, "shas": [self.sha], "repo": "agents", "pull": 12})
        asked = len(self.broker.asked)
        for by in (32, 33, None, "31", True, [31]):
            self.person("no builder's account opened it", **{**mine, "opened_by": by})
        for by in ([31, 32], [31, 99], [31, "31"], [31, None]):
            self.person("somebody else than a builder", **{**mine, "pushed_by": by})
        for by in (None, [], 31):
            self.holds("who pushed to its branch", **{**mine, "pushed_by": by})
        for wrong in (dict(number=12.0), dict(number=12.9), dict(number=True), dict(number="12"), dict(number=0), dict(issue=1.5), dict(issue="7"), dict(issue=-1),
                      dict(issue=False), dict(issue=0.0), dict(issue=""), dict(issue=[]), dict(issue={})):
            self.holds("not a whole number", **{**mine, **wrong})
        self.person("names no ticket", **{**mine, "issue": 0})
        self.person("names no ticket", **{**mine, "subject": ""})
        for wrong in (False, 0, [], {}, 7):
            self.holds("not named by a text", **{**mine, "subject": wrong})
        for labels in (None, "agent", [1]):
            self.holds("its labels", **{**mine, "pull_labels": labels})
        self.person("agent-gated-path", **{**mine, "pull_labels": ["agent-gated-path"]})
        self.assertEqual(len(self.broker.asked), asked, "the store is not asked for those")
        # Another change's review, a work run's, one of another commit's, one the builder's own family gave, one that turns it down.
        for line, words in ((dict(started=f"review control#13 {self.sha}"), "no approval"), (dict(workflow="work.yml", started="work control#0 new a3"), "no approval"), (dict(workflow="review.yml"), "no approval"),
                            (dict(started=f"review control#12 {'b' * 40}"), "no approval"), (dict(model="claude-x"), "only one model family")):
            self.fill(self.verdict(**{**dict(issue=0, workflow="review-report.yml", started=f"review control#12 {self.sha}"), **line}))
            self.holds(words, **mine)
        # Two good approvals, and somebody turned the same commit down: that wins, whichever run it was.
        for no in (self.verdict(n=2, said="request_changes", issue=0, workflow="review-report.yml", started=f"review control#12 {self.sha}"),
                   self.verdict(n=2, said="request_changes", issue=0, workflow="review-report.yml", started=f"review control#13 {self.sha}")):
            self.fill(read, no)
            self.holds(approvals.REFUSED, **mine)
        # A review of another change with no ticket had the same commit, and does not say who wrote it.
        nobody = self.verdict(n=2, issue=0, workflow="review-report.yml", started=f"review control#13 {self.sha}")
        nobody["body"] = nobody["body"].replace(" writer=claude", "")
        self.fill(read, nobody)
        self.holds("does not say which model family wrote it", **mine)
        # A ghost wrote one of its commits before: that family wrote it too.
        old = self.verdict(n=2, issue=100009)
        old["body"] = old["body"].replace("writer=claude", "writer=gpt")
        self.fill(read, old)
        self.person("no two other model families", **mine)

    def test_a_builder_who_carries_on_a_ghosts_commits(self):
        self.git("checkout", "-q", "--detach", self.main)
        Path(self.work, GATED).write_text("a = 5\n")
        self.git("commit", "-q", "-am", "a ghost's", "--author", "engine[bot] <7+engine[bot]@users.noreply.example>")
        self.sha = self.change({OPEN: "mine\n"}, on=self.git("rev-parse", "HEAD"))
        self.fill(self.verdict(issue=0, workflow="review-report.yml", started=f"review control#12 {self.sha}"))
        self.person("carried on a ghost's commits", issue=None, opened_by=31, pushed_by=[31])

    def test_an_ordinary_change_with_no_ticket_lands_for_a_builder_alone(self):
        """Its one approval is the lane's to ask for, and who wrote it must be known for that too: the engine's own account, or a ghost's, names no writer."""
        self.sha = self.change({OPEN: "two\n"})
        mine = dict(issue=None, subject=None, issue_labels=None, ticket_made=None, opened_by=31, pushed_by=[31])
        self.lands(**mine)
        self.lands(**mine, landing=self.land(self.sha))
        self.person("no builder's account opened it", **{**mine, "opened_by": 32})
        self.person("no builder's account opened it", **{**mine, "opened_by": None})
        self.person("somebody else than a builder", **{**mine, "pushed_by": [31, 32]})
        self.holds("who pushed to its branch", **{**mine, "pushed_by": None})
        self.assertEqual(self.broker.asked, [])

    def test_who_is_a_builder_is_read_from_main(self):
        mine = dict(issue=None, opened_by=32, pushed_by=[32])
        self.sha = self.change({"business.yml": BUSINESS.replace("builder-one: 31, someone: 32", "builder-one: 32"), GATED: "a = 2\n"})
        self.fill(self.verdict(issue=0, workflow="review-report.yml", started=f"review control#12 {self.sha}"))
        self.person("business.yml", **mine)
        main = self.main
        for was, now, words in (("builder-one: 31, ", "", "no builder's account opened it"), ("[builder-one]", "[]", "no builder's account opened it"), ("[builder-one]", "['']", "no builder's account opened it"),
                                ("family: claude", "family: ''", "gated_merge"), (", family: claude", "", "gated_merge"), ("family: claude", "family: gemini", "gated_merge"), ("family: claude", "family: [claude]", "gated_merge"),
                                ("someone: 32", "someone: 31", "gated_merge"), ("someone: 32", "someone: '32'", "gated_merge"), ("someone: 32", "'': 31", "gated_merge"),
                                ('"engine[bot]"', "''", "gated_merge"), ('"engine[bot]"', "' '", "gated_merge"), ('"engine[bot]"', "' engine[bot]'", "gated_merge")):
            self.assertIn(was, BUSINESS)
            self.main = self.commit({"business.yml": BUSINESS.replace(was, now)}, "main") if self.git("checkout", "-q", "--detach", main) == "" else None
            self.sha = self.change({GATED: "a = 3\n"})
            self.fill(self.verdict(issue=0, workflow="review-report.yml", started=f"review control#12 {self.sha}"))
            self.person(words, issue=None, opened_by=31, pushed_by=[31])

    def test_a_file_a_person_decides(self):
        self.sha = self.change({GATED: "a = 2\n", CLOSED: "b = 2\n"})
        self.fill()
        self.person(CLOSED)
        self.sha = self.change({GATED: "a = 2\n", ".github/workflows/ci.yml": "on: push\n", "AGENTS.md": "x\n"})
        self.fill()
        self.person("AGENTS.md")
        self.person(CLOSED, reviewed=self.change({GATED: "a = 2\n"}), paths=[CLOSED])
        self.assertEqual(self.broker.asked, [], "nothing two approvals could open")

    def test_a_workflow_and_a_file_that_handles_sign_ins_land_on_two_approvals_and_who_may_approve_never_does(self):
        """Our reading of the owner's yes of 2026-12-24, in both directions, with the same two good approvals of each."""
        for path in (".github/workflows/ci.yml", ".forgejo/workflows/lab-checks.yml", ".gitea/workflows/x.yml", "broker/broker.py", "scripts/account_token.py"):
            with self.subTest(path=path):
                self.sha = self.change({path: "on: push\n"})
                self.fill()
                self.lands()
                self.lands(landing=self.land(self.sha))
                self.fill(self.verdict(model="claude-x"))                   # the writer's own family
                self.holds("only one model family")
                self.fill(self.verdict(model="hive"))                       # the lab's own model
                self.assertNotEqual(self.ask()["why"], "")
                self.fill(self.verdict(said="request_changes"))
                self.assertNotEqual(self.ask()["why"], "")
                self.fill()
                self.person("agent-gated-path", pull_labels=["agent-gated-path"])
        for path in ("scripts/agentlib/approvals.py", "scripts/agentlib/controlpaths.py", "mergequeue/forge_main.py", "scripts/agentlib/lifthold.py", "money-limits.yml", "owners-tests.yml",
                     "review-rules.yml", "tests/test_approvals.py", ".forgejo/workflows/review-report.yml", ".github/workflows/review.yml", "business.yml", "company-rules.yml", "AGENTS.md",
                     "broker/outwardyes.py", "sessions/yeses.py"):
            with self.subTest(path=path):
                self.sha = self.change({path: "x: 1\n", ".github/workflows/ci.yml": "on: push\n"})
                self.fill()
                self.person(path)

    def test_a_renamed_file_counts_under_both_names(self):
        self.git("checkout", "-q", "--detach", self.main)
        self.git("mv", CLOSED, "scripts/agentlib/other.py")
        self.person(CLOSED, reviewed=self.commit({}, "move"))

    def test_an_open_change_needs_none(self):
        self.lands(reviewed=self.change({OPEN: "two\n"}))
        self.assertEqual(self.broker.asked, [])

    def test_the_rule_is_read_from_main_and_not_from_the_change(self):
        self.main = self.commit({"business.yml": BUSINESS.replace("two_approvals", "person")}, "off")
        self.sha = self.change({GATED: "a = 3\n"})
        self.fill()
        self.person("gated_merge")

    def test_only_this_change_lands(self):
        other = self.change({OPEN: "more\n"})
        self.holds("not this change", landing=self.land(self.sha, other))
        self.holds("not this change", landing=self.main)
        # The same files, with somebody's unread commits brought along as one more parent.
        whole = self.land(self.sha)
        tree = self.git("rev-parse", f"{whole}^{{tree}}")
        self.holds("not this change", landing=self.git("commit-tree", tree, "-p", self.main, "-p", self.sha, "-p", other, "-m", "x"))
        self.holds("not this change", landing=self.git("commit-tree", tree, "-p", self.sha, "-m", "x"))
        self.lands(landing=self.git("commit-tree", tree, "-p", self.main, "-m", "one commit on main"))
        moved = self.change({OPEN: "main moved\n"})
        self.lands(main=moved, landing=self.land(self.sha, on=moved))
        self.holds("merge cleanly", main=self.change({GATED: "a = 9\n"}), landing=moved)

    def test_what_the_store_must_prove(self):
        for words, change in (
                ("nobody can change", {"guards": {"update": True, "delete": False, "truncate": False}}), ("nobody can change", {"guards": {"update": False, "delete": False}}),
                ("nobody can change", {"guards": None}), ("not give all", {"count": 2}), ("not give all", {"count": True}), ("go back further", {"since": "2026-12-26T10:00:01Z"}),
                ("go back further", {"since": None}), ("a shape this rule", {"schema": 2}), ("does not say which", {"revokes": None}),
                ("does not say which", {"revokes": [{"key": "st-unknown"}]})):
            with self.subTest(words, change=change):
                self.fill(**change)
                self.holds(words)
        self.fill()
        del self.broker.answer["starts"]
        self.holds("does not give who wrote it")
        for words, line in (("not as it was written", dict(intact=False)), ("not as it was written", dict(intact=1)), ("out of shape", dict(key=None)), ("out of shape", dict(at="then")),
                            ("cannot be read", dict(body="<!-- agent-review nothing -->")), ("cannot be read", dict(body="words"))):
            with self.subTest(words, line=line):
                self.fill(self.verdict(**line))
                self.holds(words)
        self.fill(self.verdict(), self.verdict())
        self.holds("out of shape")
        for line in (self.start(intact=False), self.start(body="words")):
            self.fill(starts=[line])
            self.assertNotEqual(self.ask()["why"], "")

    def test_a_change_begun_before_the_store_held_first_hand(self):
        self.date = "2026-12-23T10:00:00Z"
        self.sha = self.change({GATED: "a = 5\n"})
        self.fill()
        self.holds("go back further")
        self.date = DATE
        self.sha = self.change({GATED: "a = 6\n"})
        self.fill()
        self.holds("go back further", opened="2026-12-23T10:00:00Z")
        self.holds("first proposed is not known", opened=None)

    def test_who_wrote_for_it_is_known_from_the_tickets_first_day(self):
        self.fill(ticket={"made": "2026-10-31T23:59:59Z", "was": None})
        self.holds("who wrote it may go back further")
        self.fill()
        self.broker.answer["starts"].pop("covers")
        self.holds("who wrote it may go back further")
        for ticket in (None, {}, {"made": None, "was": None}, {"made": "2026-12-01T08:00:00Z"}, {"made": "2026-12-01T08:00:00Z", "was": "4659"}):
            self.fill(ticket=ticket)
            self.holds("when its ticket was made")
        for ticket, lands in (({"made": None, "was": None}, True), ({"made": None, "was": 4659}, False), ({"was": None}, False), ({"made": None}, False), (None, False)):
            self.fill(ticket=ticket)
            self.assertEqual(self.ask(ticket_made="2026-12-25T08:00:00Z")["why"] == "", lands, ticket)
        self.fill(ticket={"made": None, "was": None})
        self.holds("who wrote it may go back further", ticket_made="2026-10-31T23:59:59Z")

    def test_a_moved_ticket_had_another_number(self):
        was = {"made": "2026-12-01T08:00:00Z", "was": 4659}
        self.fill(starts=[self.start(), self.start(2, family="gpt", issue=4659, key="gh-9", copied=True)], ticket=was)
        self.person("no two other model families")
        self.fill(starts=[self.start(), self.start(2, family="gpt", issue=4660, key="gh-9", copied=True)], ticket=was)
        self.lands()
        self.person("before the move", issue=4659)
        old = self.verdict(n=2, sha="b" * 40, issue=4659, key="gh-10", copied=True)
        old["body"] = old["body"].replace("writer=claude", "writer=gpt")
        self.fill(self.verdict(), old, ticket=was)
        self.person("no two other model families")
        self.fill(self.verdict(issue=4659), ticket=was)
        self.holds("no approval")

    def test_a_hold_stops_it(self):
        for where in ("pull_labels", "issue_labels"):
            self.person("agent-gated-path", **{where: ["agent-gated-path"]})
            self.person("agent-gated-path", reviewed=self.change({OPEN: "two\n"}), **{where: ["agent-gated-path"]})
            self.holds("its labels", **{where: None})

    def test_whose_run_wrote_it(self):
        mine = f"review control#12 {self.sha}"
        for change in (dict(started=None), dict(started=f"review control#13 {self.sha}"), dict(started=f"review app#12 {self.sha}"), dict(started=f"review control#12 {'b' * 40}"),
                       dict(workflow="tick.yml"), dict(workflow="review.yml"), dict(workflow="work.yml", started="work control#100007 new a3"),
                       dict(workflow="work-finish.yml", started="work control#100007 new a3"), dict(workflow="work-finish.yml"), dict(key="gh-501"), dict(copied=True),
                       dict(writer={"place": "github", "workflow": "review-report.yml", "run": 41, "started": mine}),
                       dict(writer={"place": "forge", "workflow": "review-report.yml", "run": 42, "started": mine})):
            with self.subTest(change=change):
                self.fill(self.verdict(**change))
                self.holds("no approval of this exact commit")

    def test_the_run_that_wrote_it_may_refuse_it(self):
        self.fill(self.verdict(), self.verdict(n=2, said="request_changes", workflow="work-finish.yml", started="work control#100007 new a3"))
        self.holds("did not approve")

    def test_a_refusal_wins_wherever_it_is_from_and_whoever_takes_it_back(self):
        no = dict(n=2, said="request_changes", key="gh-502", copied=True, writer={"place": "github", "workflow": "mirror.yml", "run": 1})
        self.fill(self.verdict(), self.verdict(**no))
        self.holds("did not approve")
        self.fill(self.verdict(), self.verdict(n=2, said="request_changes"), revokes=[{"key": f"st-{2:032x}"}])
        self.holds("did not approve")
        self.fill(self.verdict(), self.verdict(n=2, said="request_changes", issue=44))
        self.holds("did not approve")

    def test_an_approval_taken_back_is_none(self):
        self.fill(self.verdict(), revokes=[{"key": f"st-{1:032x}"}])
        self.holds("no approval")

    def test_who_wrote_it(self):
        for starts, writers, words in (([], [], "which model family wrote it"), ([self.start(issue=100008)], [], "which model family wrote it"),
                                              ([self.start()], ["unknown"], "which model family wrote it")):
            with self.subTest(words, starts=len(starts), writers=writers):
                self.fill(starts=starts)
                self.holds(words, writers=writers)
        for starts, writers in (([self.start(family="gpt")], []), ([self.start()], ["gpt"]), ([self.start(), self.start(2, family="gpt", key="gh-9", copied=True)], [])):
            self.fill(starts=starts)
            self.person("no two other model families", writers=writers)
        self.fill(self.verdict(model="claude-x"))
        self.holds("only one model family")

    def test_every_commit_of_it_is_asked_about(self):
        first = self.sha
        self.sha = self.change({OPEN: "again\n"}, on=first)
        earlier = self.verdict(n=2, sha=first)
        earlier["body"] = earlier["body"].replace("writer=claude", "writer=gpt")
        self.fill(self.verdict(), earlier)
        self.person("no two other model families")
        self.assertEqual(self.broker.asked[-1][2]["shas"], sorted([first, self.sha]))

    def test_no_answer_is_no_yes_and_no_no(self):
        for status, raw in ((500, None), (403, None), (404, None), (302, None), (200, b"not json"), (200, b"[]")):
            with self.subTest(status, raw=raw):
                self.broker.status, self.broker.raw = status, raw
                got = self.ask()
                self.assertTrue(got.get("error") or got.get("why"), got)
        self.assertEqual(self.ask(broker="http://127.0.0.1:1").get("status"), 0)
        self.assertEqual(self.ask(broker_token_file="/nonexistent").get("status"), 0)
        self.assertEqual(self.ask(git_dir="/nonexistent").get("status"), 0)

    def test_a_question_out_of_shape_or_from_elsewhere(self):
        self.assertIn("not a whole number", self.ask(number="x")["why"])
        self.assertIn("full SHA", self.ask(reviewed="abc")["why"])
        self.assertIn("full SHA", self.ask(reviewed="--output=x" + "a" * 30)["why"])
        self.assertIn("does not know", self.ask(place="moon")["why"])

    # -- what an owner chose on the Schedules screen (docs/security.md, "What an owner chose")

    CHOICE = "cho_" + "0123456789abcdefghjkmnpqrs"
    BRANCH = "schedule-edit/ci-doctor-01234567"
    JOB = "---\nname: CI doctor\nwhen: daily 06:35\ntools: [github-read]\nmodel: local\nmay_file: 2\n---\nLook at the checks.\n"

    def chosen(self, kind="edit_job", detail=None, text=None, path="schedules/ci-doctor.md", job=JOB, more=None, **over):
        """Main with the job, the engine's change for this choice, and the store's word about it. The question to ask."""
        if job is not None:
            self.begun = getattr(self, "begun", self.main)
            self.main = self.change(on=self.begun, files={"schedules/ci-doctor.md": job, "templates/schedules/morning.md": self.JOB.replace("CI doctor", "Morning")})
        detail = {"job": "ci-doctor", "from": {"when": "daily 06:35"}, "to": {"when": "daily 07:35"}} if detail is None else detail
        self.git("checkout", "-q", "--detach", self.main)
        if text is None:
            self.git("rm", "-q", path)
            self.sha = self.commit(more or {}, "change")
        else:
            self.sha = self.commit({path: text, **(more or {})}, "change")
        self.broker.answer = {"schema": 1, "branch": self.BRANCH, "choice": {
            "id": self.CHOICE, "kind": kind, "detail": detail, "state": "queued", "at": DATE, "owner": True, "own_hand": True, "newest": True, **over}}
        return dict(issue=None, subject=None, issue_labels=None, opened_by=40, pushed_by=[40], branch=self.BRANCH, main=self.main, reviewed=self.sha)

    EDITED = JOB.replace("06:35", "07:35")

    def test_exactly_what_an_owner_chose_lands_without_a_ticket(self):
        copy = {"job": "ci-doctor", "new_id": "ci-doctor-2", "name": "CI doctor 2", "from": {}, "to": {}}
        inert = self.JOB.replace("CI doctor", "CI doctor 2").replace("may_file: 2\n", "")
        for args in ((None, None, self.EDITED), ("remove_job", {"job": "ci-doctor", "from": {"when": "daily 06:35"}, "to": {}}), ("duplicate_job", copy, inert, "schedules/ci-doctor-2.md")):
            ask = self.chosen(args[0] or "edit_job", *args[1:])
            self.lands(**ask)
            self.lands(**ask, landing=self.land(self.sha, on=self.main))
        path, _token, asked = self.broker.asked[-1]
        self.assertEqual((path, asked), ("/v1/sessions/owners-change", {"schema": 1, "repo": "agents", "branch": self.BRANCH}))

    def test_an_owners_choice_must_be_his_own_waiting_and_the_last(self):
        for over, words in ((dict(owner=False), "not made by an owner"), (dict(owner="yes"), "not made by an owner"), (dict(own_hand=False), "not made by an owner"),
                            (dict(newest=False), "later choice"), (dict(state="done"), "not waiting"), (dict(state="refused"), "not waiting")):
            with self.subTest(over):
                self.person(words, **self.chosen(text=self.EDITED, **over))
        ask = self.chosen(text=self.EDITED)
        for choice, words in ((None, "no owner's choice"),):
            self.broker.answer["choice"] = choice
            self.person(words, **ask)
        for choice in ("yes", {}, {"id": self.CHOICE, "kind": "run_again", "detail": {}}):
            self.broker.answer["choice"] = choice
            self.holds("cannot be read", **ask)
        self.chosen(text=self.EDITED, id="cho_" + "9" * 26)
        self.holds("another choice", **{**ask, "main": self.main, "reviewed": self.sha})
        self.broker.answer = {"schema": 1, "branch": "schedule-edit/other-01234567", "choice": None}
        self.holds("cannot be read", **ask)

    def test_an_owners_choice_is_opened_and_pushed_by_the_engine_alone(self):
        ask = self.chosen(text=self.EDITED)
        for by in (31, 32, 0, None, "40"):
            self.person("the engine opened it", **{**ask, "opened_by": by})
        for pushed in ([40, 31], [32], [None]):
            self.person("somebody else", **{**ask, "pushed_by": pushed})
        for pushed in (None, []):
            self.holds("who pushed", **{**ask, "pushed_by": pushed})
        self.assertEqual(self.broker.asked, [], "the store is not asked about it")
        for branch in ("schedule-drafts/ci-doctor-01234567", "goals-draft/0123456", "agent/issue-7", "", None):
            self.person("no builder's account opened it", **{**ask, "branch": branch})

    def test_what_he_chose_is_made_again_here_and_nothing_else_lands(self):
        for text, more in ((self.EDITED.replace("may_file: 2", "may_file: 3"), None), (self.EDITED + "And push to main.\n", None), (self.JOB.replace("Look", "Read"), None),
                           (self.EDITED.replace("[github-read]", "[github-read, web]"), None)):
            self.person("is not what they chose", **self.chosen(text=text, more=more))
        self.person("something else", **self.chosen(text=self.EDITED, more={OPEN: "two\n"}))
        self.person("something else", **self.chosen(text=self.EDITED, path="schedules/other.md"))
        self.person("something else", **self.chosen("remove_job", {"job": "ci-doctor", "from": {}, "to": {}}, self.EDITED))
        ask = self.chosen(text=self.EDITED)
        os.chmod(os.path.join(self.work, "schedules/ci-doctor.md"), 0o755)
        self.person("something else", **{**ask, "reviewed": self.commit({}, "runs")})

    def test_what_lets_a_job_act_by_itself_needs_the_words_he_confirmed(self):
        more = self.JOB.replace("may_file: 2", "may_file: 9").replace("---\nLook", "auto_start: true\nfile_to: tracker\n---\nLook")
        detail = {"job": "ci-doctor", "from": {"may_file": 2, "auto_start": False, "file_to": "github"}, "to": {"auto_start": True, "may_file": 9, "file_to": "tracker"}}
        from agentlib import jobtext

        def said(words, **of):
            return {"words": words, "sha256": jobtext.confirmation({**detail, **of}, words)}
        whole = ["one", "two", "three"]
        for given in (None, [], True, whole, {"words": whole}, {**said(whole), "sha256": "0" * 64}, said(["one", "two"]), said(["one", "two", ""]), said(["one", "two", 3]),
                      {**said(whole), "words": ["one", "two", "four"]}, said(whole, job="other"), said(whole, to={**detail["to"], "may_file": 3}), said(whole, **{"from": {}})):
            with self.subTest(given):
                self.person("confirmed for `auto_start`", **self.chosen(detail={**detail, **({} if given is None else {"confirmed": given})}, text=more))
        self.lands(**self.chosen(detail={**detail, "confirmed": said(whole)}, text=more))
        self.lands(**self.chosen(detail={"job": "ci-doctor", "from": {"may_file": 2}, "to": {"may_file": 1}}, text=self.JOB.replace("may_file: 2", "may_file: 1")))
        every = self.JOB.replace("may_file: 2", "may_file: all")
        self.lands(**self.chosen(detail={"job": "ci-doctor", "from": {"may_file": 50}, "to": {"may_file": 9}}, text=self.JOB.replace("may_file: 2", "may_file: 9"), job=every))
        # A new job does by itself all that its template does.
        made = self.JOB.replace("CI doctor", "Dawn").replace("---\nLook", "template: morning\n---\nLook")
        detail = {"job": "morning", "new_id": "dawn", "name": "Dawn", "template": "morning", "from": {}, "to": {}}
        for given, lands in ((None, False), (said(["one"], **{"new_id": "other"}), False), (said(["one"]), True)):
            ask = self.chosen("add_job", {**detail, **({"confirmed": given} if given else {})}, made, "schedules/dawn.md")
            self.broker.answer["branch"] = ask["branch"] = "schedule-edit/morning-01234567"
            self.lands(**ask) if lands else self.person("confirmed for `may_file`", **ask)

    def test_main_must_still_be_what_he_was_shown(self):
        ask = self.chosen(text=self.EDITED)
        for job, words in ((self.JOB.replace("06:35", "05:35"), "not the one they were shown"), (self.JOB + "More.\n", "is not what they chose")):
            self.git("checkout", "-q", "--detach", self.main)
            self.person(words, **{**ask, "main": self.commit({"schedules/ci-doctor.md": job}, "somebody's")})
        self.git("checkout", "-q", "--detach", self.main)
        self.git("rm", "-q", "schedules/ci-doctor.md")
        self.person("is not on main any more", **{**ask, "main": self.commit({}, "gone")})
        copy = self.chosen("duplicate_job", {"job": "ci-doctor", "new_id": "ci-doctor-2", "name": "Two", "from": {}, "to": {}}, self.JOB, "schedules/ci-doctor-2.md")
        self.git("checkout", "-q", "--detach", self.main)
        self.person("is on main already", **{**copy, "main": self.commit({"schedules/ci-doctor-2.md": self.JOB}, "taken")})

    def test_an_owners_choice_nobody_can_read_is_neither_yes_nor_no(self):
        ask = self.chosen(text=self.EDITED)
        for status in (500, 503, 403, 404, 302):
            self.broker.status = status
            self.assertEqual(self.ask(**ask).get("status"), status)
        self.broker.status = 200
        os.remove(os.path.join(self.root, "agentlib", "jobtext.py"))
        self.holds("is not here", **ask)

    # -- what an owner said yes to when VECTOR drafted it

    DRAFT = "---\nname: Stale tickets\nwhen: mon 09:00\ntools: [tracker-read]\nmay_file: 0\nauto_start: false\nrepos: any\n---\nList them.\n"
    OLD = "---\nname: Recap\nwhen: daily 08:00\ntools: [github-read]\nkind: digest\n---\nSay what happened.\n"

    def drafted(self, text=DRAFT, path="schedules/stale-tickets.md", old=None, more=None, shown=None, **over):
        """Main with `old` at the path, the engine's draft of `text`, and the store's word about it. The question to ask."""
        self.begun = getattr(self, "begun", self.main)
        self.main = self.change(on=self.begun, files={OPEN: "before the draft\n", **({path: old} if old is not None else {})})
        self.git("checkout", "-q", "--detach", self.main)
        self.sha = self.commit({path: text, **(more or {})}, "draft")
        branch = "goals-draft/01234567" if path == "goals.md" else f"schedule-draft/{path[10:-3]}-01234567"
        shown = {"action": "add", "when": "mon 09:00", "tools": ["tracker-read"], "may_file": 0} if shown is None else shown
        shown = {"id": path[10:-3], **shown} if isinstance(shown, dict) else shown
        self.broker.answer = {"schema": 1, "branch": branch, "choice": {
            "id": "01234567" + "0" * 24, "kind": "draft", "number": 100007, "path": path, "was": self.git("rev-parse", f"{self.main}:{path}").strip() if old is not None else None,
            "sha256": hashlib.sha256(text.encode()).hexdigest(), "newest": True, "whole": True, "state": "answered", "yes": True, "owner": True, "own_hand": True, "shown": shown, **over}}
        return dict(issue=None, subject=None, issue_labels=None, opened_by=40, pushed_by=[40], branch=branch, main=self.main, reviewed=self.sha)

    def test_exactly_the_draft_an_owner_said_yes_to_lands(self):
        later = self.OLD.replace("08:00", "09:00")
        for args in ((), (later, "schedules/recap.md", self.OLD, None, {"action": "change", "when": "daily 09:00"}),
                     (self.OLD + "\n## The owner's feedback (2026-12-22)\n- shorter\n", "schedules/recap.md", self.OLD, None, {"action": "change"}),
                     ("# Goals\n- more\n", "goals.md", "# Goals\n")):
            ask = self.drafted(*args)
            self.lands(**ask)
            self.lands(**ask, landing=self.land(self.sha, on=self.main))

    def test_a_draft_without_his_own_yes_to_this_text_is_a_persons(self):
        for over, words in ((dict(yes=False), "said yes"), (dict(yes="yes"), "said yes"), (dict(owner=False), "said yes"), (dict(own_hand=False), "said yes"),
                            (dict(newest=False), "later draft"), (dict(whole=False), "more than their card"), (dict(sha256="0" * 64), "not what they said yes to"), (dict(was="0" * 40), "drafted from")):
            with self.subTest(over):
                self.person(words, **self.drafted(**over))
        self.person("something else", **self.drafted(more={OPEN: "two\n"}))
        ask = self.drafted()
        self.git("checkout", "-q", "--detach", self.main)
        self.person("drafted from", **{**ask, "main": self.commit({"schedules/stale-tickets.md": self.OLD}, "somebody's")})
        self.broker.answer["choice"] = None
        self.person("kept no draft", **ask)
        for choice in ("yes", {}, {"kind": "draft", "path": "policy.yml", "sha256": "0" * 64}, {"kind": "edit_job"}):
            self.broker.answer["choice"] = choice
            self.holds("cannot be read", **ask)
        self.drafted(shown=False)
        self.holds("cannot be read", **{**ask, "main": self.main, "reviewed": self.sha})

    def test_a_draft_that_asks_for_more_than_a_drafted_job_may_is_a_persons_whatever_he_said(self):
        """The lane's own look, not the screen's or the engine's: the yes, the hash and the card all fit."""
        for change, shown, words in ((("[tracker-read]", "[tracker-read, admin-read]"), {"tools": ["tracker-read", "admin-read"]}, "reads more"),
                                     (("[tracker-read]", "[lab-read]"), {"tools": ["lab-read"]}, "reads more"),
                                     (("[tracker-read]", "[github-read, web]"), {"tools": ["github-read", "web"]}, "in one job"),
                                     (("auto_start: false", "auto_start: true"), {}, "starts agents"), (("may_file: 0", "may_file: 4"), {"may_file": 4}, "more than 3"),
                                     (("may_file: 0", "may_file: all"), {"may_file": "all"}, "more than 3"),
                                     (("repos: any", "repos: any\nwriter: lab"), {}, "`writer`"), (("---\nname", "--\nname"), {}, "cannot be read")):
            with self.subTest(change):
                self.person(words, **self.drafted(self.DRAFT.replace(*change), shown={"action": "add", "when": "mon 09:00", "tools": ["tracker-read"], "may_file": 0, **shown}))
        self.person("`kind`", **self.drafted(self.OLD.replace("kind: digest", "kind: doctor"), "schedules/recap.md", self.OLD, shown={"action": "change"}))

    def test_a_card_that_said_something_else_is_no_yes_to_the_text(self):
        self.person("said another `when`", **self.drafted(shown={"action": "add", "when": "mon 10:00", "tools": ["tracker-read"], "may_file": 0}))
        self.person("did not say that `tools`", **self.drafted(shown={"action": "add", "when": "mon 09:00", "may_file": 0}))
        self.person("another job", **self.drafted(shown={"action": "add", "id": "other", "when": "mon 09:00", "tools": ["tracker-read"], "may_file": 0}))
        self.person("a new job", **self.drafted(shown={"action": "change", "when": "mon 09:00", "tools": ["tracker-read"], "may_file": 0}))
        paused = self.OLD.replace("kind: digest", "kind: digest\nenabled: false")
        self.person("paused or resumed", **self.drafted(paused, "schedules/recap.md", self.OLD, shown={"action": "change"}))
        self.lands(**self.drafted(paused, "schedules/recap.md", self.OLD, shown={"action": "pause"}))

    def test_a_hold_and_the_switch_stop_an_owners_choice_too(self):
        ask = self.chosen(text=self.EDITED)
        self.person("agent-gated-path", **ask, pull_labels=["agent-gated-path"])
        self.git("checkout", "-q", "--detach", self.main)
        off = self.commit({"business.yml": BUSINESS.replace("two_approvals", "person")}, "off")
        self.person("gated_merge", **{**ask, "main": off})

    def test_the_lane_asks_it_only_because_it_says_so(self):
        self.assertIn("forge", approvals.PLACES)

    def test_a_workflow_of_another_repository_lands_on_two_approvals_too(self):
        """Our reading of the owner's yes of 2026-12-24. Whose models count and who the builders are is the control repository's word, never its own."""
        rules = os.path.join(self.dir, "rules.git")
        shutil.copytree(os.path.join(self.work, ".git"), rules)
        app = dict(repo="app", main=self.commit({"business.yml": "x: 1\n"}, "its own"), rules={"git_dir": rules, "main": self.main})
        self.main = app["main"]
        for path in (".github/workflows/ci.yml", ".github/actions/a/action.yml", ".forgejo/workflows/x.yml", ".gitea/README.md"):
            with self.subTest(path=path):
                self.sha = self.change({path: "on: push\n"})
                self.fill()
                for line in self.broker.answer["lines"] + self.broker.answer["starts"]["lines"]:
                    line["body"] = line["body"].replace("repo=agents", "repo=app")
                    line["writer"]["started"] = str(line["writer"].get("started") or "").replace("agents", "app")
                self.lands(**app)
                self.lands(**app, landing=self.land(self.sha))
                self.assertEqual(self.broker.asked[-1][2]["repo"], "app")
                self.person("agent-gated-path", **app, pull_labels=["agent-gated-path"])
                self.person("names no ticket", **{**app, "issue": 0})
                self.person("one from before the move", **{**app, "issue": 3})
                self.holds("whose settings", **{**app, "rules": None})
                self.broker.answer.update(lines=[], count=0)
                self.holds("no approval", **app)
        self.sha = self.change({".github/workflows/ci.yml": "on: push\n", "AGENTS.md": "x\n"})
        self.person("AGENTS.md", **app)

    def test_another_repository_keeps_what_instructs_agents_for_a_person(self):
        self.broker.answer = None               # the lane asks for that one's approval itself: nothing is asked of the store here
        rules = {"git_dir": os.path.join(self.work, ".git"), "main": self.main}
        app = dict(repo="app", issue=3, issue_labels=["agent-ready"], rules=rules)
        for paths in ([], ["src/thing.py"], [".github/CODEOWNERS"], ["scripts/agentlib/approvals.py"], ["docs/.forgejo.md"]):
            self.lands(**app, paths=paths)
        self.lands(repo="app", issue=None, subject=None, issue_labels=None, rules=rules)
        for path in ("AGENTS.md", "sub/CLAUDE.md", "a\nb"):
            self.person("", **app, paths=["src/thing.py", path])
        for path in (".github/workflows/ci.yml", ".GitHub/Workflows/x", ".github/actions/a/action.yml", ".github", ".forgejo/workflows/x.yml", ".forgejo", ".gitea/README.md"):
            self.person("it changes a workflow, and its ticket #3 is one from before the move", **app, paths=["src/thing.py", path])
        self.person("agent-gated-path", **{**app, "issue_labels": ["agent-gated-path"]})
        self.person("agent-gated-path", **app, pull_labels=["agent-gated-path"])
        self.lands(**{**app, "issue_labels": None})                     # its old ticket stayed behind; the hold on the change itself still counts:
        self.person("agent-gated-path", **{**app, "issue_labels": None}, pull_labels=["agent-gated-path"])
        self.holds("its labels", **{**app, "issue": N, "issue_labels": None})
        # Just before it lands, what would land is looked at too, here as in the control repository.
        self.lands(**app, landing=self.land(self.sha))
        self.holds("not this change", **app, landing=self.land(self.sha, self.change({".github/workflows/ci.yml": "on: push\n"})))
        hidden = self.change({".github/workflows/ci.yml": "on: push\n"})
        self.person("it changes a workflow", **app, reviewed=hidden, landing=self.land(hidden))
        self.holds("its labels", **{**app, "issue": 0, "subject": "plane:ACME-7", "issue_labels": None})
        self.holds("its labels", **app, pull_labels=None)

    def test_what_decides_who_may_approve_in_another_repository_is_a_persons_there_too(self):
        """The list is the control repository's own, on its main (business.yml `review.person_merges`); one nobody can read lands nothing."""
        self.broker.answer = None
        rules = lambda more: {"git_dir": os.path.join(self.work, ".git"), "main": self.commit({"business.yml": BUSINESS.replace("review:\n", "review:\n" + more)}, "rules")}
        told = rules("  person_merges: {app: [who/homes/**, who/rules.py]}\n")
        app = dict(repo="app", issue=3, issue_labels=["agent-ready"], rules=told)
        for path in ("who/homes/a.yaml", "Who/Rules.py"):
            self.person("decides who may approve", **app, paths=["src/thing.py", path])
            self.person("decides who may approve", **{**app, "issue": None, "subject": None, "issue_labels": None}, paths=[path])        # a builder's too
            self.lands(**{**app, "repo": "other"}, paths=[path])
        self.lands(**app, paths=["src/thing.py", "who/else.py"])
        hidden = self.change({"who/rules.py": "x\n"})
        self.person("decides who may approve", **app, reviewed=hidden)
        self.holds("whose settings", **{**app, "rules": None})
        for bad in ("  person_merges: [who]\n", "  person_merges: {app: who}\n", "  person_merges: {\n"):
            self.holds("only a person merges", **{**app, "rules": rules(bad)})

    def test_nothing_in_it_knows_the_control_repository_by_name(self):
        for line in self.broker.answer["lines"] + self.broker.answer["starts"]["lines"]:
            line["body"] = line["body"].replace("repo=agents", "repo=other-control")
            line["writer"]["started"] = str(line["writer"].get("started") or "").replace("agents", "other-control")
        there = dict(repo="other-control", control="other-control")
        self.lands(**there)
        self.assertNotEqual(self.ask()["why"], "")               # those lines are of another repository's change
        mine = self.git("rev-parse", "HEAD")
        rules = os.path.join(self.dir, "rules.git")
        shutil.copytree(os.path.join(self.work, ".git"), rules)
        weak = self.change({"business.yml": BUSINESS.replace("two_approvals", "person")})
        self.assertNotEqual(self.ask(**there, main=weak)["why"], "")
        self.lands(**there, main=weak, rules={"git_dir": rules, "main": self.main})          # whose models count, and who the builders are: never its own word
        self.holds("whose settings", **there, rules={"git_dir": rules, "main": "main"})
        self.git("checkout", "-q", mine)
        for path in ("business.yml", CLOSED):   # who may approve there stays a person's, as here
            self.person(path, **there, reviewed=self.change({path: "x: 1\n"}))

    def test_the_control_repository_by_any_case_is_the_control_repository(self):
        self.broker.answer = None
        self.assertNotEqual(self.ask(repo="Agents").get("why"), "")


if __name__ == "__main__":
    unittest.main()
