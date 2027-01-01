"""Two approvals (agentlib/approvals.py; docs/security.md, "What ghosts never
change"; the owner, 2026-12-21): what lets the engine merge a change to its
own gated files. This file is closed: a ghost cannot soften it."""

import ast
import dataclasses
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fake_github as fx
from fake_github import BOT, SHA, SHA2, TIP, FakeGitHub

import act
from agentlib import approvals, builderprs, config, controlpaths, markers, mergequeue, planner, verdict
from agentlib.github import ACTIONS_BOT, GitHubError

BUILDER = "buildbot"
GATED, CLOSED = "scripts/agentlib/planner.py", "scripts/agentlib/controlpaths.py"
FAMILIES = {"big-model": "gpt", "spare-model": "gpt", "other-model": "gemini", "hive": "lab"}
BUSINESS = (fx.BUSINESS.replace("    spare-model: gpt\n", "    spare-model: gpt\n    other-model: gemini\n    hive: lab\n  gated_merge: two_approvals\n")
            .replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n")
            + "builders:\n  logins: [buildbot]\n  label: builder-review\n  family: claude\n")
SETTINGS = approvals.Settings(approvals.TWO, FAMILIES, BOT, (BUILDER,), "claude", "agent-state")


def cfg(text=BUSINESS):
    return config.parse(text)


def line(repo="control", issue=0, sha=SHA, engine="second", model="other-model", gate="big-model", writer="claude", said="approve", risk="low",
         own=True, by="", number=12, run=None, at=None, cid=501, error=""):
    """One ledger comment, by the code that writes them (verdict.render_ledger_comment)."""
    result = {"verdict": said, "risk": risk, "error": error, "reasons": ["Looks right."], "note": "", **({"by": by} if by else {}),
              **({"gate_model": gate, "review_context": "fresh", "gate_own": own} if gate else {})}
    run = fx.review_run(repo, number, sha) if run is None else run
    text = verdict.render_ledger_comment(result, repo, issue, sha, engine, "", TIP, run, model=model, writer=writer)
    return {**fx.comment(text, user=ACTIONS_BOT, at=at), "id": cid}


def entries(*lines):
    return markers.ledger_entries(list(lines), ACTIONS_BOT)


class Pair(unittest.TestCase):
    def pair(self, *lines, writers=("claude",)):
        return approvals.pair(entries(*lines), SETTINGS, set(writers))

    def no(self, why, *lines, writers=("claude",)):
        found, said = self.pair(*lines, writers=writers)
        self.assertIsNone(found, said)
        self.assertIn(why, said)

    def test_a_gate_and_a_second_of_two_other_families(self):
        found, why = self.pair(line())
        self.assertEqual((why, set(found.families), found.comments), ("", {"gpt", "gemini"}, (501,)))
        self.assertIn("big-model (gpt)", found.words)

    def test_each_on_its_own_line(self):
        gate = line(engine="gate", model="other-model", gate="", writer="gpt", cid=7)
        second = line(engine="second", model="claude", gate="", writer="gpt", cid=9)
        found, why = self.pair(gate, second, writers=("gpt",))
        self.assertEqual((why, found.families, found.comments), ("", ("gemini", "claude"), (7, 9)))
        self.no("only one model family", gate, writers=("gpt",))

    def test_never_the_writers_family_the_same_family_twice_or_an_unknown_one(self):
        self.no("only one model family (gpt)", line(model="claude-sonnet"))
        self.no("only one model family (gpt)", line(model="spare-model"))
        self.no("only one model family (gpt)", line(model="who-knows"))
        self.no("no approval", line(gate="who-knows", model="claude-sonnet"))
        self.no("only one model family (gemini)", line(), writers=("claude", "gpt"))
        for writers in ((), ("unknown",), ("claude", "unknown"), ("gemini",)):
            self.no("which model family wrote it", line(), writers=writers)

    def test_an_approval_a_rule_made_is_not_one(self):
        self.no("only one model family (gemini)", line(own=False))
        self.no("only one model family (gpt)", line(by=verdict.ROUND_RULE))

    def test_what_the_second_reviewers_line_may_say_of_the_gate(self):
        own = {"verdict": "approve", "risk": "low", "error": ""}
        self.assertTrue(approvals.own_approval(own))
        for change in ({"risk": "medium"}, {"verdict": "request_changes"}, {"by": verdict.ROUND_RULE}, {"error": "cut short"}):
            self.assertFalse(approvals.own_approval({**own, **change}), change)

    def test_a_refusal_of_the_same_commit_is_never_read_over(self):
        for refused in (line(said="request_changes", cid=3), line(risk="high", cid=3), line(risk="medium", cid=3)):
            self.no("did not approve this exact commit", refused, line())
            self.no("did not approve this exact commit", line(), refused)
        found, _why = self.pair(line(said="unavailable", risk="high", cid=3), line())
        self.assertIsNotNone(found, "a reviewer that could not answer said nothing")

    def test_low_risk_is_its_own_condition_not_an_ordinary_changes(self):
        with mock.patch.object(markers.ReviewEntry, "mergeable", True):
            for risk in ("medium", "high"):
                self.no("did not approve this exact commit", line(risk=risk))

    def test_a_line_from_before_writers_or_about_another_writer_counts_for_nothing(self):
        self.no("no approval", line(writer=""))
        self.no("no approval", line(writer="lab"))
        self.assertFalse(approvals.asked_twice(entries(line(writer=""))))
        self.assertTrue(approvals.asked_twice(entries(line())))
        self.assertFalse(approvals.asked_twice(entries(line(said="unavailable", risk="high"))))


