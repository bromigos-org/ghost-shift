"""A finished review's verdict and GitHub's rate limit (ticket 1230;
agentlib/keptverdict.py, review.py `report`, the planner's `kept_verdict`,
act.py `kept_verdict`; docs/how-it-works.md, "GitHub's rate limit").

On 3 December 2026 review run 47035317824 finished its review of control#1090
and failed in "Write the verdict" on `403 API rate limit exceeded for
installation`: the review was thrown away and the next tick started another.
Now the report waits for the reset GitHub names, at most 30 minutes, and
writes; past that it keeps exactly the verdict it would have written in the
run's artifact, and the next tick writes it, once, as that run's verdict.
"""

import hashlib
import io
import json
import os
import re
import unittest
import urllib.error
import zipfile
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import CONTROL, NOW, SHA, SHA2, FakeGitHub
from test_review_and_schedule import Base

import act as act_script
import review
from agentlib import effectivescope, keptverdict, markers, planner, unstick
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, RateLimited

EPOCH_NOW = NOW.timestamp()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


class Headers(dict):
    def get(self, name, default=None):
        return next((v for k, v in self.items() if k.lower() == name.lower()), default)


def limited(reset_in: int, now: float = EPOCH_NOW):
    """GitHub's refusal for the installation's primary limit, as it answers."""
    return (403, Headers({"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(now + reset_in)),
                          "x-ratelimit-resource": "core"}),
            b'{"message":"API rate limit exceeded for installation. If you reach out to GitHub Support for help, please include the request ID."}')


def ok(body):
    return (200, Headers({"x-ratelimit-remaining": "4000", "x-ratelimit-limit": "5000", "x-ratelimit-reset": str(int(EPOCH_NOW + 3600))}),
            json.dumps(body).encode())


class ControlRepo:
    """The control repository as a real client sees it over HTTP: this
    month's Reviews ledger, and its comments endpoint, whose answers a test
    scripts (a refusal for the limit, then a write that goes through)."""

    def __init__(self, posts):
        self.now = EPOCH_NOW
        self.slept = []
        self.posts = list(posts)
        self.written = []
        self.client = GitHub("t", sleep=self.sleep, clock=lambda: self.now)

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def answer(self, request):
        path = request.full_url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if request.get_method() == "GET" and path == f"repos/acme/{CONTROL}/issues":
            return ok([{"number": 2, "title": "Reviews 2026-11", "state": "open", "comments": len(self.written), "labels": [{"name": "agent-state"}], "user": {"login": ACTIONS_BOT}}])
        if request.get_method() == "GET" and path == f"repos/acme/{CONTROL}/issues/2/comments":
            return ok([fx.comment(text, user=ACTIONS_BOT) for text in self.written])
        if request.get_method() == "POST" and path == "graphql":
            return ok({"data": {"repository": {"issues": {
                "nodes": [{"number": 2, "title": "Reviews 2026-11", "state": "OPEN",
                           "author": {"__typename": "Bot", "login": ACTIONS_BOT}}],
                "pageInfo": {"hasNextPage": False, "endCursor": None}}}}})
        if request.get_method() == "POST" and path == f"repos/acme/{CONTROL}/issues/2/comments":
            answer = self.posts.pop(0)
            status, headers, body = answer(self.now) if callable(answer) else answer
            if status == 201 or status == 200:
                self.written.append(json.loads(request.data)["body"])
            return status, headers, body
        raise AssertionError(f"not expected: {request.get_method()} {path}")

    def opener(self):
        outer = self

        class Answer(io.BytesIO):
            def __init__(self, status, headers, body):
                super().__init__(body)
                self.status, self.headers = status, headers

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class Opener:
            def open(self, request, timeout=None):
                status, headers, body = outer.answer(request)
                if status >= 400:
                    raise urllib.error.HTTPError(request.full_url, status, "refused", headers, io.BytesIO(body))
                return Answer(status, headers, body)
        return mock.patch("urllib.request.build_opener", lambda *a: Opener())