class Rule(unittest.TestCase):
    def refused(self, *files, two=None, labels=(), issue=(), repo="agents"):
        return controlpaths.merge_refused(repo, "agents", set(labels), set(issue), files=list(files), two=two)

    def test_a_gated_path_merges_on_two_proven_approvals_alone(self):
        self.assertEqual(self.refused(GATED, "docs/a.md", two=""), "")
        self.assertIn("a person merges", self.refused(GATED), "nobody asked")
        self.assertIn("only one model family", self.refused(GATED, two="only one model family (gpt) approved this exact commit"))

    def test_closed_files_open_too_since_the_owner_said_so(self):
        """2026-12-24; that code which handles a login is code like any other is our reading of the owner's yes. A workflow: test_control_paths.py, for GitHub merges none."""
        for path in ("broker/broker.py", "broker/connections.py", "broker/new.py", "scripts/account_token.py", "tests/run_suite.py", "scripts/agentlib/retro.py"):
            with self.subTest(path=path):
                self.assertEqual(self.refused(path, two=""), "")
                self.assertEqual(self.refused(GATED, path, two=""), "")
                self.assertIn("not proven (only one)", self.refused(path, two="only one"))
                self.assertIn("a person merges", self.refused(path), "nobody asked")

    def test_nothing_else_opens(self):
        for path in (CLOSED, "AGENTS.md", "docs\\x.md", "", "prompts/house-rules.md", "company-rules.yml", "money-limits.yml", "owners-tests.yml", "scripts/agentlib/lifthold.py",
                     "business.yml", "./Business.yml", "policy.yml", "CODEOWNERS", "scripts/agentlib/approvals.py", "tests/test_approvals.py",
                     "mergequeue/tests/test_two_approvals.py", "mergequeue/forge_main.py", ".github/workflows/review.yml", "scripts/review.py", "scripts/agentlib/verdict.py"):
            with self.subTest(path=path):
                self.assertIn("a person merges", self.refused(path, two=""))
                self.assertIn("a person merges", self.refused(GATED, path, two=""))
                self.assertFalse(controlpaths.needs_two([GATED, path]))
        self.assertIn("a person merges", controlpaths.merge_refused("agents", "agents", set(), set(), files=None, two=""))
        self.assertIn("a person merges", controlpaths.merge_refused("agents", "agents", set(), set(), files=[], two=""))

    def test_a_hold_still_holds(self):
        self.assertIn("a person merges it", self.refused(GATED, two="", labels=[controlpaths.GATED_LABEL]))
        self.assertIn("its issue is held", self.refused(GATED, two="", issue=[controlpaths.GATED_LABEL]))
        self.assertEqual(self.refused(GATED, two="", labels=[controlpaths.TWO_LABEL]), "", "the counting label holds nothing")
        self.assertTrue(self.refused(GATED, labels=[controlpaths.TWO_LABEL]), "and opens nothing")

    def test_what_lands_a_change_is_on_a_list(self):
        for path in ("mergequeue/merge_queue.py", "scripts/agentlib/mergequeue.py", "scripts/agentlib/builderprs.py"):
            self.assertTrue(controlpaths.control_gated(path), path)


class StandsAlone(unittest.TestCase):
    """What the queue decides with can be changed only by changing a closed file."""

    def test_it_imports_closed_files_and_nothing_else_of_the_engine(self):
        root, wanted, seen = config.repo_root(), ["scripts/agentlib/approvals.py"], set()
        while wanted:
            path = wanted.pop()
            if path in seen:
                continue
            seen.add(path)
            self.assertTrue(controlpaths.control_closed(path), path)
            with open(os.path.join(root, path), encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and node.level:
                    wanted += [f"scripts/agentlib/{name}.py" for name in ([node.module] if node.module else [a.name for a in node.names])]
        self.assertEqual(seen, set(approvals.FILES))

    def test_it_runs_from_its_files_alone_and_asks_github(self):
        """As the queue runs it. An import of theirs that is not one of them ends here, in the pull request that adds it."""
        import http.server
        import json
        import shutil
        import subprocess
        import sys
        import threading
        asked = []

        class Away(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                self.send_response(404)
                self.end_headers()

            def log_message(self, *_args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Away)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as alone:
            for path in approvals.FILES:
                os.makedirs(os.path.dirname(os.path.join(alone, path)), exist_ok=True)
                shutil.copy(os.path.join(config.repo_root(), path), os.path.join(alone, path))
            run = subprocess.run([sys.executable, "-I", "-c", "import sys\nsys.path.append(sys.argv[1])\nfrom agentlib import approvals\nsys.exit(approvals.main())",
                                  os.path.join(alone, "scripts")], capture_output=True, text=True, timeout=60,
                                 input=json.dumps({"token": "t", "api": f"http://127.0.0.1:{server.server_port}", "org": "acme", "control": "agents", "number": 7, "sha": SHA}))
        self.assertEqual((run.returncode, json.loads(run.stdout or "{}").get("status")), (0, 404), run.stderr[-600:])
        self.assertEqual(asked, ["/repos/acme/agents"], "it was asked of GitHub, though no projects.yml says where it lives")

    def test_the_families_are_one_list(self):
        self.assertEqual(approvals.FAMILIES, markers.FAMILIES)
        self.assertIs(verdict.model_family, approvals.model_family)

    def test_it_reads_a_line_as_the_engine_does(self):
        for comment in (line(), line(writer="", own=False), line(said="request_changes", risk="high"), line(gate="", engine="gate"), line(by=verdict.ROUND_RULE),
                        line(error="unparseable"), line(said="unavailable", risk="high")):
            (theirs,), mine = markers.ledger_entries([comment], ACTIONS_BOT), approvals.read_line(comment)
            for name in ("repo", "issue", "sha", "verdict", "risk", "run", "at", "comment", "engine", "model", "by", "error", "writer", "gate_model", "review_context", "gate_own"):
                self.assertEqual(getattr(mine, name), getattr(theirs, name), name)


class CiHasIt(unittest.TestCase):
    """The merge queue's image has PyYAML and reads the default branch's settings with it. No test here is skipped where it is
    missing: a private copy's CI had none, and nobody saw it until another company took the engine (2026-12-22)."""

    PINS = "scripts/test-requirements.txt"

    @staticmethod
    def pin(path):
        found = re.search(r"^pyyaml==(\S+)((?: \\\n    --hash=sha256:[0-9a-f]{64})+)$", (ROOT / path).read_text(encoding="utf-8"), re.M)
        return found.group(1), set(re.findall(r"[0-9a-f]{64}", found.group(2)))

    def test_every_test_job_installs_it_from_a_folder_every_copy_has(self):
        text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        said = [line.strip() for line in text.splitlines() if self.PINS in line]
        self.assertEqual(said, ['"$RUNNER_TEMP/test-venv/bin/python" -m pip install --require-hashes --only-binary=:all: -r ' + self.PINS] * 2)
        self.assertNotRegex(text, r"if \[ -[a-z] \S+requirements", "what is installed hangs on no folder: a copy has fewer of them")
        self.assertNotIn("mergequeue/", "\n".join(line for line in text.splitlines() if not line.strip().startswith("#")))

    @unittest.skipUnless((Path(act.__file__).resolve().parent.parent / "mergequeue").is_dir(), "only the engine's own repository has the queue's image")
    def test_it_is_the_one_the_queues_image_has(self):
        (here, files), (image, its) = self.pin(self.PINS), self.pin("mergequeue/requirements.txt")
        self.assertEqual(here, image, "bump both together")
        self.assertLessEqual(its, files)
        self.assertIn("COPY mergequeue/requirements.txt", (ROOT / "mergequeue/Dockerfile").read_text(encoding="utf-8"))

    def test_without_it_the_rules_say_no_yes(self):
        """Whoever asks takes no answer for a no (mergequeue/merge_queue.py `guard_entry`, forge_main.py `_python`)."""
        gone = "import sys; sys.modules['yaml'] = None; sys.path.insert(0, 'scripts')\n"
        ask = {"settings": BUSINESS, "writer": "claude", "approvals": [{"engine": "gate", "model": "big-model"}], "changes": [["M", "src/colours.py"]], "control": False}
        for script, given in (("from agentlib import approvals\nprint(approvals.settings_from(sys.stdin.read()))", BUSINESS),
                              ("from agentlib import reviewsowed\nsys.exit(reviewsowed.main())", json.dumps(ask))):
            with self.subTest(script.split("\n")[0]):
                done = subprocess.run([sys.executable, "-c", gone + script], cwd=ROOT, input=given, capture_output=True, text=True, timeout=60, check=False)
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(done.stdout, "")
                self.assertIn("yaml", done.stderr.strip().splitlines()[-1])


class TheLabsModel(unittest.TestCase):
    def test_its_approval_is_never_one_of_the_two(self):
        """It named 40% of planted faults (2026-12-16): with the paid plans out it gates, and that is not enough here."""
        for mine in (line(gate="hive"), line(model="hive"), line(gate="hive", writer="gpt")):
            found, why = approvals.pair(entries(mine), SETTINGS, [mine["body"].split("writer=")[1].split()[0]])
            self.assertIsNone(found)
            self.assertIn("only one model family", why)

    def test_when_so_many_wrote_that_no_review_can_help(self):
        for writers, many in ((["claude"], False), (["gpt", "lab"], False), (["claude", "gpt"], True), (["claude", "gpt", "lab"], True), (["unknown"], False), ([], False)):
            self.assertEqual(approvals.too_many_wrote(writers), many, writers)


class SettingsRead(unittest.TestCase):
    def test_the_queue_never_asks_the_file_two_approvals_may_change(self):
        """config.py is a gated path, not a closed one: whatever it says of the rule, the queue's last word is
        `settings_from`, of this closed file, over the default branch's own business.yml."""
        def lie(*a, **k):
            raise AssertionError("the queue read config.py")
        with mock.patch.object(config, "parse", lie), mock.patch.object(config, "load", lie), mock.patch.object(approvals, "settings_of", lie):
            settings = approvals.settings_from(BUSINESS)
        self.assertEqual((settings.mode, settings.families, settings.builders), (approvals.TWO, FAMILIES, (BUILDER,)))
        for function in ("queue_refusal", "settings_from", "proven"):
            node = next(n for n in ast.parse(Path(approvals.__file__).read_text()).body if getattr(n, "name", "") == function)
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            self.assertFalse(names & {"config", "settings_of"}, function)

    def test_the_queue_reads_what_the_engine_reads(self):
        self.assertEqual(approvals.settings_from(BUSINESS), approvals.settings_of(cfg()))
        self.assertTrue(approvals.settings_of(cfg()).on)

    def test_left_out_or_out_of_shape_is_a_persons(self):
        for text in (fx.BUSINESS, "", "[", "- a", "review: two_approvals", BUSINESS.replace("gated_merge: two_approvals", "gated_merge: person"),
                     BUSINESS.replace('bot_login: "acme-agent[bot]"', "bot_login: 7")):
            self.assertFalse(approvals.settings_from(text).on, text[:40])
        with self.assertRaises(config.ConfigError):
            cfg(BUSINESS.replace("gated_merge: two_approvals", "gated_merge: always"))


class Hub(FakeGitHub):
    """The stand-in, with single comments and the control repository's own pull request."""

    def __init__(self, *lines, files=(GATED,), user=BUILDER, ref="builder/feature", number=12, issue=0):
        super().__init__()
        self.add_repo("control")
        pull = fx.pull(number, issue, "control", user=user, ref=ref)
        pull["labels"], pull["title"] = [{"name": "builder-review"}] if user == BUILDER else [], "Make the thing"
        pull["base"].setdefault("repo", {"full_name": "acme/control"})
        pull["head"].setdefault("repo", {"full_name": "acme/control"})
        self.pulls[("control", number)] = pull
        self.checks[("control", SHA)] = [fx.check()]
        self.files[("control", number)] = [{"filename": f} for f in files]
        self.contents[("control", "main", "business.yml")] = BUSINESS
        self.state_issue("Reviews", 2, lines)

    pr_commits, commit_dates = (SHA,), {}

    def comments(self, owner, name, number, since=None):
        self.asked = [*getattr(self, "asked", []), (number, since)]
        return super().comments(owner, name, number, since)

    def refresh_workflow_run(self, owner, name, run_id):
        return self.workflow_run(owner, name, run_id)

    def get(self, path, **query):
        if "/issues/comments/" in path:
            wanted = int(path.rsplit("/", 1)[1])
            found = next((c for (_repo, _n), cs in self.comment_map.items() for c in cs if c.get("id") == wanted), None)
            if found is None:
                raise GitHubError(404, "GET", path, "Not Found")
            return dict(found)
        return super().get(path, **query)

    def paginate(self, path, params=None, key=None, max_pages=50):
        if path.endswith("/commits"):
            return [{"sha": sha, "commit": {"committer": {"date": self.commit_dates.get(sha, "2026-11-27T19:30:00Z")}}} for sha in self.pr_commits]
        if path.endswith("/actions/runs") and key == "workflow_runs":
            return [{"created_at": "2026-11-27T19:31:00Z", **run} for run in self.runs_for_sha("acme", "control", params["head_sha"])]
        return super().paginate(path, params, key, max_pages)


class Proven(unittest.TestCase):
    def ask(self, gh, ids=(501,), number=12, sha=SHA, settings=SETTINGS, **kw):
        kw.setdefault("writers", ["claude"])
        return approvals.proven(gh, gh, "acme", "control", "control", number, sha, settings, list(ids), **kw)

    def no(self, why, gh, **kw):
        found, said = self.ask(gh, **kw)
        self.assertIsNone(found, said)
        self.assertIn(why, said)

    def test_a_builders_pull_request(self):
        found, why = self.ask(Hub(line()))
        self.assertEqual((why, set(found.families)), ("", {"gpt", "gemini"}))

    def test_a_ghosts_pull_request_by_its_work_run(self):
        run = fx.work_run("control", 7)
        gh = Hub(line(issue=7, run=run), user=BOT, ref="agent/issue-7", issue=7)
        self.assertEqual(self.ask(gh)[1], "")
        self.no("only one model family", gh, writers=["gpt"])
        self.no("no approval", Hub(line(issue=7, run=fx.work_run("control", 8)), user=BOT, ref="agent/issue-7", issue=7))

    def test_who_wrote_it_must_be_said_and_every_round_counts(self):
        run = fx.work_run("control", 7)
        ghost = dict(user=BOT, ref="agent/issue-7", issue=7)
        for writers in ((), None):
            self.no("does not say which model family wrote it", Hub(line(issue=7, run=run), **ghost), writers=writers)
        self.no("which model family wrote it", Hub(line(issue=7, run=run), **ghost), writers=["unknown"])
        # Gemini and GPT approved Claude's last round; GPT wrote an earlier one, by that round's own line.
        earlier = line(issue=7, run=run, sha=SHA2, said="request_changes", writer="gpt", cid=400)
        self.no("only one model family (gemini)", Hub(earlier, line(issue=7, run=run), **ghost))

    def test_only_for_this_head_this_pull_request_and_its_own_authors(self):
        self.no("changed since", Hub(line(sha=SHA2)), sha=SHA2)
        self.no("no approval", Hub(line(sha=SHA2)))
        self.no("no approval", Hub(line(run=fx.review_run("control", 13, SHA))))
        self.no("no approval", Hub(line(run=fx.review_run("app", 12, SHA))))
        self.no("neither a ghost's account nor a builder's", Hub(line(), user="mallory"))
        gh = Hub(line())
        gh.pulls[("control", 12)]["head"]["repo"] = {"full_name": "mallory/control"}
        self.no("another repository", gh)

    def test_a_run_that_is_not_ours_proves_nothing(self):
        forged = fx.register(9_000_001, "review.yml", f"review control#12 {SHA}")
        for change in ({"head_branch": "mallory"}, {"path": ".github/workflows/other.yml"}, {"event": "pull_request"}, {"id": 5}, {"display_title": "review control#12"},
                       {"created_at": "2026-11-28T00:00:00Z"}, {"updated_at": "2026-11-27T10:00:00Z"}):
            with self.subTest(change=change), mock.patch.dict(fx.RUN_INFOS, {forged: {**fx.RUN_INFOS[forged], **change}}):
                self.no("no approval", Hub(line(run=forged)))
        self.assertEqual(self.ask(Hub(line(run=forged)))[1], "", "the run itself is one of ours")

    def test_a_forged_edited_or_missing_line_proves_nothing(self):
        self.no("not in the Reviews ledger", Hub({**line(), "user": {"login": BUILDER}}))
        self.no("was edited", Hub({**line(), "updated_at": "2026-11-27T21:00:00Z"}))
        self.no("not in the ledger any more", Hub())

    def test_only_a_reviews_issue_the_bot_opened_is_the_ledger(self):
        for title, user in (("Runs 2026-11", ACTIONS_BOT), ("Reviews 2026-11 ", ACTIONS_BOT), ("Reviews", ACTIONS_BOT), ("Reviews 2026-11", BUILDER)):
            gh = Hub(line())
            gh.control_issues[0].update(title=title, user={"login": user})
            self.no("not in the Reviews ledger", gh)

    def test_a_refusal_nobody_named_is_found_in_every_shard_and_month(self):
        self.no("did not approve", Hub(line(), line(said="request_changes", cid=502)))
        for month in ("2026-11", "2026-12"):
            gh = Hub(line())
            gh.state_issue("Reviews", 9, [line(said="request_changes", cid=502, at="2026-11-27T19:50:00Z")], month=month)
            self.no("did not approve", gh)
        gh = Hub(line())
        gh.state_issue("Reviews", 9, [line(said="request_changes", cid=502)], month="2026-10")
        self.assertEqual(self.ask(gh)[1], "", "a month before the part that is read: the planner has read it")

    def test_a_refusal_counts_whatever_its_run_looks_like(self):
        """The tick writes one down later for a reviewer that had no room: its run ended hours before."""
        for refused in (line(said="request_changes", cid=502, run=1), line(risk="high", cid=502, run=fx.work_run("control", 99)), line(risk="medium", cid=502, issue=44)):
            self.no("did not approve", Hub(line(), refused))

    def test_a_line_edited_in_the_second_it_was_written_stops_it(self):
        """`updated_at` says nothing then; GitHub's `lastEditedAt` does. Any line that is read, not the two alone."""
        gh = Hub(line(), line(said="request_changes", cid=502))
        gh.edited_nodes = ("IC_502",)
        self.no("was edited", gh)

    def test_any_edited_or_unreadable_line_in_the_part_that_is_read_stops_it(self):
        edited = {"updated_at": "2026-11-27T21:00:00Z"}
        self.no("was edited", Hub(line(), {**line(said="request_changes", cid=502), **edited}))
        self.no("was edited", Hub(line(), {**fx.comment("the commit's name is gone from it", user=ACTIONS_BOT), "id": 502, **edited}))
        twice = line(said="request_changes", cid=502)
        twice["body"] = twice["body"].replace("verdict=request_changes", "verdict=request_changes verdict=approve")
        self.no("cannot be read", Hub(line(), twice))

    def test_the_listing_is_believed_over_the_first_read(self):
        gh = Hub(line())
        real = gh.comments
        with mock.patch.object(gh, "comments", side_effect=lambda *a, **k: [{**c, "updated_at": "2026-11-27T21:00:00Z"} for c in real(*a, **k)]):
            self.no("was edited", gh)

    def test_it_reads_from_days_before_the_pull_request_or_the_oldest_approval(self):
        for opened, since in (("2026-11-27T19:30:00Z", "2026-11-24T19:30:00Z"), ("2026-11-20T08:00:00Z", "2026-11-17T08:00:00Z"),
                              ("2026-12-20T08:00:00Z", "2026-11-24T19:30:00Z")):
            gh = Hub(line(at="2026-11-27T19:30:00Z"))
            gh.pulls[("control", 12)]["created_at"] = opened
            self.assertEqual(self.ask(gh)[1], "")
            self.assertEqual(gh.asked, [(2, since)])
        gh = Hub(line(said="request_changes", cid=400, at="2026-11-19T08:00:00Z"), line())
        gh.pulls[("control", 12)]["created_at"] = "2026-11-20T08:00:00Z"
        self.no("did not approve", gh)
        gh.pulls[("control", 12)]["created_at"] = None
        self.no("first proposed cannot be read", gh)

    def test_an_earlier_commit_is_followed_to_its_own_review(self):
        gh = Hub(line(issue=7, sha=SHA2, writer="gpt", cid=400, run=1, at="2026-11-10T08:00:00Z"), line())
        gh.pr_commits = (SHA2, SHA)
        gh.commit_dates = {SHA2: "2026-11-10T07:00:00Z"}
        self.no("only one model family (gemini)", gh)
        gh.commit_dates = {}                    # dated later than it was: its first check run still says when
        self.assertEqual(self.ask(gh)[1], "", "never proposed, and a false date: nothing names the review")
        gh.sha_runs[("control", SHA2)] = [{"name": "ci", "status": "completed", "conclusion": "cancelled", "created_at": "2026-11-10T07:00:00Z"}]
        self.no("only one model family (gemini)", gh)
        gh.commit_dates = {SHA2: "2026-10-01T07:00:00Z"}
        self.no("more than 31 days", gh)
        gh.commit_dates = {SHA2: ""}
        self.no("first proposed cannot be read", gh)

    def test_a_refusal_on_an_earlier_pull_request_of_the_same_commit_is_found(self):
        gh = Hub(line(said="request_changes", cid=400, number=9, at="2026-11-10T08:00:00Z"), line())
        self.assertEqual(self.ask(gh)[1], "", "outside what this pull request alone makes it read")
        # GitHub names no closed pull request of a commit (seen on control#4793, #4799 and #4847, 2026-12-21); its run is there.
        gh.sha_runs[("control", SHA)] = [{"name": "ci", "status": "completed", "conclusion": "success", "created_at": "2026-11-10T07:00:00Z"}]
        self.no("did not approve", gh)
        gh.sha_runs[("control", SHA)][0]["created_at"] = None
        self.no("first proposed cannot be read", gh)

    def test_a_commit_another_family_wrote_counts_whoever_carries_it_now(self):
        for theirs in (line(repo="control", issue=7, sha=SHA2, writer="gpt", cid=400, run=1), line(issue=7, sha=SHA2, writer="gpt", cid=400, said="request_changes")):
            gh = Hub(theirs, line())
            self.assertEqual(self.ask(gh)[1], "", "that commit is not in it")
            gh.pr_commits = (SHA2, SHA)
            self.no("only one model family (gemini)", gh)
        for theirs in ({"issue": 7}, {"repo": "ghost"}, {"issue": 7, "engine": "tests", "gate": "", "model": ""}):
            gh = Hub(line(**{"sha": SHA2, "writer": "", "cid": 400, "said": "request_changes", "run": 1, **theirs}), line())
            self.assertEqual(self.ask(gh)[1], "", "that commit is not in it")
            gh.pr_commits = (SHA2, SHA)
            self.no("does not say which model family wrote it", gh)
        gh = Hub(line(sha=SHA2, writer="", cid=400, said="request_changes"), line())
        gh.pr_commits = (SHA2, SHA)
        self.assertEqual(self.ask(gh)[1], "", "its own earlier head, from before the lines named the writer")
        plane = line(sha=SHA2, writer="", cid=400)
        plane["body"] = plane["body"].replace(" -->", " subject=plane:ticket 1 -->", 1)
        gh = Hub(plane, line())
        gh.pr_commits = (SHA2, SHA)
        self.no("does not say which model family wrote it", gh)
        gh = Hub(line(issue=7, writer="gpt", cid=400, gate="other-model", model="claude-sonnet"), line())
        self.no("only one model family (gemini)", gh)
        for commits in ((SHA2,), (SHA, *(f"{n:040x}" for n in range(100)))):
            gh = Hub(line())
            gh.pr_commits = commits
            self.no("commits cannot be read whole", gh)

    def test_the_heads_own_checks_are_read_again(self):
        def with_checks(checks, statuses=()):
            gh = Hub(line())
            gh.checks[("control", SHA)], gh.status_map[("control", SHA)] = list(checks), list(statuses)
            return gh
        good = fx.check()
        self.no("no check ran on it", with_checks([]))
        for bad in ("failure", "cancelled", "timed_out", "action_required", "stale", None):
            self.no("not green", with_checks([good, {**good, "name": "late", "status": "completed", "conclusion": bad or "startup_failure"}]))
        full = with_checks([good])
        full.sha_runs[("control", SHA)] = [{"name": "ci", "status": "completed", "conclusion": "success"}] * 1000
        self.no("more workflow runs than GitHub lists", full)
        self.no("not green (lab)", with_checks([good], [{"context": "lab", "state": "error"}]))
        for fine in ("neutral", "skipped"):
            self.assertEqual(self.ask(with_checks([good, {**good, "conclusion": fine}], [{"context": "lab", "state": "success"}]))[1], "")
        for run, why in (({"name": "ci", "status": "completed", "conclusion": "failure"}, "workflow ci"), ({"name": "ci", "status": "queued"}, None)):
            gh = with_checks([good])
            gh.sha_runs[("control", SHA)] = [run]
            if not why:
                gh.checks[("control", SHA)] = []           # queued before any check of it is there
            if why:
                self.no(why, gh)
            else:
                self.assertRaises(GitHubError, self.ask, gh)
        for running in (with_checks([good, {**good, "status": "in_progress", "conclusion": None}]), with_checks([good], [{"context": "lab", "state": "pending"}])):
            with self.assertRaises(GitHubError) as raised:
                self.ask(running)
            self.assertEqual(raised.exception.status, 0, "no answer yet: the caller waits")

    def test_what_names_no_approvals(self):
        for ids in ((), (0,), (-1,), ("501",), (True,), tuple(range(1, 20))):
            self.no("names no approvals", Hub(line()), ids=ids)
        self.no("leaves it to a person", Hub(line()), settings=dataclasses.replace(SETTINGS, mode=approvals.PERSON))

    def test_no_answer_is_raised_never_judged(self):
        gh = Hub(line())
        with mock.patch.object(gh, "get", side_effect=GitHubError(502, "GET", "x", "Bad gateway")), self.assertRaises(GitHubError):
            self.ask(gh)


class EveryVerdictNamesItsWriter(unittest.TestCase):
    """A rejection by a check is a line about a commit too: with no writer, whoever carries that commit later waits for a person."""

    def test_each_place_that_records_one(self):
        found = {}
        for path in sorted((Path(act.__file__).parent).rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if "reviewing.record(" not in text and "render_ledger_comment(" not in text:
                continue
            for call in ast.walk(ast.parse(text)):
                if isinstance(call, ast.Call) and ast.unparse(call.func) in ("reviewing.record", "verdict.render_ledger_comment"):
                    found[path.name] = found.get(path.name, 0) + 1
                    self.assertTrue(any(k.arg == "writer" or (k.arg is None and ast.unparse(k.value) == "ledger_kw(inputs)") for k in call.keywords), f"{path.name}:{call.lineno}")
        self.assertEqual(set(found), {"work.py", "review.py"})


class QueueRefusal(unittest.TestCase):
    def ask(self, gh, ids=(501,)):
        return approvals.queue_refusal(gh, "acme", "control", 12, SHA, list(ids), ["claude"])

    def test_the_whole_rule_from_github(self):
        self.assertEqual(self.ask(Hub(line())), "")
        self.assertEqual(self.ask(Hub(files=["docs/a.md"]), ids=()), "", "no gated path: no approvals asked")
        self.assertIn("not proven", self.ask(Hub(line()), ids=()))
        self.assertIn("decides who may approve", self.ask(Hub(line(), files=[GATED, CLOSED])))
        self.assertEqual(self.ask(Hub(line(), files=[GATED, "broker/broker.py"])), "", "a closed file, since 2026-12-24")
        self.assertIn("not proven", self.ask(Hub(line(), files=["broker/broker.py"]), ids=()))
        self.assertIn("GitHub lets the system's App merge no workflow file", self.ask(Hub(line(), files=[".github/workflows/ci.yml"])))
        self.assertIn("a person merges", self.ask(Hub(line(), files=["business.yml"])))
        self.assertIn("a person merges", self.ask(Hub(line(), files=[])))
        gh = Hub(line())
        gh.files[("control", 12)] = [{"filename": "docs/a.md", "previous_filename": CLOSED}]
        self.assertIn("decides who may approve", self.ask(gh), "a rename's old name")
        gh = Hub(line())
        gh.pulls[("control", 12)]["labels"].append({"name": controlpaths.GATED_LABEL})
        self.assertIn("a person merges it", self.ask(gh))

    def test_the_default_branchs_switch_decides(self):
        gh = Hub(line())
        gh.contents[("control", "main", "business.yml")] = BUSINESS.replace("gated_merge: two_approvals", "gated_merge: person")
        self.assertIn("leaves it to a person", self.ask(gh))


class Plan(unittest.TestCase):
    def plan(self, *lines, files=(GATED,), c=None):
        gh = FakeGitHub()
        gh.add_repo("control")
        pull = gh.add_pull("control", 12, 0, labels=("builder-review",), user=BUILDER, ref="builder/feature")
        pull["labels"], pull["title"], pull["body"] = [{"name": "builder-review"}], "Make the thing", "What it does."
        gh.checks[("control", SHA)] = [fx.check()]
        gh.state_issue("Reviews", 2, list(lines))
        gh.searches = {f"repos/acme/control/compare/main...{SHA}": {"status": "ahead", "files": [{"filename": f} for f in files]}}
        return planner.build_plan(c or cfg(), gh, fx.NOW, 2)

    def acts(self, p, kind):
        return [a for a in p["actions"] if a["type"] == kind]

    def test_a_builders_gated_change_is_queued_on_two_approvals(self):
        (merge,) = self.acts(self.plan(line()), "builder_merge")
        self.assertEqual((merge["queue"], merge["approvals"], merge["writers"]), (True, [501], ["claude"]))
        self.assertIn("other-model (gemini)", merge["approved_by"])

    def test_an_approval_from_before_is_reviewed_once_more_and_never_again(self):
        p = self.plan(line(writer=""))
        self.assertEqual((len(self.acts(p, "review")), self.acts(p, "builder_merge")), (1, []))
        p = self.plan(line(model="claude-sonnet"))
        self.assertEqual((self.acts(p, "review"), self.acts(p, "builder_merge")), ([], []))
        self.assertEqual([w["kind"] for w in p["waiting"] if w["number"] == 12], ["person-merge"])

    def test_a_builders_closed_change_is_queued_on_them_and_a_workflow_waits_at_github(self):
        (merge,) = self.acts(self.plan(line(), files=("broker/broker.py",)), "builder_merge")
        self.assertEqual((merge["queue"], merge["approvals"]), (True, [501]))
        p = self.plan(line(), files=(".github/workflows/ci.yml",))
        self.assertEqual((self.acts(p, "review"), self.acts(p, "builder_merge")), ([], []))
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        self.assertIn("GitHub lets the system's App merge no workflow file", wait["why"])

    def test_who_may_approve_or_the_switch_off_is_a_persons(self):
        for p in (self.plan(line(), files=(GATED, CLOSED)), self.plan(line(), files=("business.yml",)),
                  self.plan(line(), c=cfg(BUSINESS.replace("gated_merge: two_approvals", "gated_merge: person")))):
            self.assertEqual((self.acts(p, "review"), self.acts(p, "builder_merge")), ([], []))
            self.assertEqual([w["kind"] for w in p["waiting"] if w["number"] == 12], ["person-merge"])


class ActAGhosts(unittest.TestCase):
    """The ghosts' own merge in Act (`merge`), whatever the plan said."""

    def run_act(self, *lines, **over):
        run = fx.work_run("control", 7)
        read = Hub(files=over.get("files", (GATED,)), user=BOT, ref="agent/issue-7", issue=7)
        write = may_not_look(Hub(files=over.pop("files", (GATED,)), user=BOT, ref="agent/issue-7", issue=7))
        control = Hub(*[line(issue=7, run=run, **each) for each in lines])
        a = {"type": "merge", "repo": "control", "pr": 12, "issue": 7, "sha": SHA, "method": "squash", "branch": "agent/issue-7", "queue": True,
             "title": "Make the thing", "why": "approved", "approved_run": run, "approvals": [501], "writers": ["claude"], "approved_by": "a and b", **over}
        with mock.patch.object(act.reviewguard, "check"):          # the acceptance scope, which is another file's test
            act.Actor(cfg(), write, control, "main", read=read).run({"actions": [a]})
        return write

    def test_two_approvals_queue_it(self):
        write = self.run_act({})
        (rec,) = mergequeue.records(write.did("comment")[0][3])
        self.assertEqual((rec["sha"], rec["issue"], rec["approvals"], rec["writers"]), (SHA, 7, [501], ["claude"]))
        self.assertEqual(write.did("merge"), [])

    def test_they_queue_a_closed_file_too(self):
        self.assertEqual(len(self.run_act({}, files=("broker/broker.py", GATED)).did("comment")), 1)
        self.assertEqual(self.run_act({}, files=(".github/workflows/ci.yml",)).did("comment"), [], "GitHub merges no workflow for the App")

    def test_the_plans_word_alone_queues_nothing(self):
        for lines, over in (((), {}), (({"model": "claude-sonnet"},), {}), (({},), {"approvals": []}), (({},), {"writers": []}), (({},), {"queue": False}),
                            (({"cid": 501}, {"said": "request_changes", "cid": 502}), {}), (({},), {"files": (GATED, CLOSED)})):
            with self.subTest(lines=lines, over=over):
                write = self.run_act(*lines, **over)
                self.assertEqual((write.did("comment"), write.did("merge"), write.did("add_labels")), ([], [], []))


class PlanAGhosts(unittest.TestCase):
    """A ghost's pull request on a gated path, from its run's own two reviews to the queue."""
    MOVED = "e" * 40

    def plan(self, *lines, files=(GATED,), family="claude", moved=(), c=None, labels=("agent",), issue_labels=("agent-ready",), check="success", dirty=False):
        gh = FakeGitHub()
        gh.add_repo("control")
        gh.add_issue("control", 7, issue_labels)
        gh.items["control"][-1].setdefault("created_at", fx.ago(hours=5))
        gh.add_pull("control", 12, 7, labels=labels)
        gh.checks[("control", SHA)] = [fx.check(conclusion=check)]
        if dirty:
            gh.pulls[("control", 12)].update(mergeable=False, mergeable_state="dirty")
        start = fx.started("control", 7)
        start["body"] = start["body"].replace(" -->", f" family={family} -->", 1) if family != "claude" else start["body"]
        gh.run_ledger(*([start] if family else []))
        gh.state_issue("Reviews", 2, list(lines))
        tip = self.MOVED if moved else TIP
        gh.tips["control"] = tip
        gh.searches = {f"repos/acme/control/compare/{tip}...{SHA}": {"status": "ahead", "files": [{"filename": f} for f in files]},
                       f"repos/acme/control/compare/{TIP}...{self.MOVED}": {"status": "ahead", "files": [{"filename": f} for f in moved]}}
        with mock.patch.object(planner._Planner, "merge_queue", lambda self, name: name == "control"):
            return planner.build_plan(c or cfg(), gh, fx.NOW, 2)

    def acts(self, p, kind):
        return [a for a in p["actions"] if a["type"] == kind]

    def mine(self, **over):
        return line(issue=7, run=fx.work_run("control", 7), **over)

    def test_queued_on_its_runs_two_reviews(self):
        (merge,) = self.acts(self.plan(self.mine()), "merge")
        self.assertEqual((merge["queue"], merge["approvals"], merge["writers"]), (True, [501], ["claude"]))

    def test_the_default_branch_moving_asks_for_no_new_review(self):
        for moved in (("docs/other.md",), (GATED,)):
            p = self.plan(self.mine(), moved=moved)
            self.assertEqual((len(self.acts(p, "merge")), self.acts(p, "review")), (1, []), moved)

    def test_who_wrote_it_comes_from_the_run_ledger_not_from_the_verdict(self):
        gpt = self.mine(gate="other-model", model="claude-sonnet", writer="gpt")
        self.assertEqual(self.acts(self.plan(gpt, family="gpt"), "merge")[0]["writers"], ["gpt"])
        for p in (self.plan(self.mine(), family="gpt"), self.plan(gpt), self.plan(self.mine(), family="")):
            self.assertEqual(self.acts(p, "merge"), [])

    def test_one_family_or_a_persons_file_waits_for_a_person(self):
        for p in (self.plan(self.mine(model="claude-sonnet")), self.plan(self.mine(), files=("policy.yml",)), self.plan(self.mine(), files=(GATED, CLOSED)),
                  self.plan(self.mine(), c=cfg(BUSINESS.replace("gated_merge: two_approvals", "gated_merge: person")))):
            self.assertEqual((self.acts(p, "merge"), self.acts(p, "review")), ([], []))
            self.assertTrue(any("a person merges" in w["why"] for w in p["waiting"] if w["number"] == 12), p["waiting"])

    def test_a_change_two_families_wrote_is_written_again_before_anything_else_is_spent_on_it(self):
        """What the move does is tests/test_one_family.py's; here, when it is asked for."""
        real, asked = planner._Planner.writers, []

        def again(this, repo, number, pull, labels, sha):
            asked.append((repo, number, pull["number"], sha))
            return True
        with mock.patch.object(planner._Planner, "write_again", again):
            with mock.patch.object(planner._Planner, "writers", lambda this, repo, issue: real(this, repo, issue) | {"gpt"}):
                p = self.plan(self.mine())
                self.assertEqual((asked, self.acts(p, "merge"), self.acts(p, "review")), ([("control", 7, 12, SHA)], [], []))
                asked.clear()
                for kw in (dict(files=("policy.yml",)), dict(files=(GATED, CLOSED)), dict(files=("docs/a.md",)), dict(labels=("agent", controlpaths.GATED_LABEL)),
                           dict(issue_labels=("agent-ready", controlpaths.GATED_LABEL)), dict(c=cfg(BUSINESS.replace("gated_merge: two_approvals", "gated_merge: person")))):
                    p = self.plan(self.mine(), **kw)
                    self.assertEqual(asked, [], kw)
                    said = [line for line in p["groom_report"] if "left as it is: control#7 (" in line]
                    self.assertEqual(len(said), 1 if controlpaths.GATED_LABEL in str(kw) else 0, kw)
                refused = line(issue=7, cid=509, said="request_changes", run=fx.work_run("control", 7))
                for lines, kw in (((), {}), ((self.mine(), refused), {}), ((self.mine(),), dict(check="failure")), ((self.mine(),), dict(dirty=True)),
                                  ((self.mine(writer=""),), {})):
                    asked.clear()
                    p = self.plan(*lines, **kw)
                    self.assertEqual((asked, [a["type"] for a in p["actions"] if a["type"] in ("merge", "review", "work", "queue_reruns") and a.get("mode") != "new"]),
                                     ([("control", 7, 12, SHA)], []), (len(lines), kw))
                asked.clear()
                with mock.patch.object(planner._Planner, "control_files", lambda *a: (None, "GitHub answered 502")):
                    p = self.plan()
                self.assertEqual((asked, self.acts(p, "review")), ([], []), "not known which files: no review meanwhile")
                self.assertTrue(any("could not be read" in w["why"] for w in p["waiting"] if w["number"] == 12), p["waiting"])
            with mock.patch.object(planner._Planner, "writers", lambda this, repo, issue: {"claude", "lab"}):
                self.assertEqual((len(self.acts(self.plan(self.mine()), "merge")), asked), (1, []), "GPT and Gemini are left")

    def test_an_approval_from_before_is_reviewed_once_more(self):
        p = self.plan(self.mine(writer=""))
        self.assertEqual((self.acts(p, "merge"), len(self.acts(p, "review"))), ([], 1))

    def test_a_reviewer_that_keeps_failing_is_not_asked_for_ever(self):
        tries = cfg().limit("review_tries")
        failed = [self.mine(said="unavailable", risk="high", writer="", cid=600 + n, at="2026-11-27T08:00:00Z") for n in range(tries)]
        self.assertEqual(self.acts(self.plan(*failed[:1], self.mine(writer="")), "review")[0]["sha"], SHA)
        self.assertEqual(self.acts(self.plan(*failed, self.mine(writer="")), "review"), [])

    def test_a_refusal_no_reader_of_verdicts_counts_still_refuses(self):
        for refusal in (line(said="request_changes", cid=400, issue=7, run=1), line(said="request_changes", cid=400, issue=44, run=fx.work_run("control", 44))):
            p = self.plan(refusal, self.mine())
            self.assertEqual((self.acts(p, "merge"), self.acts(p, "review")), ([], []))

    def test_a_ticket_older_than_the_ledger_that_is_read_has_writers_nobody_can_name(self):
        real = FakeGitHub.add_issue
        def old(this, *a, **k):
            real(this, *a, **k)
            this.items["control"][-1]["created_at"] = "2026-09-30T23:59:59Z"
        with mock.patch.object(FakeGitHub, "add_issue", old):
            p = self.plan(self.mine())
        self.assertEqual((self.acts(p, "merge"), self.acts(p, "review")), ([], []))
        self.assertTrue(any("which model family wrote it" in w["why"] for w in p["waiting"]), p["waiting"])

    def test_an_edited_line_of_the_run_ledger_names_no_writer(self):
        """It may have named another family, or another ticket: every ticket made before it was written waits for a person."""
        real = planner.markers.run_entries
        for made, merges in (("2099-01-01T00:00:00Z", 0), ("2020-01-01T00:00:00Z", 1)):
            def edited(comments, author):
                if not any(c.get("id") == 990 for c in comments):
                    comments.append({"id": 990, "body": "", "user": {"login": ACTIONS_BOT}, "created_at": made, "updated_at": "2099-01-02T00:00:00Z"})
                return real(comments, author)
            with self.subTest(made), mock.patch.object(planner.markers, "run_entries", edited):
                self.assertEqual(len(self.acts(self.plan(self.mine()), "merge")), merges)

    def test_a_writer_of_an_earlier_labelling_counts(self):
        real = planner._Planner.writers
        def with_earlier(this, repo, issue):
            if not getattr(this, "_earlier", False):
                this._earlier = True
                mine = next(line for line in this.run_lines if line["issue"] == issue and line["kind"] == "start")
                this.run_lines.append({**mine, "epoch": "20260101000000", "family": "gpt"})
            return real(this, repo, issue)
        with mock.patch.object(planner._Planner, "writers", with_earlier):
            p = self.plan(self.mine())
        self.assertEqual((self.acts(p, "merge"), self.acts(p, "review")), ([], []))


ROOT = Path(act.__file__).resolve().parent.parent


def may_not_look(hub):
    """The stand-in with what GitHub gives a token of contents, pull requests and issues alone (tick.yml's write token):
    "Resource not accessible by integration", 403, for checks, statuses and workflow runs."""
    def no(*a, **k):
        raise GitHubError(403, "GET", "x", "Resource not accessible by integration")
    real = hub.paginate
    hub.check_runs = hub.statuses = hub.runs_for_sha = hub.refresh_workflow_run = no
    hub.paginate = lambda path, *a, **k: no() if "/actions/" in path else real(path, *a, **k)
    return hub


class TheTickHandsActItsReadToken(unittest.TestCase):
    def test_it_does(self):
        import yaml
        steps = yaml.safe_load((ROOT / ".github/workflows/tick.yml").read_text(encoding="utf-8"))["jobs"]["tick"]["steps"]
        by_id = {s["id"]: s for s in steps if s.get("id")}
        self.assertEqual(by_id["act"]["env"]["READ_TOKEN"], "${{ steps.read-token.outputs.token }}")
        for what in ("checks", "statuses", "actions", "contents", "pull-requests"):
            self.assertEqual(by_id["read-token"]["with"][f"permission-{what}"], "read")
        self.assertEqual({k for k in by_id["read-token"]["with"] if k.startswith("permission-") and by_id["read-token"]["with"][k] != "read"}, set())

    def test_main_makes_the_actor_with_it(self):
        made = []
        with tempfile.TemporaryDirectory() as folder:
            plan = Path(folder) / "plan.json"
            plan.write_text('{"actions": []}', encoding="utf-8")
            for token in ("reads", ""):
                env = {"AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": "acme/control", "WRITE_TOKEN": "writes", "CONTROL_TOKEN": "own", "READ_TOKEN": token}
                with mock.patch.object(act.config, "load", cfg), mock.patch.object(act, "GitHub", lambda t, **k: mock.Mock(token=t)), mock.patch.dict(os.environ, env), \
                        mock.patch.object(act.Actor, "run", lambda self, plan: made.append(self.read.token)), mock.patch("sys.stdout"):
                    act.main([str(plan)])
        self.assertEqual(made, ["reads", "writes"])


class Act(unittest.TestCase):
    def run_act(self, *lines, **over):
        write, control = may_not_look(Hub(files=over.get("files", (GATED,)))), Hub(*lines)
        read = Hub(files=over.pop("files", (GATED,)))
        a = {"type": "builder_merge", "repo": "control", "pr": 12, "sha": SHA, "base": "main", "queue": True, "method": "squash", "title": "Make the thing",
             "why": "approved", "approved_run": 77, "approvals": [501], "writers": ["claude"], "approved_by": "a (gpt) and b (gemini)", **over}
        act.Actor(cfg(), write, control, "main", read=read).run({"actions": [a]})
        return write

    def test_it_reads_the_ledger_again_before_it_queues(self):
        write = self.run_act(line())
        (rec,) = mergequeue.records(write.did("comment")[0][3])
        self.assertEqual((rec["sha"], rec["approvals"], rec["writers"]), (SHA, [501], ["claude"]))
        self.assertIn("two models approved this exact commit", rec["message"])
        self.assertEqual(write.did("merge"), [])

    def test_the_plans_word_alone_queues_nothing(self):
        for write in (self.run_act(), self.run_act(line(model="claude-sonnet")), self.run_act(line(), approvals=[]),
                      self.run_act(line(), writers=["claude", "gemini"]), self.run_act(line(), files=(GATED, CLOSED)), self.run_act(line(), queue=False)):
            self.assertEqual((write.did("comment"), write.did("add_labels"), write.did("merge")), ([], [], []))

    def test_an_ordinary_change_names_no_approvals(self):
        write = self.run_act(files=("docs/a.md",))
        (rec,) = mergequeue.records(write.did("comment")[0][3])
        self.assertNotIn("approvals", rec)


if __name__ == "__main__":
    unittest.main()