class Report(Base):
    """The report step: it waits for the reset, at most 30 minutes in all,
    then writes; past that it keeps the verdict and fails."""

    module = review

    def setUp(self):
        super().setUp()
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=SHA, IN_ACCOUNT="1")
        self.gh.pulls[("app", 12)] = fx.pull(12, 7)
        self.assertEqual(review.fetch(), 0)
        self.put("agent-review", "engine.json", {"status": "ok", "note": "", "engine": "gate"})
        self.put("agent-review", "answer.txt", fx.answer("approve", "low", ["Does what #7 asks."],
                                                        reviewed=json.loads(self.get("agent-review", "meta.json"))["changed"]))

    def run_report(self, posts):
        repo = ControlRepo(posts)
        self.tokens["CONTROL_TOKEN"] = repo.client
        with repo.opener():
            code = review.report()
        return code, repo

    def kept(self):
        path = os.path.join(self.tmp.name, keptverdict.FOLDER, keptverdict.FILE)
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    def test_a_limit_that_resets_in_five_minutes_is_waited_for_and_the_verdict_written(self):
        code, repo = self.run_report([limited(300), (201, Headers({}), b'{"id": 1}')])
        self.assertEqual(code, 0)
        self.assertEqual(repo.slept, [301])
        (line,) = repo.written
        fields = markers.parse_review_marker(line)
        self.assertEqual((fields["verdict"], fields["risk"], fields["sha"], fields["run"], fields["repo"], fields["issue"]), ("approve", "low", SHA, "5", "app", "7"))
        self.assertIsNone(self.kept(), "nothing is kept when the verdict was written")
        self.assertEqual(len(self.gh.did("comment")), 1, "the pull request still gets its copy")

    def test_a_limit_two_hours_away_keeps_exactly_the_verdict_and_fails(self):
        code, repo = self.run_report([limited(2 * 3600)])
        self.assertEqual(code, 1)
        self.assertEqual((repo.slept, repo.written), ([], []), "a wait past 30 minutes is not begun")
        kept = self.kept()
        self.assertEqual({k: kept[k] for k in ("kept", "run", "repo", "pr", "issue", "sha")}, {"kept": 2, "run": 5, "repo": "app", "pr": 12, "issue": 7, "sha": SHA})
        self.assertIn("403", kept["why"])
        # Exactly what would have been written: the same report, with the allowance there.
        os.remove(os.path.join(self.tmp.name, keptverdict.FOLDER, keptverdict.FILE))
        self.gh.log.clear()
        _code, again = self.run_report([(201, Headers({}), b'{"id": 1}')])
        self.assertEqual(again.written, [kept["comment"]])
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, keptverdict.FOLDER)), [])

    def test_the_wait_is_thirty_minutes_in_all(self):
        # Twenty minutes, then another twenty: the second is past the step's wait.
        code, repo = self.run_report([lambda now: limited(20 * 60, now), lambda now: limited(20 * 60, now)])
        self.assertEqual((code, repo.slept), (1, [20 * 60 + 1]))
        self.assertIsNotNone(self.kept())

    def test_no_limit_no_change(self):
        code, repo = self.run_report([(201, Headers({}), b'{"id": 1}')])
        self.assertEqual((code, repo.slept, len(repo.written)), (0, [], 1))
        self.assertIsNone(self.kept())

    def test_the_workflow_keeps_the_file_and_has_the_time(self):
        with open(os.path.join(ROOT, ".github", "workflows", "review.yml"), encoding="utf-8") as handle:
            text = handle.read()
        job = text.partition("\n  report:\n")[2].partition("\n  wake:\n")[0]
        self.assertGreaterEqual(int(re.search(r"(?m)^    timeout-minutes: ([0-9]+)$", job).group(1)), review.REPORT_LIMIT_WAIT // 60 + 10)
        step = job.partition("- name: Keep the unwritten verdict for the next tick")[2].partition("- name:")[0]
        self.assertIn("if: failure()", step)
        self.assertIn(f"name: {keptverdict.ARTIFACT}-${{{{ needs.review.outputs.suffix }}}}\n", step)
        self.assertIn(f"path: ${{{{ runner.temp }}}}/{keptverdict.FOLDER}/{keptverdict.FILE}\n", step)
        self.assertLess(job.index("Write the verdict\n"), job.index("Keep the unwritten verdict"))
        self.assertLess(job.index("Keep the unwritten verdict"), job.index("Remove the answer"))


def kept_zip(run, sha=SHA, comment_run=None, comment_sha=None, issue=7, pr=12, extra=None, legacy=False, binding=None):
    """A review run's artifact as the report step leaves it, and GitHub's record of it."""
    comment = markers.review_marker("approve", "low", comment_sha or sha, repo="app", issue=issue, base=fx.TIP, run=comment_run or run)
    comment += f"\napp, issue #{issue}, commit {sha[:12]}: Approved (engine gate)\n- Does what #7 asks."
    binding = binding or keptverdict.Binding(markers.task_hash("An issue", ""), "0", "none")
    document = keptverdict.document(run, "app", pr, issue, sha, comment, "403 on GET issues", binding=binding)
    if legacy:
        document["kept"] = 1
        document.pop("binding")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(keptverdict.FILE, json.dumps(document))
        for name, text in (extra or {}).items():
            archive.writestr(name, text)
    raw = buffer.getvalue()
    return {"id": run + 7, "name": f"{keptverdict.ARTIFACT}-{run:016x}", "created_at": markers.iso(NOW), "digest": f"sha256:{hashlib.sha256(raw).hexdigest()}"}, raw, comment


class NextTick(unittest.TestCase):
    """The next tick writes a kept verdict once, as that run's, and refuses
    one from another run or for another head."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(CONTROL)
        pull = self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", pull["head"]["sha"])] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [])
        self.gh.run_ledger(fx.started("app", 7, epoch="0", task=markers.task_hash("An issue", "")))

    def failed_review(self, sha=SHA, branch="main", **kept):
        run = fx.register(7_000_000 + len(fx.RUN_INFOS), "review.yml", f"review app#12 {sha}", branch=branch)
        self.gh.runs.append(dict(fx.RUN_INFOS[run], conclusion="failure"))
        artifact, raw, comment = kept_zip(run, sha=sha, **kept)
        self.gh.artifacts[(run, keptverdict.ARTIFACT)] = (artifact, raw)
        return run, comment

    def plan(self):
        # What it reads of a scope counts for a while after NOW: by the machine's own clock a test of it failed from some day on.
        with mock.patch.object(effectivescope.runtime, "now", lambda: NOW):
            return planner.build_plan(fx.cfg(), self.gh, NOW, 2, ())

    def act(self, p):
        actor = act_script.Actor(fx.cfg(), self.gh, self.gh, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}), mock.patch.object(act_script.runtime, "now", lambda: NOW):
            actor.run({"actions": [a for a in p["actions"] if a["type"] == "kept_verdict"]})
        return actor

    def kinds(self, p):
        return [a["type"] for a in p["actions"] if a.get("repo") == "app"]

    def test_a_kept_verdict_is_written_once_as_that_runs(self):
        run, comment = self.failed_review()
        p = self.plan()
        (action,) = [a for a in p["actions"] if a["type"] == "kept_verdict"]
        self.assertEqual((action["run"], action["sha"], action["comment"]), (run, SHA, comment))
        self.assertNotIn("review", self.kinds(p), "no other review is started")
        actor = self.act(p)
        (written,) = [entry[3] for entry in self.gh.log if entry[0] == "comment"]
        fields = markers.parse_review_marker(written)
        self.assertEqual((fields["run"], fields["posted"], fields["sha"]), (str(run), str(fx.TICK_RUN), SHA))
        self.assertTrue(written.startswith(comment.split("\n")[0][:-4] + f" posted={fx.TICK_RUN} -->\n"))
        self.assertEqual(actor.results[-1][0], "kept verdict written")
        # The next tick: the verdict counts (the approval merges), and nothing is written again.
        self.gh.comment_map[(CONTROL, 2)] = [fx.comment(written, user=ACTIONS_BOT, at=markers.iso(NOW))]
        p = self.plan()
        self.assertEqual(self.kinds(p), ["merge"])
        self.assertEqual(p["actions"][0]["approved_run"], run)
        # Act, given the same action again, sees the line and writes nothing.
        self.gh.log.clear()
        self.act({"actions": [dict(action)]})
        self.assertEqual([entry for entry in self.gh.log if entry[0] == "comment"], [])

    def test_new_authenticated_narrowing_after_plan_holds_the_saved_verdict(self):
        self.failed_review()
        plan = self.plan()
        narrowing = unstick.comment(("app", 7), "blocked", "narrow", False, "issue", 123,
                                   markers.task_hash("An issue", ""), fx.TICK_RUN,
                                   {"why": "Keep only the lookup", "done_when": "Exact paths match"}, None)
        self.gh.state_issue("Unstick", 90, [fx.comment(narrowing, user=ACTIONS_BOT, at=markers.iso(NOW))])
        actor = self.act(plan)
        self.assertEqual(self.gh.did("comment"), [])
        self.assertEqual(actor.results[-1][0], "kept verdict held")
        self.assertNotIn("work", self.kinds(self.plan()))

    def test_legacy_verdict_is_preserved_and_gets_a_fresh_same_head_review(self):
        run, _ = self.failed_review(legacy=True)
        artifact = self.gh.artifacts[(run, keptverdict.ARTIFACT)]
        plan = self.plan()
        self.assertEqual(self.kinds(plan), ["review"])
        self.assertEqual(plan["actions"][0]["sha"], SHA)
        self.assertIn("fresh review required", plan["actions"][0]["why"])
        actor = act_script.Actor(fx.cfg(), self.gh, self.gh, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}), mock.patch.object(act_script.runtime, "now", lambda: NOW):
            actor.run({"actions": plan["actions"]})
        dispatched = self.gh.did("dispatch")
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0][1], "review.yml")
        self.assertEqual(dispatched[0][3]["sha"], SHA)
        self.assertEqual(self.gh.artifacts[(run, keptverdict.ARTIFACT)], artifact)

    def test_task_or_epoch_changed_requests_review_without_a_writer(self):
        for binding in (keptverdict.Binding("a" * 32, "0", "none"),
                        keptverdict.Binding(markers.task_hash("An issue", ""), "20261127T190000Z", "none")):
            with self.subTest(binding=binding):
                self.gh.runs.clear()
                self.failed_review(binding=binding)
                self.assertEqual(self.kinds(self.plan()), ["review"])

    def test_act_refuses_a_missing_or_invalid_binding_even_if_planned(self):
        self.failed_review()
        plan = self.plan()
        for binding in (None, {"task_hash": "bad", "epoch": "0", "scope_digest": "none"}):
            with self.subTest(binding=binding):
                plan["actions"][0]["binding"] = binding
                actor = self.act(plan)
                self.assertEqual(actor.results[-1][0], "kept verdict held")
                self.assertEqual(self.gh.did("comment"), [])

    def test_task_or_head_changed_after_plan_holds_before_writing(self):
        self.failed_review()
        plan = self.plan()
        self.gh.pulls[("app", 12)]["head"]["sha"] = SHA2
        actor = self.act(plan)
        self.assertEqual(actor.results[-1][0], "kept verdict held")
        self.assertEqual(self.gh.did("comment"), [])
        self.gh.pulls[("app", 12)]["head"]["sha"] = SHA
        self.gh.add_issue("app", 7)
        actor = self.act(plan)
        self.assertEqual(actor.results[-1][0], "kept verdict held")
        self.assertEqual(self.gh.did("comment"), [])

    def test_unchanged_narrowed_scope_replays_only_with_publication_provenance(self):
        task = markers.task_hash("An issue", "")
        self.gh.add_issue("app", 7)
        self.gh.items["app"][-1].update(title="An issue", body="")
        self.gh.branch_pulls[("app", markers.branch_for(7))] = [self.gh.pulls[("app", 12)]]
        epoch = markers.epoch_of(NOW - timedelta(hours=1))
        self.gh.comment_map[(CONTROL, 3)] = [fx.started("app", 7, epoch=epoch, task=task)]
        narrowing = unstick.comment(("app", 7), "blocked", "narrow", False, "issue", 123, task, fx.TICK_RUN,
                                   {"why": "Keep only the lookup", "done_when": "Exact paths match",
                                    "task_card": "app#7", "task_hash": task, "task_at": fx.ago(minutes=65)}, None)
        self.gh.state_issue("Unstick", 90, [fx.comment(narrowing, user=ACTIONS_BOT, at=fx.ago(minutes=65))])
        inputs = {"repo": "app", "issue": 7, "task_hash": task, "epoch": epoch}
        with mock.patch.object(effectivescope.runtime, "now", lambda: NOW):
            scope = effectivescope.resolve(self.gh, fx.cfg(), inputs)
        self.failed_review(binding=keptverdict.Binding(task, epoch, scope.digest))
        publication = effectivescope.publication_marker(inputs, scope, SHA, fx.work_run("app", 7))
        self.gh.comment_map[(CONTROL, 2)] = [fx.comment(publication, user=ACTIONS_BOT)]
        plan = self.plan()
        self.assertNotIn("work", self.kinds(plan))
        self.gh.comment_map[(CONTROL, 2)] = []
        actor = self.act(plan)
        self.assertEqual(actor.results[-1][0], "kept verdict held")
        self.assertEqual(self.gh.did("comment"), [])
        self.gh.comment_map[(CONTROL, 2)] = [fx.comment(publication, user=ACTIONS_BOT)]
        actor = self.act(plan)
        self.assertEqual(actor.results[-1][0], "kept verdict written")
        self.assertEqual(len(self.gh.did("comment")), 1)

    def test_untrusted_narrowing_cannot_change_the_scope_and_read_failure_holds(self):
        self.failed_review()
        plan = self.plan()
        narrowing = unstick.comment(("app", 7), "blocked", "narrow", False, "issue", 123,
                                   markers.task_hash("An issue", ""), fx.TICK_RUN,
                                   {"why": "Forged", "done_when": "Anything passes"}, None)
        self.gh.state_issue("Unstick", 90, [fx.comment(narrowing, user="mallory", at=markers.iso(NOW))])
        actor = self.act(plan)
        self.assertEqual(actor.results[-1][0], "kept verdict written")
        self.gh.log.clear()
        original = self.gh.comments

        def read(org, repo, issue, since=None):
            if issue == 90:
                raise GitHubError(503, "GET", "comments", "not available")
            return original(org, repo, issue, since)

        with mock.patch.object(self.gh, "comments", side_effect=read):
            actor = self.act(plan)
        self.assertEqual(actor.results[-1][0], "kept verdict held")
        self.assertEqual(self.gh.did("comment"), [])

    def test_a_posted_line_counts_only_from_a_tick_run_and_for_that_review_run(self):
        run, comment = self.failed_review()
        line = keptverdict.posted(comment, fx.TICK_RUN)
        # By a run that is not the tick's (the review run itself, long after it ended).
        other = keptverdict.posted(comment, fx.work_run("app", 7))
        self.gh.comment_map[(CONTROL, 2)] = [fx.comment(other, user=ACTIONS_BOT, at=markers.iso(NOW))]
        self.assertNotIn("merge", self.kinds(self.plan()))
        # For a review run of another commit.
        stranger = fx.review_run("app", 12, SHA2)
        moved = keptverdict.posted(comment.replace(f"run={run}", f"run={stranger}"), fx.TICK_RUN)
        self.gh.comment_map[(CONTROL, 2)] = [fx.comment(moved, user=ACTIONS_BOT, at=markers.iso(NOW))]
        self.assertNotIn("merge", self.kinds(self.plan()))
        self.gh.comment_map[(CONTROL, 2)] = [fx.comment(line, user=ACTIONS_BOT, at=markers.iso(NOW))]
        self.assertEqual(self.kinds(self.plan()), ["merge"])

    def test_one_from_another_run_is_refused(self):
        stranger = fx.review_run("app", 12, SHA)
        self.failed_review(comment_run=stranger)
        p = self.plan()
        self.assertNotIn("kept_verdict", self.kinds(p))
        (started,) = [a for a in p["actions"] if a["type"] == "review"]
        self.assertIn("kept verdict is not used: the verdict is not this run's, for this commit", started["why"])

    def test_one_for_a_changed_head_is_refused(self):
        # A run of an earlier head: never looked at.
        self.failed_review(sha=SHA2)
        self.assertEqual(self.kinds(self.plan()), ["review"])
        # A run of this head whose kept verdict is for another commit.
        self.gh.runs.clear()
        self.failed_review(comment_sha=SHA2)
        p = self.plan()
        self.assertNotIn("kept_verdict", self.kinds(p))
        self.assertIn("kept verdict is not used", [a for a in p["actions"] if a["type"] == "review"][0]["why"])

    def test_a_tampered_or_strange_artifact_or_run_is_refused(self):
        run, _ = self.failed_review()
        artifact, raw = self.gh.artifacts[(run, keptverdict.ARTIFACT)]
        self.gh.artifacts[(run, keptverdict.ARTIFACT)] = (dict(artifact, digest="sha256:" + "0" * 64), raw)
        self.assertIn("does not match the digest", self.plan()["actions"][0]["why"])
        self.gh.runs.clear()
        self.failed_review(extra={"other.txt": "x"})
        self.assertIn("not the one file it should be", self.plan()["actions"][0]["why"])
        # A run on another branch is not our own review run.
        self.gh.runs.clear()
        self.failed_review(branch="feature")
        self.assertEqual(self.kinds(self.plan()), ["review"])

    def test_a_run_the_ledger_names_already_is_not_written_again(self):
        run, comment = self.failed_review()
        self.gh.comment_map[(CONTROL, 2)] = [fx.ledger("app", 7, SHA2, "approve", "low", run=run)]
        self.assertNotIn("kept_verdict", self.kinds(self.plan()))

    def test_no_failed_review_no_change(self):
        self.assertEqual(self.kinds(self.plan()), ["review"])
        self.assertEqual(self.gh.artifacts, {})


class Format(unittest.TestCase):
    def test_binding_survives_archive_and_malformed_binding_is_refused(self):
        binding = keptverdict.Binding("a" * 32, "20261127T190000Z", "b" * 64)
        artifact, raw, comment = kept_zip(3000001, binding=binding)
        saved, why = keptverdict.read(raw, artifact, 3000001, "app", 12, 7, SHA)
        self.assertEqual((saved, why), (keptverdict.Saved(comment, binding), ""))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            document = json.loads(archive.read(keptverdict.FILE))
        for bad in ({}, {"task_hash": "x", "epoch": "0", "scope_digest": "none"},
                    {"task_hash": "a" * 32, "epoch": "0", "scope_digest": "none", "extra": "x"}, "none"):
            with self.subTest(binding=bad):
                document["binding"] = bad
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w") as archive:
                    archive.writestr(keptverdict.FILE, json.dumps(document))
                changed = buffer.getvalue()
                record = dict(artifact, digest=f"sha256:{hashlib.sha256(changed).hexdigest()}")
                saved, why = keptverdict.read(changed, record, 3000001, "app", 12, 7, SHA)
                self.assertIsNone(saved)
                self.assertIn("binding", why)

    def test_pick_takes_the_newest_kept_verdict_of_the_run_only(self):
        name = keptverdict.ARTIFACT
        older = {"id": 1, "name": f"{name}-{'a' * 16}", "created_at": "2026-11-27T19:00:00Z"}
        newer = {"id": 2, "name": f"{name}-{'b' * 16}", "created_at": "2026-11-27T19:30:00Z"}
        others = [{"id": 3, "name": name, "created_at": "2026-11-27T19:59:00Z"}, {"id": 4, "name": f"review-out-{'c' * 16}"},
                  dict(newer, id=5, created_at="2026-11-27T19:59:00Z", expired=True)]
        self.assertEqual(keptverdict.pick([older, newer, *others])["id"], 2)
        self.assertIsNone(keptverdict.pick(others))

    def test_posted_names_the_tick_and_keeps_the_rest(self):
        _artifact, _raw, comment = kept_zip(3_000_001)
        line = keptverdict.posted(comment, 42)
        self.assertEqual(markers.parse_review_marker(line)["posted"], "42")
        (entry,) = markers.ledger_entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry.posted, entry.run, entry.reasons), (42, 3_000_001, ["Does what #7 asks."]))
        with self.assertRaises(ValueError):
            keptverdict.checked_comment(line, 3_000_001, "app", 7, SHA)
        with self.assertRaises(ValueError):
            keptverdict.posted("not a verdict", 42)


if __name__ == "__main__":
    unittest.main()
