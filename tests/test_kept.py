"""Answers Plan keeps for the next tick (agentlib/kept.py, the client's
conditional requests in agentlib/github.py, scripts/plan_kept.py; docs/how-it-works.md,
"What Plan cost").

The planner is a gated path, and these answers reach its decisions (the
ledgers, and the runs that check a ledger line's writer), so:

* a kept answer is only ever used when GitHub says it did not change (304),
  or, for a finished run and a ledger page, when it cannot have changed (a
  ledger page: the one read of the comments since says so, `LedgerPages`),
  and then it is byte for byte the answer before: the client's reads give
  the same values with the kept answers as without;
* only this repository's ledgers and finished runs are kept, never a target
  repository's read, never a run that was not finished: a remembered
  "in progress" is never read back as finished, nor the reverse;
* the next tick takes them only from tick.yml's own run on the default
  branch, started by the schedule or a dispatch, and anything out of place
  (another workflow, branch or event; a digest that does not match) means a
  full read, never a refusal that stops planning.
"""

import contextlib
import copy
import hashlib
import io
import json
import os
import re
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import zipfile
from datetime import timedelta
from unittest import mock

import fake_github as fx

import plan as plan_script
import plan_kept
from agentlib import kept as kept_mod, ledgerread, markers, plancost
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, OutOfTime, RateLimited

API = "https://api.github.com"
ORG, CONTROL = fx.ORG, fx.CONTROL
STATE = "agent-state"


class Headers(dict):
    def get(self, name, default=None):
        return next((v for k, v in self.items() if k.lower() == name.lower()), default)


class Server:
    """GitHub, for the client's transport: {url: (body, link)}, an ETag
    that is the body's own, and 304 when the request names it."""

    def __init__(self):
        self.pages: dict = {}
        self.asked: list = []

    def put(self, path, body, link=""):
        self.pages[f"{API}/{path}"] = (json.dumps(body).encode(), link)

    def opener(self, *handlers):
        server = self

        class Answer(io.BytesIO):
            def __init__(self, body, headers):
                super().__init__(body)
                self.status, self.headers = 200, Headers(headers)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class Opener:
            def open(self, request, timeout=None):
                url = request.full_url
                sent = request.get_header("If-none-match")
                server.asked.append((url, sent))
                body, link = server.pages[url]
                tag = '"' + hashlib.sha1(body).hexdigest() + '"'
                headers = {"ETag": tag, **({"Link": link} if link else {}), "X-RateLimit-Remaining": "4000", "X-RateLimit-Limit": "5000",
                           "X-RateLimit-Reset": "1796145600"}
                if sent == tag:
                    raise urllib.error.HTTPError(url, 304, "Not Modified", Headers(headers), io.BytesIO(b""))
                return Answer(body, headers)
        return Opener()


def control_server() -> Server:
    """The control repository: the ledgers' list (two issues of the bot's,
    one of a person's), the Runs ledger's comments over two pages, a
    person's issue's comments, a finished run and one in progress; and a
    target repository's issue."""
    s = Server()
    s.put(f"repos/{ORG}/{CONTROL}/issues?state=all&labels={STATE}&per_page=100", [
        {"number": 3, "title": "Runs 2026-11", "user": {"login": ACTIONS_BOT}, "labels": [{"name": STATE}]},
        {"number": 2, "title": "Reviews 2026-11", "user": {"login": ACTIONS_BOT}, "labels": [{"name": STATE}]},
        {"number": 9, "title": "Runs 2026-11", "user": {"login": "mallory"}, "labels": [{"name": STATE}]}])
    page2 = f"{API}/repositories/77/issues/3/comments?per_page=100&page=2"
    s.put(f"repos/{ORG}/{CONTROL}/issues/3/comments?per_page=100", [{"id": 1, "body": "line 1", "user": {"login": ACTIONS_BOT}}],
          link=f'<{page2}>; rel="next"')
    s.pages[page2] = (json.dumps([{"id": 2, "body": "line 2", "user": {"login": ACTIONS_BOT}}]).encode(), "")
    s.put(f"repos/{ORG}/{CONTROL}/issues/2/comments?per_page=100", [{"id": 5, "body": "verdict", "user": {"login": ACTIONS_BOT}}])
    s.put(f"repos/{ORG}/{CONTROL}/issues/9/comments?per_page=100", [{"id": 6, "body": "not a ledger", "user": {"login": "mallory"}}])
    s.put(f"repos/{ORG}/{CONTROL}/issues/3/comments?since=2026-11-20T00%3A00%3A00Z&per_page=100", [])
    s.put(f"repos/{ORG}/{CONTROL}/actions/runs/500", RUN_500)
    s.put(f"repos/{ORG}/{CONTROL}/actions/runs/501", RUN_501)
    s.put(f"repos/{ORG}/{CONTROL}/actions/runs?per_page=100", {"workflow_runs": [RUN_501, RUN_500]})
    s.put(f"repos/{ORG}/app/issues/3/comments?per_page=100", [{"id": 7, "body": "a target repository's", "user": {"login": "alice"}}])
    s.put(f"repos/{ORG}/app/actions/runs/500", {"id": 500, "status": "completed"})
    return s


RUN_500 = {"id": 500, "status": "completed", "path": ".github/workflows/tick.yml", "head_branch": "main", "event": "schedule",
           "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:05:00Z", "run_attempt": 1}
RUN_501 = {"id": 501, "status": "in_progress", "path": ".github/workflows/work.yml", "head_branch": "main", "event": "workflow_dispatch",
           "created_at": "2026-12-01T10:06:00Z", "updated_at": "2026-12-01T10:07:00Z", "run_attempt": 1}


def fresh_kept(entries=None):
    return kept_mod.Kept(ORG, CONTROL, STATE, ACTIONS_BOT, entries)


def reads(gh) -> list:
    """What a Plan reads of the control repository, and two things it must
    never keep."""
    return [gh.workflow_runs(ORG, CONTROL), gh.issues(ORG, CONTROL, labels=STATE, state="all"), gh.comments(ORG, CONTROL, 3), gh.comments(ORG, CONTROL, 2), gh.comments(ORG, CONTROL, 9),
            gh.comments(ORG, CONTROL, 3, since="2026-11-20T00:00:00Z"), gh.workflow_run(ORG, CONTROL, 500), gh.workflow_run(ORG, CONTROL, 501),
            gh.comments(ORG, "app", 3), gh.workflow_run(ORG, "app", 500)]


def tick(server, kept=None):
    gh = GitHub("no-token", api=API)
    gh.kept = kept
    with mock.patch("urllib.request.build_opener", server.opener):
        found = reads(gh)
    return gh, found


def carried(kept, run_id=42):
    """What the next tick loads from the file this tick left."""
    document = json.loads(json.dumps(kept.dump(run_id)))
    loaded, why = kept_mod.Kept.load(document, ORG, CONTROL, STATE, ACTIONS_BOT, run_id=run_id)
    assert not why, why
    return loaded


class SameAnswers(unittest.TestCase):
    def test_the_reads_give_the_same_values_and_only_what_changed_costs(self):
        server = control_server()
        plain, before = tick(server)
        first, with_first = tick(server, fresh_kept())
        self.assertEqual(with_first, before)
        self.assertEqual(first.not_modified, 0)
        second, with_second = tick(server, carried(first.kept))
        self.assertEqual(with_second, before)
        # The ledgers' list, both pages of the Runs ledger, the Reviews
        # ledger and a person's issue's comments: 5 answered 304 (within one
        # token, as here). A target repository's issue's comments are never
        # kept. The finished run: taken from the last tick's,
        # not asked at all.
        self.assertEqual((second.not_modified, second.kept.kept_used), (5, 1))
        self.assertEqual(second.calls, plain.calls - 1)
        # A changed ledger page is read afresh, and the new answer is the one used.
        server.put(f"repos/{ORG}/{CONTROL}/issues/2/comments?per_page=100", [{"id": 5, "body": "verdict"}, {"id": 8, "body": "new line"}])
        third, with_third = tick(server, carried(second.kept))
        self.assertEqual(with_third[3], [{"id": 5, "body": "verdict"}, {"id": 8, "body": "new line"}])
        self.assertEqual((third.not_modified, third.kept.kept_used), (4, 1))

    def test_only_this_repositorys_comments_and_finished_runs_are_kept(self):
        server = control_server()
        first, _ = tick(server, fresh_kept())
        kept = {entry["url"] for entry in first.kept.dump(1)["entries"]}
        self.assertEqual(kept, {
            f"{API}/repos/{ORG}/{CONTROL}/issues?state=all&labels={STATE}&per_page=100",
            f"{API}/repos/{ORG}/{CONTROL}/issues/3/comments?per_page=100", f"{API}/repositories/77/issues/3/comments?per_page=100&page=2",
            f"{API}/repos/{ORG}/{CONTROL}/issues/2/comments?per_page=100", f"{API}/repos/{ORG}/{CONTROL}/issues/9/comments?per_page=100",
            f"{API}/repos/{ORG}/{CONTROL}/actions/runs/500"})
        # Never with an ETag: a `since` read, a run in progress, a target
        # repository's run, its issue's comments.
        second, _ = tick(server, carried(first.kept))
        sent = {urllib.parse.urlsplit(url).path + "?" + urllib.parse.urlsplit(url).query: tag for url, tag in server.asked[-9:] if True}
        for path in (f"/repos/{ORG}/{CONTROL}/issues/3/comments?since=2026-11-20T00%3A00%3A00Z&per_page=100", f"/repos/{ORG}/{CONTROL}/actions/runs/501?",
                     f"/repos/{ORG}/app/actions/runs/500?", f"/repos/{ORG}/app/issues/3/comments?per_page=100"):
            self.assertIsNone(sent.get(path, sent.get(path.rstrip("?"))), path)
        # Another organisation's never.
        self.assertEqual(fresh_kept().kind(f"{API}/repos/other/{CONTROL}/issues/3/comments?per_page=100"), "")
        # Another page link than the one GitHub gave is not kept.
        self.assertEqual(fresh_kept().kind(f"{API}/repositories/77/issues/3/comments?page=2"), "")


class Runs(unittest.TestCase):
    """`run_ok` is a trust check: a run's answer is kept only once it was
    completed, and used only when GitHub says it did not change."""

    def test_a_run_in_progress_is_never_kept_and_always_read_afresh(self):
        server = control_server()
        first, _ = tick(server, fresh_kept())
        second, found = tick(server, carried(first.kept))
        self.assertEqual(found[7]["status"], "in_progress")
        asked = [tag for url, tag in server.asked if url.endswith(f"/repos/{ORG}/{CONTROL}/actions/runs/501")]
        self.assertEqual(asked, [None, None])
        # It finishes: read afresh, as finished, and only then kept.
        server.put(f"repos/{ORG}/{CONTROL}/actions/runs/501", {"id": 501, "status": "completed", "path": ".github/workflows/work.yml"})
        third, found = tick(server, carried(second.kept))
        self.assertEqual(found[7]["status"], "completed")
        self.assertIn(f"{API}/repos/{ORG}/{CONTROL}/actions/runs/501", {e["url"] for e in third.kept.dump(1)["entries"]})

    def test_a_kept_finished_run_started_again_reads_as_in_progress(self):
        """The runs listing Plan reads first shows it with another
        `run_attempt` and `updated_at`: the kept one is dropped and the run
        is read afresh."""
        server = control_server()
        first, _ = tick(server, fresh_kept())
        again = dict(RUN_500, status="in_progress", run_attempt=2, updated_at="2026-12-02T01:00:00Z")
        server.put(f"repos/{ORG}/{CONTROL}/actions/runs/500", again)
        server.put(f"repos/{ORG}/{CONTROL}/actions/runs?per_page=100", {"workflow_runs": [again, RUN_501]})
        second, found = tick(server, carried(first.kept))
        self.assertEqual(found[6]["status"], "in_progress")
        self.assertNotIn(f"{API}/repos/{ORG}/{CONTROL}/actions/runs/500", {e["url"] for e in second.kept.dump(1)["entries"]})

    def test_a_kept_run_is_used_without_asking_until_its_refresh(self):
        server = control_server()
        first, _ = tick(server, fresh_kept())
        url = f"{API}/repos/{ORG}/{CONTROL}/actions/runs/500"
        kept = carried(first.kept)
        bound = kept_mod._refresh_seconds(url)
        self.assertTrue(12 * 3600 <= bound <= 24 * 3600)
        read_at = kept._old[url]["read_at"]
        self.assertIsNotNone(kept.without_asking(url, read_at + bound - 1))
        self.assertIsNone(carried(first.kept).without_asking(url, read_at + bound + 1), "past its bound: read afresh")
        # Bounds spread over the day by each run's address.
        bounds = {kept_mod._refresh_seconds(f"{API}/repos/{ORG}/{CONTROL}/actions/runs/{n}") for n in range(1000, 1200)}
        self.assertGreater(max(bounds) - min(bounds), 10 * 3600)
        # Never a run of a target repository, never a run in progress.
        self.assertIsNone(kept.without_asking(f"{API}/repos/{ORG}/app/actions/runs/500"))
        self.assertIsNone(kept.without_asking(f"{API}/repos/{ORG}/{CONTROL}/actions/runs/501"))

    def test_a_kept_run_can_never_make_an_untrusted_line_trusted(self):
        """What a kept run says of a ledger line (agentlib/starts.py
        `run_checks_out`) against what GitHub says of it now, the run started
        again since, or not: whenever the kept one trusts a line, the run as
        it is now trusts it too. Older can only fail closed."""
        from datetime import timedelta
        from agentlib import markers, starts
        kept_run = dict(RUN_500)
        now_runs = [kept_run,
                    dict(RUN_500, status="in_progress", run_attempt=2, updated_at="2026-12-02T01:00:00Z"),
                    dict(RUN_500, status="queued", run_attempt=2, updated_at="2026-12-02T01:00:00Z"),
                    dict(RUN_500, status="completed", run_attempt=2, updated_at="2026-12-02T01:30:00Z"),
                    dict(RUN_500, status="completed", run_attempt=3, updated_at="2026-12-03T09:00:00Z")]
        created = markers.parse_time(RUN_500["created_at"])
        moments = [created + timedelta(minutes=m) for m in range(-30, 60 * 48, 7)] + [None]
        checked = 0
        for at in moments:
            for files in (("tick.yml",), ("work.yml",)):
                if not starts.run_checks_out(kept_run, files, "main", at=at):
                    continue
                for now in now_runs:
                    checked += 1
                    self.assertTrue(starts.run_checks_out(now, files, "main", at=at), (at, now))
        self.assertGreater(checked, 10)
        # And the other way round it does fail closed: a line the run started
        # again wrote is not trusted by the kept record (it ends earlier).
        late = markers.parse_time("2026-12-02T00:59:00Z")
        self.assertFalse(starts.run_checks_out(kept_run, ("tick.yml",), "main", at=late))
        self.assertTrue(starts.run_checks_out(now_runs[1], ("tick.yml",), "main", at=late))

    def test_a_remembered_run_in_progress_is_refused_whole(self):
        server = control_server()
        first, _ = tick(server, fresh_kept())
        document = json.loads(json.dumps(first.kept.dump(42)))
        for entry in document["entries"]:
            if entry["url"].endswith("/actions/runs/500"):
                entry["body"] = json.dumps({"id": 500, "status": "in_progress"})
                entry["sha256"] = hashlib.sha256(entry["body"].encode()).hexdigest()
        kept, why = kept_mod.Kept.load(document, ORG, CONTROL, STATE, ACTIONS_BOT, run_id=42)
        self.assertEqual(why, "a run that was not completed")
        self.assertIsNone(kept.etag(f"{API}/repos/{ORG}/{CONTROL}/issues/2/comments?per_page=100"))


class Load(unittest.TestCase):
    def document(self):
        first, _ = tick(control_server(), fresh_kept())
        return json.loads(json.dumps(first.kept.dump(42)))

    def test_a_body_that_does_not_match_its_digest_is_refused_whole(self):
        document = self.document()
        document["entries"][0]["body"] += " "
        kept, why = kept_mod.Kept.load(document, ORG, CONTROL, STATE, ACTIONS_BOT, run_id=42)
        self.assertEqual(why, "an answer does not match its digest")
        self.assertEqual(kept.dump(42)["entries"], [])
        # ...and the reads are full reads, the same values.
        server = control_server()
        _, before = tick(server)
        gh, found = tick(server, kept)
        self.assertEqual((found, gh.not_modified), (before, 0))

    def test_anything_else_out_of_place_is_refused(self):
        good = self.document()
        for bad, why in (({**good, "schema": 1}, "not the kept answers' shape"), ({**good, "schema": 3}, "not the kept answers' shape"), ({**good, "control": "other"}, "another repository's"),
                         ({**good, "run_id": 41}, "not the run's own"), (None, "not the kept answers' shape"),
                         ({**good, "entries": [{"url": "x"}]}, "an answer out of shape")):
            self.assertEqual(kept_mod.Kept.load(bad, ORG, CONTROL, STATE, ACTIONS_BOT, run_id=42)[1], why)


def run(run_id, path=".github/workflows/tick.yml", branch="main", event="schedule", created=None):
    return {"id": run_id, "path": path, "head_branch": branch, "event": event, "status": "completed", "created_at": created or fx.ago(minutes=1000 - run_id),
            "updated_at": fx.ago(minutes=1)}


class Fetch(unittest.TestCase):
    """scripts/plan_kept.py fetch, the step before Plan."""

    def zipped(self, document) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("plan-kept.json", json.dumps(document))
        return out.getvalue()

    def fetch(self, runs, artifacts, own=999):
        gh = fx.FakeGitHub()
        gh.add_repo(CONTROL)
        asked = []
        gh.workflow_runs = lambda owner, repo, workflow=None, created=None: list(runs)
        gh.run_artifact = lambda owner, repo, run_id, name: (asked.append(run_id), artifacts.get(run_id, (None, None))[0])[1]
        self.downloaded = []
        gh.artifact_zip = lambda owner, repo, artifact_id, most: (self.downloaded.append(artifact_id),
                                                                  next(raw for meta, raw in artifacts.values() if meta and meta["id"] == artifact_id))[1]
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), \
                mock.patch.dict(os.environ, {"CONTROL_TOKEN": "t", "GITHUB_REPOSITORY": f"{ORG}/{CONTROL}", "GITHUB_RUN_ID": str(own)}), \
                mock.patch.object(plan_kept.runtime, "now", lambda: fx.NOW), \
                mock.patch.object(plan_kept.config, "load", lambda path=None: fx.cfg()), \
                mock.patch.object(plan_kept.runtime, "github_from_env", lambda name: gh):
            path = os.path.join(folder, "plan-kept-in.json")
            code = plan_kept.main(["fetch", path])
            written = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    written = json.load(handle)
        return code, out.getvalue(), written, asked

    def artifact(self, run_id, document=None, digest=None):
        raw = self.zipped(document if document is not None else Load().document() | {"run_id": run_id})
        return {"id": run_id * 10, "name": "plan-kept", "digest": digest or f"sha256:{hashlib.sha256(raw).hexdigest()}"}, raw

    def test_the_newest_tick_that_checks_out(self):
        code, said, written, asked = self.fetch([run(30), run(40), run(999)], {40: self.artifact(40), 30: self.artifact(30)})
        self.assertEqual((code, written["run_id"], asked), (0, 40, [40]))

    def test_an_artifact_of_another_workflow_branch_or_event_is_never_looked_at(self):
        runs = [run(50, path=".github/workflows/work.yml"), run(49, branch="agent/issue-7"), run(48, event="pull_request"), run(47, event="push"),
                run(46, path=".github/workflows/tick.yml@refs/heads/x", branch="x")]
        code, said, written, asked = self.fetch(runs, {n: self.artifact(n) for n in (46, 47, 48, 49, 50)})
        self.assertEqual((code, written, asked), (0, None, []))
        self.assertIn("No recent tick kept answers: Plan reads everything in full", said)
        # The tick's own then.
        code, said, written, asked = self.fetch(runs + [run(20)], {**{n: self.artifact(n) for n in (46, 47, 48, 49, 50)}, 20: self.artifact(20)})
        self.assertEqual((written["run_id"], asked), (20, [20]))

    def test_anything_doubtful_is_a_full_read_never_a_failed_tick(self):
        good = Load().document()
        tampered = copy.deepcopy(good) | {"run_id": 40}
        tampered["entries"][0]["body"] += " "
        cases = {
            "a body that does not match its digest": self.artifact(40, tampered),
            "another run's file": self.artifact(40, good | {"run_id": 39}),
            "GitHub's digest of the artifact": self.artifact(40, digest="sha256:" + "0" * 64),
        }
        # An artifact GitHub lists with no digest, or an empty one: refused whole.
        for missing in (None, ""):
            meta, raw = self.artifact(40)
            meta = dict(meta)
            if missing is None:
                meta.pop("digest")
            else:
                meta["digest"] = missing
            cases[f"no digest ({missing!r})"] = (meta, raw)
        for what, artifact in cases.items():
            code, said, written, asked = self.fetch([run(40), run(30)], {40: artifact, 30: self.artifact(30)})
            self.assertEqual((code, written), (0, None), what)
            self.assertIn("Plan reads everything in full this tick", said, what)
            self.assertEqual(asked, [40], f"{what}: never an older one instead")
        gh_error = GitHubError(502, "GET", "runs", "bad gateway")

        def broken(*a, **k):
            raise gh_error
        with mock.patch.object(plan_kept, "candidates", broken):
            code, said, written, _ = self.fetch([run(40)], {40: self.artifact(40)})
        self.assertEqual((code, written), (0, None))
        self.assertIn("GitHub answered 502", said)


def tampered_cases(fetch, run_id):
    """A full tick's kept file, each way out of place: (what, artifact)."""
    good = Load().document()
    bad_hash = copy.deepcopy(good) | {"run_id": run_id}
    bad_hash["entries"][0]["body"] += " "
    cases = {"a bad answer hash": fetch.artifact(run_id, bad_hash), "the wrong run id": fetch.artifact(run_id, good | {"run_id": run_id - 1}),
             "a digest that does not match": fetch.artifact(run_id, digest="sha256:" + "0" * 64)}
    meta, raw = fetch.artifact(run_id)
    cases["no GitHub digest"] = ({k: v for k, v in meta.items() if k != "digest"}, raw)
    return cases


class LookBack(unittest.TestCase):
    """The look-back past ticks that yielded (2026-12-02): a yielded tick
    keeps no file, and the fetch takes the newest full Plan's, at most
    MOST_RUNS back and never one older than a day."""

    zipped, fetch, artifact = Fetch.zipped, Fetch.fetch, Fetch.artifact

    def test_the_hour_of_2026_12_02_every_full_plan_after_the_first_finds_a_kept_file(self):
        # 02:24 to 03:19 UTC, as the `Plan cost` ledger has it (issue #548):
        # True a full Plan (it kept a file), False a yielded tick (none).
        hour = [("02:24", True), ("02:29", True), ("02:32", False), ("02:34", True), ("02:38", True), ("02:41", False), ("02:43", True),
                ("02:48", True), ("02:54", True), ("02:57", False), ("02:59", True), ("03:05", False), ("03:06", False), ("03:07", False),
                ("03:09", True), ("03:14", False), ("03:15", False), ("03:19", True)]
        start = fx.NOW - timedelta(hours=1)
        ticks = []
        for n, (at, full) in enumerate(hour):
            hh, mm = map(int, at.split(":"))
            created = markers.iso(start + timedelta(minutes=(hh - 2) * 60 + mm - 24))
            ticks.append((run(100 + n, created=created), full))
        found = 0
        for n, (this, full) in enumerate(ticks):
            before = ticks[:n]
            artifacts = {r["id"]: self.artifact(r["id"]) for r, kept in before if kept}
            code, said, written, asked = self.fetch([r for r, _ in before] + [this], artifacts, own=this["id"])
            if not full or n == 0:
                continue
            last_full = max(r["id"] for r, kept in before if kept)
            self.assertEqual(written and written["run_id"], last_full, (hour[n], said))
            # Only the yields since it are looked at, and then it.
            self.assertEqual(asked, list(range(this["id"] - 1, last_full - 1, -1)), hour[n])
            found += 1
        self.assertEqual(found, sum(full for _, full in hour) - 1)

    def test_eight_yields_in_a_row_are_the_bound(self):
        runs = [run(n) for n in range(1, 10)]   # 1 kept a file; 2 to 9 yielded
        code, said, written, asked = self.fetch(runs, {1: self.artifact(1)})
        self.assertEqual((code, written, asked), (0, None, list(range(9, 1, -1))))
        self.assertIn(f"No recent tick kept answers: Plan reads everything in full this tick ({plan_kept.MOST_RUNS} looked at", said)
        self.assertEqual(self.downloaded, [])
        # Seven: the eighth back is the one.
        code, said, written, asked = self.fetch(runs[:8], {1: self.artifact(1)})
        self.assertEqual((written["run_id"], asked), (1, list(range(8, 0, -1))))
        self.assertIn("(8 ticks looked at; 11 calls)", said)

    def test_a_long_cancelled_streak_recovers_the_last_successful_ticks_answers(self):
        runs = [dict(run(1), status="completed", conclusion="success")]
        runs += [dict(run(n), status="completed", conclusion="cancelled") for n in range(2, 55)]
        code, _said, written, asked = self.fetch(runs, {1: self.artifact(1)})
        self.assertEqual(code, 0)
        self.assertIsNotNone(written, "an outage must not strand the last valid cache behind cancelled ticks")
        self.assertEqual(written["run_id"], 1)
        self.assertEqual(asked, list(range(54, 46, -1)) + [1])

    def test_successful_recovery_candidates_remain_bounded(self):
        runs = [dict(run(n), status="completed", conclusion="success") for n in range(1, 30)]
        _code, _said, written, asked = self.fetch(runs, {1: self.artifact(1)})
        self.assertIsNone(written)
        self.assertEqual(asked, list(range(29, 13, -1)))

    def test_a_kept_file_older_than_a_day_is_never_looked_at(self):
        old = run(10, created=fx.ago(hours=24, minutes=1))
        code, said, written, asked = self.fetch([old, run(11)], {10: self.artifact(10)})
        self.assertEqual((code, written, asked), (0, None, [11]))
        self.assertIn("Plan reads everything in full", said)
        # Within the day it is taken; a run with no start is not.
        code, said, written, asked = self.fetch([run(10, created=fx.ago(hours=23, minutes=59)), run(11)], {10: self.artifact(10)})
        self.assertEqual((written["run_id"], asked), (10, [11, 10]))
        code, said, written, asked = self.fetch([dict(run(10), created_at=None)], {10: self.artifact(10)})
        self.assertEqual((written, asked), (None, []))

    def test_a_tampered_full_file_behind_yields_ends_the_look_back(self):
        for what, artifact in tampered_cases(self, 38).items():
            code, said, written, asked = self.fetch([run(40), run(39), run(38), run(30)], {38: artifact, 30: self.artifact(30)})
            self.assertEqual((code, written), (0, None), what)
            (warning,) = [line for line in said.splitlines() if line.startswith("::warning::")]
            self.assertIn("tick 38's kept answers", warning, what)
            self.assertIn("Plan reads everything in full this tick", said, what)
            self.assertEqual(asked, [40, 39, 38], f"{what}: the older genuine one is never tried")
            self.assertNotIn(300, self.downloaded, what)

    def test_another_workflow_branch_or_event_between_yields_is_never_fetched(self):
        runs = [run(60), run(59, path=".github/workflows/work.yml"), run(58), run(57, branch="agent/issue-7"), run(56, event="pull_request"),
                run(55, event="push"), run(50)]
        artifacts = {n: self.artifact(n) for n in (59, 57, 56, 55, 50)}
        code, said, written, asked = self.fetch(runs, artifacts)
        self.assertEqual((written["run_id"], asked, self.downloaded), (50, [60, 58, 50], [500]))


class SecondToken(unittest.TestCase):
    """The fetch falls back to the App's read-only token (READ_TOKEN) when
    this workflow's own is out of its allowance (3 Dec 2026: the workflow's
    budget was spent by 07:15 and 08:12 UTC, the fetch could not run, and
    Plan read about 850 runs in full on the App's budget)."""

    artifact = Fetch.artifact
    zipped = Fetch.zipped
    OUT = RateLimited(403, "GET", "repos/o/r", "API rate limit exceeded for installation.", 0)

    def client(self, runs, artifacts, fail_on=None, error=None):
        """A fake client; `fail_on` (repo, runs, artifact) raises `error` there."""
        gh = fx.FakeGitHub()
        gh.add_repo(CONTROL)
        gh.asked, gh.downloaded = [], []

        def failing(where, answer):
            def call(*args, **kwargs):
                if fail_on == where:
                    raise error or self.OUT
                return answer(*args, **kwargs)
            return call
        gh.repo = failing("repo", gh.repo)
        gh.workflow_runs = failing("runs", lambda owner, repo, workflow=None, created=None: list(runs))
        gh.run_artifact = failing("artifact", lambda owner, repo, run_id, name: (gh.asked.append(run_id), artifacts.get(run_id, (None, None))[0])[1])
        gh.artifact_zip = lambda owner, repo, artifact_id, most: (gh.downloaded.append(artifact_id),
                                                                  next(raw for meta, raw in artifacts.values() if meta and meta["id"] == artifact_id))[1]
        return gh

    def fetch(self, clients: dict, own=999):
        made = []
        out = io.StringIO()
        environ = {"GITHUB_REPOSITORY": f"{ORG}/{CONTROL}", "GITHUB_RUN_ID": str(own), "CONTROL_TOKEN": "", "READ_TOKEN": ""}
        environ.update({name: "t" for name in clients})
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), mock.patch.dict(os.environ, environ), \
                mock.patch.object(plan_kept.runtime, "now", lambda: fx.NOW), \
                mock.patch.object(plan_kept.config, "load", lambda path=None: fx.cfg()), \
                mock.patch.object(plan_kept.runtime, "github_from_env", lambda name: (made.append(name), clients[name])[1]):
            path = os.path.join(folder, "plan-kept-in.json")
            code = plan_kept.main(["fetch", path])
            written = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    written = json.load(handle)
        return code, out.getvalue(), written, made

    def test_the_workflow_token_is_spent_so_the_app_token_fetches_the_file(self):
        runs, artifacts = [run(40), run(30)], {40: self.artifact(40), 30: self.artifact(30)}
        for where in ("repo", "runs", "artifact"):
            control = self.client(runs, artifacts, fail_on=where)
            read = self.client(runs, artifacts)
            code, said, written, made = self.fetch({"CONTROL_TOKEN": control, "READ_TOKEN": read})
            self.assertEqual((code, written["run_id"], made), (0, 40, ["CONTROL_TOKEN", "READ_TOKEN"]), where)
            self.assertIn("This workflow's own token is out of its allowance (GitHub answered 403): fetching with the App's read-only token instead.", said)
            self.assertIn("The answers tick 40 kept:", said, where)
            self.assertIn("Fetched with the App's read-only token.", said, where)
            self.assertNotIn("::warning::", said, where)
            # Every check as before: the newest that checks out, from the start.
            self.assertEqual(read.asked, [40], where)
        # GitHub's plain words for it (no headers the client knew), and a 429.
        for error in (GitHubError(403, "GET", "x", "API rate limit exceeded for installation."), GitHubError(429, "GET", "x", "secondary rate limit")):
            code, said, written, made = self.fetch({"CONTROL_TOKEN": self.client(runs, artifacts, fail_on="repo", error=error),
                                                    "READ_TOKEN": self.client(runs, artifacts)})
            self.assertEqual((written["run_id"], made), (40, ["CONTROL_TOKEN", "READ_TOKEN"]), error)
        # In the ordinary hour the workflow's own token fetches it, and the App's is never used.
        code, said, written, made = self.fetch({"CONTROL_TOKEN": self.client(runs, artifacts), "READ_TOKEN": self.client(runs, artifacts)})
        self.assertEqual((written["run_id"], made), (40, ["CONTROL_TOKEN"]))
        self.assertIn("(1 tick looked at; 4 calls). Fetched with this workflow's own token.", said)

    def test_both_spent_it_says_so_and_plan_reads_in_full(self):
        runs, artifacts = [run(40)], {40: self.artifact(40)}
        code, said, written, made = self.fetch({"CONTROL_TOKEN": self.client(runs, artifacts, fail_on="repo"),
                                                "READ_TOKEN": self.client(runs, artifacts, fail_on="runs")})
        self.assertEqual((code, written, made), (0, None, ["CONTROL_TOKEN", "READ_TOKEN"]))
        (warning,) = [line for line in said.splitlines() if line.startswith("::warning::")]
        self.assertIn("the kept answers were not fetched with this workflow's own token and the App's read-only token: "
                      "GitHub answered 403 API rate limit exceeded for installation.; Plan reads everything in full", warning)

    def test_either_token_may_be_missing(self):
        runs, artifacts = [run(40)], {40: self.artifact(40)}
        # No App (the sandbox): no READ_TOKEN, so a spent workflow token is a full read, as before.
        code, said, written, made = self.fetch({"CONTROL_TOKEN": self.client(runs, artifacts, fail_on="repo")})
        self.assertEqual((code, written, made), (0, None, ["CONTROL_TOKEN"]))
        self.assertIn("the kept answers were not fetched with this workflow's own token: GitHub answered 403", said)
        # Only the App's: it fetches.
        code, said, written, made = self.fetch({"READ_TOKEN": self.client(runs, artifacts)})
        self.assertEqual((written["run_id"], made), (40, ["READ_TOKEN"]))
        # Neither: the step could not run; never a failed tick.
        code, said, written, made = self.fetch({})
        self.assertEqual((code, written, made), (0, None, []))
        self.assertIn("the kept answers were not fetched: the step could not run", said)

    def test_only_the_rate_limit_falls_back(self):
        runs = [run(40), run(30)]
        # A tampered newest file is final: the App's token never fetches an older one.
        for what, artifact in tampered_cases(self, 40).items():
            read = self.client(runs, {40: artifact, 30: self.artifact(30)})
            code, said, written, made = self.fetch({"CONTROL_TOKEN": self.client(runs, {40: artifact, 30: self.artifact(30)}), "READ_TOKEN": read})
            self.assertEqual((written, made, read.asked), (None, ["CONTROL_TOKEN"], []), what)
            self.assertIn("tick 40's kept answers", said, what)
        # Any other refusal is final too.
        for error in (GitHubError(403, "GET", "x", "Resource not accessible by integration"), GitHubError(502, "GET", "x", "bad gateway")):
            artifacts = {40: self.artifact(40)}
            code, said, written, made = self.fetch({"CONTROL_TOKEN": self.client(runs, artifacts, fail_on="runs", error=error),
                                                    "READ_TOKEN": self.client(runs, artifacts)})
            self.assertEqual((written, made), (None, ["CONTROL_TOKEN"]), error)
            self.assertIn(f"GitHub answered {error.status}", said)


class KeptAfter(unittest.TestCase):
    """scripts/plan.py keeps its answers only after a full Plan: a yielded
    or `no_allowance` tick leaves no file, so tick.yml uploads nothing."""

    def setUp(self):
        # What a Plan missed is kept for its process; here a test of another module may have left something in it.
        clean = mock.patch.dict(ledgerread.AWAY, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def run_plan(self, comments, plan_result=None):
        from test_pace import NOW
        from test_plan_cost import busy_org
        gh = busy_org()
        gh.state_issue("Plan cost", 9, comments, month=f"{NOW:%Y-%m}")
        out = io.StringIO()
        def staged_plan(args, cfg, client, *_rest):
            client.kept.stops.select([("app", 12)], 1)
            client.kept.stops.finish(True)
            client.kept.stops.select([("app", 12), ("app", 24)], 1)
            return plan_result
        staged = mock.patch.object(plan_script, "plan_and_write", side_effect=staged_plan) if plan_result is not None else contextlib.nullcontext()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), \
                staged, \
                mock.patch.dict(os.environ, {"GH_TOKEN": "t", "GITHUB_RUN_ID": "77", "GITHUB_STEP_SUMMARY": os.path.join(folder, "summary"),
                                             "GITHUB_OUTPUT": os.path.join(folder, "output"), "TICK_BY": "heartbeat", "GITHUB_EVENT_NAME": "workflow_dispatch",
                                             "GITHUB_ACTOR": ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": ACTIONS_BOT}), \
                mock.patch.object(plan_script, "GitHub", lambda token, api=None: gh), \
                mock.patch.object(plan_script.config, "load", lambda path=None: fx.cfg()), \
                mock.patch.object(plan_script.schedules, "load_all", lambda path: []), \
                mock.patch.object(plan_script.ghosts_mod, "load", lambda root: None), \
                mock.patch.object(plan_script.projects, "trial_refusals", lambda *a: []), \
                mock.patch.object(plan_script, "shipped_due", lambda cfg, now: False), \
                mock.patch.object(plan_script.runtime, "now", lambda: NOW):
            kept_path = os.path.join(folder, plan_script.KEPT_OUT)
            with open(kept_path, "w", encoding="utf-8") as handle:
                handle.write("left over")   # never uploaded as this tick's
            plan_script.main(["--out", os.path.join(folder, "plan.json")])
            with open(os.path.join(folder, plan_script.COST_FILE), encoding="utf-8") as handle:
                cost = json.load(handle)
            kept = None
            if os.path.exists(kept_path):
                with open(kept_path, encoding="utf-8") as handle:
                    kept = json.load(handle)
        return cost, kept, out.getvalue()

    def test_a_yielded_or_no_allowance_tick_keeps_nothing_and_a_full_plan_keeps_its_answers(self):
        from test_pace import ledger
        for comments, outcome, yielded in ((ledger([(2, 5000, "ok")]), "yielded", "too_soon"), (ledger([(9, 400, "ok")]), "no_allowance", "no_allowance")):
            cost, kept, said = self.run_plan(comments)
            self.assertEqual((cost["outcome"], cost.get("yielded"), kept), (outcome, yielded, None), outcome)
            self.assertIn(f"No answers kept ({outcome}: no full Plan ran)", said)
        cost, kept, said = self.run_plan(ledger([(6, 2500, "ok")]))
        self.assertEqual((cost["outcome"], kept["run_id"]), ("ok", 77))
        self.assertEqual(kept["schema"], kept_mod.SCHEMA)
        self.assertEqual(plan_script.KEPT_AFTER, ("ok", "failed", "out_of_time"))

    def test_a_plan_that_missed_a_ledger_keeps_nothing_so_the_next_takes_the_last_full_ones(self):
        """2026-12-27, 15:55 and 16:35 PT: such a Plan of 200 calls left its file in place of the last full one's 789 answers,
        and the full Plan after it read everything again."""
        with mock.patch.dict(ledgerread.AWAY, {"Unstick": "not_fetched"}, clear=True):
            cost, kept, said = self.run_plan([])
            self.assertEqual((cost["outcome"], cost.get("short"), kept), ("ok", True, None))
            self.assertIn("No answers kept (a ledger was missed, so it read little); the next tick takes the last full Plan's.", said)
        cost, kept, _said = self.run_plan([])
        self.assertEqual((cost["outcome"], cost.get("short"), kept["run_id"]), ("ok", None, 77))

    def test_a_plan_out_of_its_own_time_ends_cleanly_and_keeps_its_answers(self):
        """2026-12-12: Plans killed by the job's 15 minutes left no cost line and
        no answers, so every next tick read everything again and was killed too."""
        cost, kept, said = self.run_plan([], plan_result=plan_script.OUT_OF_TIME)
        self.assertEqual(cost["outcome"], "out_of_time")
        self.assertIsNotNone(kept, "what it read is kept for the next tick")
        self.assertIn("out_of_time", plan_script.KEPT_AFTER)
        self.assertNotIn("No answers kept", said)

    def test_the_alarm_ends_a_plan_stuck_outside_github_the_same_way(self):
        def stuck(*a, **k):
            raise plan_script.PlanAlarm()
        with mock.patch.object(plan_script, "plan_and_write", side_effect=stuck):
            cost, kept, said = self.run_plan([], plan_result=None)
        self.assertEqual(cost["outcome"], "out_of_time")
        self.assertIsNotNone(kept)
        self.assertIn(f"Out of time: Plan ran past its {plan_script.PLAN_HARD_SECONDS} s (the alarm)", said)

    def test_past_the_deadline_every_request_is_refused_unsent(self):
        now = [1000.0]
        gh = GitHub("no-token", api=API, clock=lambda: now[0])
        gh.deadline = 1500.0
        server = control_server()
        with mock.patch("urllib.request.build_opener", server.opener):
            gh.workflow_runs(ORG, CONTROL)
            asked = len(server.asked)
            now[0] = 1501.0
            for _ in range(2):
                with self.assertRaises(OutOfTime):
                    gh.workflow_runs(ORG, CONTROL)
        self.assertEqual(len(server.asked), asked, "nothing sent after the deadline")
        self.assertIsInstance(gh.exhausted, OutOfTime)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = plan_script.no_allowance(mock.Mock(out=None, dry_run=True), gh.exhausted)
        self.assertEqual(code, plan_script.OUT_OF_TIME)
        self.assertIn("Out of time", said.getvalue())

    def test_only_a_completed_plan_publishes_its_next_stop_cursor(self):
        for code, expected in ((0, ["app", 24]), (1, ["app", 12]), (plan_script.NO_ALLOWANCE, None), (plan_script.YIELDED, None)):
            with self.subTest(code=code):
                _cost, document, _said = self.run_plan([], plan_result=code)
                self.assertEqual(document["stop_cursor"] if document else None, expected)

    def test_old_cache_is_accepted_and_malformed_stop_cursors_are_refused(self):
        document = fresh_kept().dump(42)
        document.pop("stop_cursor")
        loaded, why = kept_mod.Kept.load(document, ORG, CONTROL, STATE, ACTIONS_BOT)
        self.assertEqual((why, loaded.stops.select([("app", 1)], 1)), ("", (("app", 1),)))
        for cursor in (["app", True], ["../app", 1], ["app", 0], ["app", "12"], {}, ["app", 1, 2]):
            with self.subTest(cursor=cursor):
                _loaded, why = kept_mod.Kept.load(dict(document, stop_cursor=cursor), ORG, CONTROL, STATE, ACTIONS_BOT)
                self.assertEqual(why, "a stop cursor out of shape")

    def test_removing_the_last_read_ticket_does_not_reset_the_turn(self):
        first = fresh_kept()
        self.assertEqual(first.stops.select([("app", 1), ("app", 2), ("app", 3)], 2), (("app", 1), ("app", 2)))
        first.stops.finish(True)
        loaded = carried(first)
        self.assertEqual(loaded.stops.select([("app", 1), ("app", 3), ("app", 4)], 2), (("app", 3), ("app", 4)))



class StoreRunsCarried(unittest.TestCase):
    """2026-12-12: the broker crash-looped, the session store's runs answered
    503, and each Plan asked ~1,700 runs of GitHub (2,200 calls, past the
    job's 15 minutes); the file of answers was then too big to keep, so the
    next tick did the same. The store's runs carry in the file, and a file
    too big sheds finished runs instead of keeping nothing."""

    def record(self, run_id, status="completed"):
        return {"id": run_id, "status": status, "path": ".github/workflows/tick.yml", "head_branch": "main", "event": "schedule",
                "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:05:00Z", "run_attempt": 1, "conclusion": "success"}

    def test_the_stores_runs_carry_to_the_next_tick_as_they_were(self):
        first = fresh_kept()
        first.store_runs = {n: self.record(n) for n in (7, 9, 8)}
        loaded = carried(first)
        self.assertEqual(loaded.carried_runs, {n: self.record(n) for n in (7, 8, 9)})
        # And carried again by a tick that had only those.
        loaded.store_runs = loaded.carried_runs
        self.assertEqual(carried(loaded).carried_runs, {n: self.record(n) for n in (7, 8, 9)})
        # None held: nothing carried, and an older file without them loads.
        self.assertNotIn("store_runs", fresh_kept().dump(1))
        self.assertEqual(carried(fresh_kept()).carried_runs, {})

    def test_only_completed_runs_carry_and_anything_out_of_place_carries_none(self):
        first = fresh_kept()
        first.store_runs = {7: self.record(7), 8: self.record(8, status="in_progress"), 9: dict(self.record(9), id=10)}
        self.assertEqual(carried(first).carried_runs, {7: self.record(7)})
        first.store_runs = {7: self.record(7), 9: self.record(9)}
        good = json.loads(json.dumps(first.dump(42)))
        tampered = copy.deepcopy(good)
        tampered["store_runs"]["records"][0]["conclusion"] = "failure"
        in_progress = copy.deepcopy(good)
        in_progress["store_runs"]["records"][0]["status"] = "in_progress"
        text = json.dumps(in_progress["store_runs"]["records"], sort_keys=True, separators=(",", ":"))
        in_progress["store_runs"]["sha256"] = hashlib.sha256(text.encode()).hexdigest()
        for bad in (tampered, in_progress, dict(good, store_runs=[1]), dict(good, store_runs={"records": "x"})):
            loaded, why = kept_mod.Kept.load(bad, ORG, CONTROL, STATE, ACTIONS_BOT, run_id=42)
            self.assertEqual((why, loaded.carried_runs), ("", {}))
            self.assertTrue(loaded.dump(1)["entries"] == [] or loaded._old, "the rest of the file still loads")

    def test_the_newest_carry_first_within_the_bounds(self):
        first = fresh_kept()
        first.store_runs = {n: self.record(n) for n in range(1, 21)}
        with mock.patch.object(kept_mod, "STORE_RUNS_MOST", 5):
            self.assertEqual(sorted(carried(first).carried_runs), [16, 17, 18, 19, 20])

    def test_a_plan_without_the_stores_runs_uses_the_carried_ones(self):
        from agentlib import github as github_mod
        first = fresh_kept()
        first.store_runs = {500: dict(RUN_500, conclusion="success")}
        loaded = carried(first)
        with mock.patch.dict(github_mod.KEPT_RUNS, clear=True), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(plan_script.use_carried_runs(fx.cfg(), loaded), 1)
            self.assertEqual(github_mod.KEPT_RUNS, {(CONTROL.lower(), 500): dict(RUN_500, conclusion="success")})
            self.assertEqual(plan_script.use_carried_runs(fx.cfg(), fresh_kept()), 0)
            self.assertEqual(plan_script.use_carried_runs(fx.cfg(), None), 0)
        self.assertIn("1 completed run(s) it gave an earlier tick are used instead", said.getvalue())

    def test_a_file_too_big_sheds_the_longest_read_runs_and_keeps_the_rest(self):
        from agentlib import github as github_mod
        kept = fresh_kept()
        for n in range(1, 11):
            body = json.dumps(dict(RUN_500, id=n, pad="x" * 1000)).encode()
            kept._new[f"{API}/repos/{ORG}/{CONTROL}/actions/runs/{n}"] = {"etag": "e", "body": body, "link": "", "read_at": 1000.0 + n, "checked_at": 1000.0 + n}
        size = len(json.dumps(kept.dump(77), separators=(",", ":")).encode())
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(kept_mod, "MAX_BYTES", size - 3000), \
                mock.patch.dict(github_mod.KEPT_RUNS, {(CONTROL.lower(), 600): dict(RUN_500, id=600)}, clear=True), \
                mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77"}), contextlib.redirect_stdout(io.StringIO()) as said:
            path = os.path.join(folder, "kept.json")
            plan_script.write_kept(kept, path)
            with open(path, encoding="utf-8") as handle:
                document = json.load(handle)
        runs = sorted(int(e["url"].rsplit("/", 1)[1]) for e in document["entries"])
        self.assertTrue(runs and runs[-1] == 10 and len(runs) < 10, runs)
        self.assertEqual(runs, list(range(11 - len(runs), 11)), "the longest-read went first")
        self.assertEqual([r["id"] for r in document["store_runs"]["records"]], [600])
        self.assertIn("finished run(s) shed to fit", said.getvalue())
        self.assertNotIn("too many to keep", said.getvalue())


class ShedBiggestFirst(unittest.TestCase):
    """2026-12-16: the ledgers' comment pages grew past 42 MB of the 48 MB
    file. Only finished runs were shed, which could not make room, so from
    04:15 UTC no tick kept anything and each Plan asked about 100 more runs
    of GitHub (tick wall time 18 -> 30 minutes). Each answer saves one call
    whatever its size: the biggest go first, and the runs stay."""

    def test_a_file_too_big_sheds_its_biggest_pages_and_keeps_its_runs(self):
        from agentlib import github as github_mod
        kept = fresh_kept()
        for n in range(1, 11):
            body = json.dumps(dict(RUN_500, id=n)).encode()
            kept._new[f"{API}/repos/{ORG}/{CONTROL}/actions/runs/{n}"] = {"etag": "e", "body": body, "link": "", "read_at": 1000.0 + n, "checked_at": 1000.0 + n}
        for n in range(1, 4):
            body = json.dumps([{"id": n * 100 + i, "body": "y" * 2000} for i in range(100)]).encode()
            kept._new[f"{API}/repos/{ORG}/{CONTROL}/issues/{n}/comments?per_page=100&page=1"] = {"etag": "e", "body": body, "link": "", "read_at": 2000.0 + n,
                                                                                                    "checked_at": 2000.0 + n}
        size = len(json.dumps(kept.dump(77), separators=(",", ":")).encode())
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(kept_mod, "MAX_BYTES", size - 150000), \
                mock.patch.dict(github_mod.KEPT_RUNS, {}, clear=True), \
                mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77"}), contextlib.redirect_stdout(io.StringIO()) as said:
            path = os.path.join(folder, "kept.json")
            plan_script.write_kept(kept, path)
            with open(path, encoding="utf-8") as handle:
                document = json.load(handle)
        urls = [e["url"] for e in document["entries"]]
        self.assertEqual(len([u for u in urls if "/actions/runs/" in u]), 10, "every run kept")
        self.assertLess(len([u for u in urls if "/comments" in u]), 3, "a page shed")
        self.assertIn("other answer(s) shed to fit, the biggest first", said.getvalue())
        self.assertNotIn("too many to keep", said.getvalue())


class TokenServer(Server):
    """GitHub as it is: an ETag that is the body's and the token's (every
    tick mints its own installation token, and the same bytes come back
    with another ETag), and the repository's issue comments since a time
    (`issues/comments?since=`), from the ledger pages it holds."""

    def __init__(self):
        super().__init__()
        self.comments: dict = {}  # issue number -> [comment], oldest first (the control repository's)
        self.everything: dict = {}  # (repo, issue number) -> [comment]

    def ledger(self, number, comments, per_page=2, repo=CONTROL):
        """Issue `number`'s comments in `repo`, per_page to a page as GitHub links them."""
        if repo == CONTROL:
            self.comments[number] = comments
        self.everything[(repo, number)] = comments
        rid = 77 if repo == CONTROL else 88
        for url in [u for u in self.pages if f"/{repo}/issues/{number}/comments" in u or f"/repositories/{rid}/issues/{number}/comments" in u]:
            del self.pages[url]
        chunks = [comments[i:i + per_page] for i in range(0, len(comments), per_page)] or [[]]
        urls = [f"{API}/repos/{ORG}/{repo}/issues/{number}/comments?per_page=100"]
        urls += [f"{API}/repositories/{rid}/issues/{number}/comments?per_page=100&page={n}" for n in range(2, len(chunks) + 1)]
        for n, (url, chunk) in enumerate(zip(urls, chunks)):
            self.pages[url] = (json.dumps(chunk).encode(), f'<{urls[n + 1]}>; rel="next"' if n + 1 < len(urls) else "")

    def opener(self, *handlers):
        server = self

        class Opener:
            def open(self, request, timeout=None):
                url = request.full_url
                parts = urllib.parse.urlsplit(url)
                repo_comments = re.fullmatch(f"/repos/{ORG}/([^/]+)/issues/comments", parts.path)
                if repo_comments:
                    since = urllib.parse.parse_qs(parts.query)["since"][0]
                    changed = sorted((c for (repo, _n), cs in server.everything.items() if repo == repo_comments.group(1) for c in cs
                                      if c["updated_at"] >= since), key=lambda c: c["updated_at"])
                    server.pages[url] = (json.dumps(changed).encode(), "")
                sent = request.get_header("If-none-match")
                server.asked.append((url, sent))
                body, link = server.pages[url]
                tag = '"' + hashlib.sha1(body + request.get_header("Authorization").encode()).hexdigest() + '"'
                headers = Headers({"ETag": tag, **({"Link": link} if link else {})})
                if sent == tag:
                    raise urllib.error.HTTPError(url, 304, "Not Modified", headers, io.BytesIO(b""))
                answer = io.BytesIO(body)
                answer.status, answer.headers = 200, headers
                return answer
        return Opener()


def comment(number, cid, body, updated=None, repo=CONTROL):
    return {"id": cid, "body": body, "user": {"login": ACTIONS_BOT}, "issue_url": f"{API}/repos/{ORG}/{repo}/issues/{number}",
            "updated_at": updated or "2026-12-03T01:00:00Z"}


def now_iso(seconds=0):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + seconds))


class LedgerPages(unittest.TestCase):
    """The ETags are the last tick's token's (2026-12-03), so a kept ledger
    page is used without asking when the one read of the comments since
    says it cannot have changed; any other page is read in full."""

    RUNS = [comment(3, 1, "line 1"), comment(3, 2, "line 2"), comment(3, 3, "line 3")]
    REVIEWS = [comment(2, 5, "verdict")]

    def server(self):
        s = TokenServer()
        s.ledger(3, copy.deepcopy(self.RUNS))
        s.ledger(2, copy.deepcopy(self.REVIEWS))
        self.listing(s)
        return s

    def listing(self, s):
        s.put(f"repos/{ORG}/{CONTROL}/issues?state=all&labels={STATE}&per_page=100", [
            {"number": 3, "title": "Runs 2026-12", "user": {"login": ACTIONS_BOT}, "comments": len(s.comments[3])},
            {"number": 2, "title": "Reviews 2026-12", "user": {"login": ACTIONS_BOT}, "comments": len(s.comments[2])}])

    def tick(self, s, kept, token, reads=None):
        gh = GitHub(token, api=API)
        gh.kept = kept
        kept.changes = plan_script.comment_changes(gh, fx.cfg())
        start = len(s.asked)
        with mock.patch("urllib.request.build_opener", s.opener):
            found = (reads or self.reads)(gh)
        return gh, found, [urllib.parse.urlsplit(url).path + "?" + urllib.parse.urlsplit(url).query for url, _ in s.asked[start:]]

    @staticmethod
    def reads(gh):
        return [gh.issues(ORG, CONTROL, labels=STATE, state="all"), gh.comments(ORG, CONTROL, 3), gh.comments(ORG, CONTROL, 2)]

    def fresh(self, s):
        """What a full read gives now, with no kept answers."""
        gh = GitHub("tok-fresh", api=API)
        with mock.patch("urllib.request.build_opener", s.opener):
            return self.reads(gh)

    def two_ticks(self):
        s = self.server()
        first, before, _ = self.tick(s, fresh_kept(), "tok-a")
        return s, first, before

    def test_the_last_ticks_etag_is_another_tokens_so_no_304_comes(self):
        """The cause (2026-12-03): with the ETag alone, the second tick sends
        every kept ETag and every page is a full, counted read."""
        s, first, _ = self.two_ticks()
        gh = GitHub("tok-b", api=API)
        gh.kept = carried(first.kept)
        with mock.patch("urllib.request.build_opener", s.opener):
            self.reads(gh)
        self.assertEqual(gh.not_modified, 0)
        self.assertEqual(gh.calls, 4)
        self.assertTrue(all(sent for _, sent in s.asked[-3:]))

    def test_an_unchanged_ledger_is_used_as_kept_without_a_request(self):
        s, first, before = self.two_ticks()
        self.assertEqual(first.calls, 4)
        second, found, asked = self.tick(s, carried(first.kept), "tok-b")
        self.assertEqual(found, before)
        self.assertEqual(found, self.fresh(s))
        # The ledgers' list and the one read of what changed: no ledger page.
        self.assertEqual([a.split("?")[0] for a in asked], [f"/repos/{ORG}/{CONTROL}/issues", f"/repos/{ORG}/{CONTROL}/issues/comments"])
        self.assertEqual((second.calls, second.kept.pages_used), (2, 3))
        self.assertEqual(plancost.with_allowance({}, second)["kept_pages"], 3)
        # And again a tick later, from the pages this tick kept.
        third, found, asked = self.tick(s, carried(second.kept), "tok-c")
        self.assertEqual((found, third.calls, third.kept.pages_used), (before, 2, 3))

    def test_a_comment_added_reads_only_the_ledgers_last_page(self):
        s, first, _ = self.two_ticks()
        s.ledger(3, s.comments[3] + [comment(3, 4, "line 4", now_iso())])
        self.listing(s)
        second, found, asked = self.tick(s, carried(first.kept), "tok-b")
        self.assertEqual(found, self.fresh(s))
        self.assertEqual(found[1][-1]["body"], "line 4")
        pages = [a for a in asked if "/comments?" in a and "since" not in a]
        self.assertEqual(pages, ["/repositories/77/issues/3/comments?per_page=100&page=2"])
        self.assertEqual((second.calls, second.kept.pages_used), (3, 2))

    def test_a_comment_that_fills_a_page_follows_to_the_new_page(self):
        s, first, _ = self.two_ticks()
        s.ledger(3, s.comments[3] + [comment(3, 4, "line 4", now_iso()), comment(3, 9, "line 5", now_iso())])
        self.listing(s)
        second, found, asked = self.tick(s, carried(first.kept), "tok-b")
        self.assertEqual(found, self.fresh(s))
        pages = [a for a in asked if "/comments?" in a and "since" not in a]
        self.assertEqual(pages, ["/repositories/77/issues/3/comments?per_page=100&page=2", "/repositories/77/issues/3/comments?per_page=100&page=3"])

    def test_an_edited_comment_reads_its_page_afresh(self):
        s, first, _ = self.two_ticks()
        runs = copy.deepcopy(s.comments[3])
        runs[0].update(body="line 1, edited", updated_at=now_iso())
        s.ledger(3, runs)
        second, found, asked = self.tick(s, carried(first.kept), "tok-b")
        self.assertEqual(found, self.fresh(s))
        self.assertEqual(found[1][0]["body"], "line 1, edited")
        pages = [a for a in asked if "/comments?" in a and "since" not in a]
        self.assertEqual(pages, [f"/repos/{ORG}/{CONTROL}/issues/3/comments?per_page=100"])

    def test_a_deleted_comment_reads_the_ledger_in_full(self):
        s, first, _ = self.two_ticks()
        # One deleted and one added: the same count, but the pages shift.
        s.ledger(3, s.comments[3][1:] + [comment(3, 4, "line 4", now_iso())])
        self.listing(s)
        self.listing_count(s, 3, 3)
        second, found, asked = self.tick(s, carried(first.kept), "tok-b")
        self.assertEqual(found, self.fresh(s))
        pages = [a for a in asked if "/issues/3/comments?" in a or "/77/issues/3/" in a]
        self.assertEqual(len(pages), 2)
        self.assertEqual(second.kept.pages_used, 1)  # the Reviews ledger's

    def listing_count(self, s, number, count):
        url = f"{API}/repos/{ORG}/{CONTROL}/issues?state=all&labels={STATE}&per_page=100"
        listed = json.loads(s.pages[url][0])
        for issue in listed:
            if issue["number"] == number:
                issue["comments"] = count
        s.pages[url] = (json.dumps(listed).encode(), "")

    def test_a_list_behind_or_changes_not_all_read_mean_full_reads(self):
        for case in ("list behind", "too many changes", "changes refused"):
            with self.subTest(case):
                s, first, _ = self.two_ticks()
                kept = carried(first.kept)
                if case == "list behind":
                    s.ledger(3, s.comments[3] + [comment(3, 4, "line 4", now_iso())])
                gh = GitHub("tok-b", api=API)
                gh.kept = kept
                kept.changes = {"list behind": plan_script.comment_changes(gh, fx.cfg()), "too many changes": lambda repo, since: None,
                                "changes refused": mock.Mock(side_effect=GitHubError(403, "GET", "x", "rate limit"))}[case]
                with mock.patch("urllib.request.build_opener", s.opener):
                    found = self.reads(gh)
                # The Runs ledger read in full, as it is; with the list behind,
                # the Reviews ledger the changes say nothing of is still used.
                self.assertEqual(found[1], s.comments[3])
                self.assertEqual(found[2], s.comments[2])
                self.assertEqual(kept.pages_used, 1 if case == "list behind" else 0)

    def test_too_many_changes_to_read_in_one_go_is_none(self):
        def read(count, each=1, edited=None):
            """What the changes are of `count` comments, `each` of them written in the same second, and the times asked from."""
            rows = [{"id": n + 1, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1_796_256_000 + n // each))} for n in range(count)]
            asked = []

            def repo_comments(org, repo, since):
                self.assertEqual((org, repo), (ORG, "app"))
                asked.append(since)
                if edited and len(asked) == 2:          # edited between the two answers: it moves to the end
                    rows.append(dict(rows.pop(edited), updated_at="2026-12-31T00:00:00Z"))
                return [row for row in rows if row["updated_at"] >= since][:plan_script.CHANGES_ANSWER]
            gh = mock.Mock()
            gh.repo_comments.side_effect = repo_comments
            return plan_script.comment_changes(gh, fx.cfg())("app", "2026-12-01T00:00:00Z"), asked
        for count, calls in ((0, 1), (299, 1), (300, 2), (380, 2), (plan_script.CHANGES_MOST - 1, 6)):
            found, asked = read(count)
            self.assertEqual(sorted(comment["id"] for comment in found), list(range(1, count + 1)), count)
            self.assertEqual(len(asked), calls, count)
            self.assertEqual(asked[0], "2026-12-01T00:00:00Z")
        self.assertIsNone(read(plan_script.CHANGES_MOST)[0])
        self.assertEqual(len(read(400, each=7)[0]), 400, "none is lost where one second is in two answers")
        found, _asked = read(400, edited=5)
        self.assertEqual({comment["id"]: comment["updated_at"] for comment in found}[6], "2026-12-31T00:00:00Z")
        found, asked = read(400, each=400)
        self.assertIsNone(found, "more in one second than an answer gives")
        self.assertEqual(len(asked), 2)

    def test_a_page_asked_again_the_same_tick_is_the_same_kept_answer(self):
        """Plan changes nothing: what the one read of the changes said holds for the tick."""
        s, first, before = self.two_ticks()
        twice = lambda gh: self.reads(gh) + [gh.comments(ORG, CONTROL, 2)]
        second, found, asked = self.tick(s, carried(first.kept), "tok-b", twice)
        self.assertEqual(found[3], found[2])
        self.assertEqual(second.calls, 2)
        self.assertEqual(second.kept.pages_used, 4)

    def test_a_page_read_afresh_after_the_chains_were_worked_out(self):
        """2026-12-07: the chains are worked out once a tick; a page of one
        read from GitHub since is no longer kept, and the issue's later
        pages then read in full instead of failing the tick (KeyError)."""
        s, first, _ = self.two_ticks()
        kept = carried(first.kept)
        page_one = f"{API}/repos/{ORG}/{CONTROL}/issues/3/comments?per_page=100"
        self.assertIn(page_one, kept._old)
        kept._old[page_one]["read_at"] -= kept_mod.REFRESH_HOURS * 3600
        reviews_first = lambda gh: [gh.issues(ORG, CONTROL, labels=STATE, state="all"), gh.comments(ORG, CONTROL, 2), gh.comments(ORG, CONTROL, 3)]
        second, found, asked = self.tick(s, kept, "tok-b", reviews_first)
        self.assertEqual(found[2], s.comments[3])
        self.assertEqual(found[1], s.comments[2])
        self.assertEqual(second.kept.pages_used, 1)  # the Reviews ledger's

    def test_a_page_past_its_refresh_is_read_afresh(self):
        s, first, _ = self.two_ticks()
        kept = carried(first.kept)
        for entry in kept._old.values():
            entry["read_at"] -= kept_mod.REFRESH_HOURS * 3600
        second, found, asked = self.tick(s, kept, "tok-b")
        self.assertEqual(second.kept.pages_used, 0)
        self.assertEqual(found, self.fresh(s))

    def test_the_changes_are_asked_from_before_the_pages_were_last_known_good(self):
        s, first, _ = self.two_ticks()
        kept = carried(first.kept)
        known = min(e["checked_at"] for e in kept._old.values())
        _, _, asked = self.tick(s, kept, "tok-b")
        (changes,) = [a for a in asked if "issues/comments?" in a]
        since = urllib.parse.parse_qs(changes.split("?", 1)[1])["since"][0]
        self.assertLessEqual(since, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(known - kept_mod.CHANGES_MARGIN + 1)))

    def test_a_file_from_before_checked_at_still_loads(self):
        _, first, _ = self.two_ticks()
        document = json.loads(json.dumps(first.kept.dump(7)))
        for entry in document["entries"]:
            entry.pop("checked_at")
        loaded, why = kept_mod.Kept.load(document, ORG, CONTROL, STATE, ACTIONS_BOT, run_id=7)
        self.assertEqual(why, "")
        self.assertTrue(all(e["checked_at"] == e["read_at"] for e in loaded._old.values()))



class TargetComments(unittest.TestCase):
    """A target repository's issue's comments are never kept (the
    coordinator, 2026-12-03, ticket 1230: no other repository's text in
    `plan-kept`): read in full every tick, and its changes never asked. A
    person's issue in this repository is kept like a ledger."""

    APP = [comment(7, 71, "a question", repo="app"), comment(7, 72, "an answer", repo="app"), comment(7, 73, "thanks", repo="app")]
    tick, fresh, two_ticks = LedgerPages.tick, LedgerPages.fresh, LedgerPages.two_ticks

    def server(self):
        s = TokenServer()
        s.ledger(3, copy.deepcopy(LedgerPages.RUNS))
        s.ledger(2, copy.deepcopy(LedgerPages.REVIEWS))
        s.ledger(7, copy.deepcopy(self.APP), repo="app")
        s.ledger(9, [comment(9, 91, "a person's issue")])
        self.listing(s)
        s.put(f"repos/{ORG}/app/issues?state=open&per_page=100",
              [{"number": 7, "user": {"login": "alice"}, "comments": len(s.everything[("app", 7)]), "updated_at": "2026-12-03T01:00:00Z"}])
        return s

    def listing(self, s):
        s.put(f"repos/{ORG}/{CONTROL}/issues?state=all&labels={STATE}&per_page=100", [
            {"number": 3, "title": "Runs 2026-12", "user": {"login": ACTIONS_BOT}, "comments": len(s.comments[3])},
            {"number": 2, "title": "Reviews 2026-12", "user": {"login": ACTIONS_BOT}, "comments": len(s.comments[2])},
            {"number": 9, "title": "A question", "user": {"login": "alice"}, "comments": len(s.comments.get(9, []))}])

    @staticmethod
    def reads(gh):
        return [gh.issues(ORG, CONTROL, labels=STATE, state="all"), gh.comments(ORG, CONTROL, 3), gh.comments(ORG, CONTROL, 2),
                gh.issues(ORG, "app"), gh.comments(ORG, "app", 7), gh.comments(ORG, CONTROL, 9)]

    def test_a_target_repositorys_comments_are_read_in_full_and_never_kept(self):
        s, first, before = self.two_ticks()
        dumped = json.dumps(first.kept.dump(1))
        for text in ("a question", "an answer", "thanks", "/app/", "/repositories/88/"):
            self.assertNotIn(text, dumped)
        second, found, asked = self.tick(s, carried(first.kept), "tok-b")
        self.assertEqual(found, before)
        self.assertEqual(found, self.fresh(s))
        # Both of the app's pages read; this repository's pages taken as kept,
        # with its one read of what changed; the app's changes never asked.
        self.assertIn(f"/repos/{ORG}/app/issues/7/comments?per_page=100", asked)
        self.assertIn("/repositories/88/issues/7/comments?per_page=100&page=2", asked)
        self.assertNotIn(f"/repos/{ORG}/app/issues/comments", [a.split("?")[0] for a in asked])
        self.assertEqual(second.kept.pages_used, 3 + 1)
        self.assertEqual(fresh_kept().kind(f"{API}/repos/{ORG}/app/issues/7/comments?per_page=100"), "")


def issue(number, updated, repo="app", **more):
    return {"number": number, "title": f"issue {number}", "state": "open", "updated_at": updated, "comments": 0, **more}


class Issues(unittest.TestCase):
    """An issue of this repository (`issues/N`) is taken as kept when an
    issue list read this tick gives it with the same `updated_at`; anything
    else is a full read. Never a pull request's own answer (`pulls/N`), and
    never a target repository's issue."""

    def server(self, listed=(5,), updated="2026-12-03T01:00:00Z"):
        s = TokenServer()
        s.put(f"repos/{ORG}/{CONTROL}/issues/5", issue(5, updated, body="the text"))
        s.put(f"repos/{ORG}/{CONTROL}/issues?state=open&per_page=100", [issue(n, updated) for n in listed])
        s.put(f"repos/{ORG}/{CONTROL}/pulls/6", {"number": 6, "updated_at": updated, "mergeable": True})
        return s

    def tick(self, s, kept, token, order="list first"):
        gh = GitHub(token, api=API)
        gh.kept = kept
        start = len(s.asked)
        with mock.patch("urllib.request.build_opener", s.opener):
            if order == "list first":
                found = [gh.issues(ORG, CONTROL), gh.issue(ORG, CONTROL, 5), gh.pull(ORG, CONTROL, 6)]
            else:
                found = [gh.issue(ORG, CONTROL, 5), gh.issues(ORG, CONTROL), gh.pull(ORG, CONTROL, 6)]
        return gh, found, [urllib.parse.urlsplit(url).path for url, _ in s.asked[start:]]

    def test_the_same_updated_at_is_used_without_a_request(self):
        s = self.server()
        first, before, _ = self.tick(s, fresh_kept(), "tok-a")
        second, found, asked = self.tick(s, carried(first.kept), "tok-b")
        self.assertEqual(found, before)
        self.assertNotIn(f"/repos/{ORG}/{CONTROL}/issues/5", asked)
        self.assertEqual(second.kept.issues_used, 1)
        self.assertEqual(plancost.with_allowance({}, second)["kept_issues"], 1)
        # A pull request's own answer is always read.
        self.assertIn(f"/repos/{ORG}/{CONTROL}/pulls/6", asked)
        self.assertEqual(fresh_kept().kind(f"{API}/repos/{ORG}/{CONTROL}/pulls/6"), "")

    def test_a_later_page_of_a_list_counts_too(self):
        s = self.server(listed=())
        s.put(f"repos/{ORG}/{CONTROL}/issues?state=open&per_page=100", [issue(4, "2026-12-03T01:00:00Z")],
              link=f'<{API}/repositories/88/issues?state=open&per_page=100&page=2>; rel="next"')
        s.pages[f"{API}/repositories/88/issues?state=open&per_page=100&page=2"] = (json.dumps([issue(5, "2026-12-03T01:00:00Z")]).encode(), "")
        first, before, _ = self.tick(s, fresh_kept(), "tok-a")
        second, found, asked = self.tick(s, carried(first.kept), "tok-b")
        self.assertEqual((found, second.kept.issues_used), (before, 1))
        self.assertNotIn(f"/repos/{ORG}/{CONTROL}/issues/5", asked)

    def test_any_doubt_is_a_full_read(self):
        for case in ("changed", "not listed", "asked before the list", "past its refresh"):
            with self.subTest(case):
                s = self.server()
                first, _, _ = self.tick(s, fresh_kept(), "tok-a")
                kept = carried(first.kept)
                if case == "changed":
                    s.put(f"repos/{ORG}/{CONTROL}/issues/5", issue(5, now_iso(), body="edited", state="closed"))
                    s.put(f"repos/{ORG}/{CONTROL}/issues?state=open&per_page=100", [issue(5, now_iso())])
                if case == "not listed":
                    s.put(f"repos/{ORG}/{CONTROL}/issues?state=open&per_page=100", [])
                if case == "past its refresh":
                    for entry in kept._old.values():
                        entry["read_at"] -= kept_mod.REFRESH_HOURS * 3600
                second, found, asked = self.tick(s, kept, "tok-b", "list after" if case == "asked before the list" else "list first")
                self.assertIn(f"/repos/{ORG}/{CONTROL}/issues/5", asked)
                self.assertEqual(second.kept.issues_used, 0)
                self.assertEqual(found[1 if case != "asked before the list" else 0], json.loads(s.pages[f"{API}/repos/{ORG}/{CONTROL}/issues/5"][0]))

    def test_a_target_repositorys_issue_is_never_kept(self):
        s = TokenServer()
        s.put(f"repos/{ORG}/app/issues/5", issue(5, "2026-12-03T01:00:00Z", title="a target's title", body="a target's body"))
        s.put(f"repos/{ORG}/app/issues?state=open&per_page=100", [issue(5, "2026-12-03T01:00:00Z")])

        def tick(kept, token):
            gh = GitHub(token, api=API)
            gh.kept = kept
            start = len(s.asked)
            with mock.patch("urllib.request.build_opener", s.opener):
                found = [gh.issues(ORG, "app"), gh.issue(ORG, "app", 5)]
            return gh, found, [urllib.parse.urlsplit(url).path for url, _ in s.asked[start:]]
        first, before, _ = tick(fresh_kept(), "tok-a")
        self.assertNotIn("a target's", json.dumps(first.kept.dump(1)))
        second, found, asked = tick(carried(first.kept), "tok-b")
        self.assertEqual(found, before)
        self.assertIn(f"/repos/{ORG}/app/issues/5", asked)
        self.assertEqual((second.kept.issues_used, fresh_kept().kind(f"{API}/repos/{ORG}/app/issues/5")), (0, ""))


SHA_A, SHA_B, SHA_C = "a" * 40, "b" * 40, "c" * 40


def comparison(status="ahead", shas=(SHA_B,)):
    return {"status": status, "ahead_by": len(shas), "behind_by": 0, "total_commits": len(shas), "url": "https://x",
            "commits": [{"sha": sha, "commit": {"message": "a target repository's words", "author": {"email": "a@b.c"}}} for sha in shas],
            "files": [{"filename": "secret.py", "patch": "+code"}]}


class Compares(unittest.TestCase):
    """A comparison of two commits by their full SHAs never changes: it is
    kept (only what the readers take of it) and used without asking, from
    tick to tick, capped. A name or a short SHA is always read."""

    def server(self):
        s = TokenServer()
        s.put(f"repos/{ORG}/app/compare/{SHA_A}...{SHA_B}?per_page=1", comparison())
        s.put(f"repos/{ORG}/app/compare/{SHA_A}...{SHA_C}", comparison("diverged", (SHA_B, SHA_C)))
        s.put(f"repos/{ORG}/app/compare/v1.0...v1.1?per_page=1", comparison())
        s.put(f"repos/{ORG}/app/compare/{SHA_A[:7]}...{SHA_B}", comparison())
        return s

    @staticmethod
    def reads(gh):
        carried_prs = gh.get(f"repos/{ORG}/app/compare/{SHA_A}...{SHA_C}")
        return [gh.compare_status(ORG, "app", SHA_A, SHA_B), [c["sha"] for c in carried_prs["commits"]], carried_prs["total_commits"],
                gh.compare_status(ORG, "app", "v1.0", "v1.1"), gh.get(f"repos/{ORG}/app/compare/{SHA_A[:7]}...{SHA_B}")["status"]]

    def tick(self, s, kept, token, reads=None):
        gh = GitHub(token, api=API)
        gh.kept = kept
        start = len(s.asked)
        with mock.patch("urllib.request.build_opener", s.opener):
            found = (reads or self.reads)(gh)
        return gh, found, [urllib.parse.urlsplit(url).path for url, _ in s.asked[start:]]

    def test_full_shas_are_kept_and_used_without_asking(self):
        s = self.server()
        first, before, _ = self.tick(s, fresh_kept(), "tok-a")
        second, found, asked = self.tick(s, carried(first.kept), "tok-b")
        self.assertEqual(found, before)
        self.assertEqual(sorted(asked), sorted([f"/repos/{ORG}/app/compare/v1.0...v1.1", f"/repos/{ORG}/app/compare/{SHA_A[:7]}...{SHA_B}"]))
        self.assertEqual(second.kept.compares_used, 2)
        self.assertEqual(plancost.with_allowance({}, second)["kept_compares"], 2)
        # Kept: the status, the counts and the commits' SHAs, never a target
        # repository's file names, patches or words.
        text = json.dumps(first.kept.dump(1))
        self.assertNotIn("secret.py", text)
        self.assertNotIn("+code", text)
        self.assertNotIn("target repository's words", text)
        for name in ("v1.0", SHA_A[:7]):
            self.assertEqual(fresh_kept().kind(f"{API}/repos/{ORG}/app/compare/{name}...{SHA_B}"), "")

    def test_a_comparison_is_carried_through_ticks_that_did_not_ask(self):
        s = self.server()
        first, before, _ = self.tick(s, fresh_kept(), "tok-a")
        idle, _, _ = self.tick(s, carried(first.kept), "tok-b", reads=lambda gh: [])
        third, found, asked = self.tick(s, carried(idle.kept), "tok-c")
        self.assertEqual(found, before)
        self.assertEqual(third.kept.compares_used, 2)

    def test_the_ones_used_longest_ago_are_dropped_first(self):
        kept = fresh_kept()
        for n in range(5):
            url = f"{API}/repos/{ORG}/app/compare/{SHA_A}...{n:040x}"
            body = kept_mod._compare_kept(json.dumps(comparison()).encode())
            kept._new[url] = {"etag": "-", "body": body, "link": "", "read_at": 1000.0 + n, "checked_at": 1000.0 + n}
        with mock.patch.object(kept_mod, "COMPARE_MOST", 3):
            urls = [entry["url"] for entry in kept.dump(1)["entries"]]
        self.assertEqual(sorted(u[-1] for u in urls), ["2", "3", "4"])
        size = len(kept_mod._compare_kept(json.dumps(comparison()).encode()))
        with mock.patch.object(kept_mod, "COMPARE_BYTES", 2 * size):
            self.assertEqual(len(kept.dump(1)["entries"]), 2)

    def test_the_planners_file_lists_are_read_every_time_and_never_kept(self):
        """planner `compare_files` (the base-move check) asks
        for `page=1`, which is never kept: read from GitHub each tick."""
        s = self.server()
        s.put(f"repos/{ORG}/app/compare/{SHA_A}...{SHA_B}?page=1", comparison())

        def reads(gh):
            return gh.get(f"repos/{ORG}/app/compare/{SHA_A}...{SHA_B}", page=1)["files"]
        first, before, _ = self.tick(s, fresh_kept(), "tok-a", reads=reads)
        self.assertEqual(before, [{"filename": "secret.py", "patch": "+code"}])
        self.assertNotIn("secret.py", json.dumps(first.kept.dump(1)))
        second, found, asked = self.tick(s, carried(first.kept), "tok-b", reads=reads)
        self.assertEqual((found, asked, second.kept.compares_used), (before, [f"/repos/{ORG}/app/compare/{SHA_A}...{SHA_B}"], 0))

    def test_a_comparison_keeps_no_file_name(self):
        found = dict(comparison(), files=[{"filename": "lib/new.py", "previous_filename": "src/old.py", "patch": "+x"}])
        body = kept_mod._compare_kept(json.dumps(found).encode())
        self.assertEqual(set(json.loads(body)), {"status", "ahead_by", "behind_by", "total_commits", "commits"})
        self.assertEqual(kept_mod._compare_kept(body), body)
        # A comparison kept with its files' names (#1183's, for a day) is out
        # of shape: the file is refused whole and every read is a full read.
        named = dict(json.loads(body), files=[{"filename": "lib/new.py"}])
        self.assertNotEqual(kept_mod._compare_kept(json.dumps(named).encode()), json.dumps(named).encode())

    def test_a_file_that_holds_a_target_repositorys_issue_or_comments_is_refused(self):
        for url in (f"{API}/repos/{ORG}/app/issues/3/comments?per_page=100", f"{API}/repos/{ORG}/app/issues/5"):
            with self.subTest(url=url):
                body = json.dumps([{"id": 1, "body": "a target's words"}]).encode()
                document = {"schema": kept_mod.SCHEMA, "run_id": 3, "org": ORG.lower(), "control": CONTROL.lower(), "entries": [
                    {"url": url, "etag": "-", "link": "", "sha256": hashlib.sha256(body).hexdigest(), "body": body.decode(), "read_at": 1, "checked_at": 1}]}
                _, why = kept_mod.Kept.load(document, ORG, CONTROL, STATE, ACTIONS_BOT, run_id=3)
                self.assertEqual(why, "another repository's issue or comments")

    def test_a_kept_comparison_out_of_shape_refuses_the_file(self):
        s = self.server()
        first, _, _ = self.tick(s, fresh_kept(), "tok-a")
        document = json.loads(json.dumps(first.kept.dump(3)))
        for entry in document["entries"]:
            if "/compare/" in entry["url"]:
                entry["body"] = json.dumps(comparison())
                entry["sha256"] = hashlib.sha256(entry["body"].encode()).hexdigest()
        _, why = kept_mod.Kept.load(document, ORG, CONTROL, STATE, ACTIONS_BOT, run_id=3)
        self.assertEqual(why, "a comparison out of shape")


class PlanStep(unittest.TestCase):
    """scripts/plan.py: loads the file beside the plan, keeps its answers
    beside it, and says how many were not modified."""

    def test_a_file_out_of_place_means_full_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "in.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write('{"schema": 2, "org": "acme", "control": "control", "entries": [{"url": "https://x", "etag": "e", "body": "b", "sha256": "0", "read_at": 0}]}')
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                kept = plan_script.load_kept(fx.cfg(), path)
                missing = plan_script.load_kept(fx.cfg(), os.path.join(folder, "none.json"))
            self.assertIn("are not used (an answer does not match its digest)", out.getvalue())
            self.assertEqual((kept.dump(1)["entries"], missing.dump(1)["entries"]), ([], []))

    def test_the_cost_line_says_what_was_taken_without_asking(self):
        gh = type("G", (), {"not_modified": 0, "rate": {}, "kept": type("K", (), {"pages_used": 30, "issues_used": 4, "compares_used": 14})()})()
        cost = plancost.with_allowance(plancost.snapshot("ok", 10.0, 100, 5, 9.0, {}), gh)
        words = plancost.summary_lines(cost)[0]
        for said in ("30 pages of comments", "4 issues", "14 comparisons"):
            self.assertIn(said, words)
        line = plancost.ledger_line(cost)
        self.assertIn(" kept_pages=30 kept_issues=4 kept_compares=14", line)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}], ACTIONS_BOT)
        self.assertEqual((entry["kept_pages"], entry["kept_issues"], entry["kept_compares"]), (30, 4, 14))

    def test_the_cost_line_says_the_304s(self):
        cost = plancost.with_allowance(plancost.snapshot("ok", 10.0, 100, 5, 9.0, {}), type("G", (), {"not_modified": 60, "rate": {}})())
        self.assertEqual(cost["not_modified"], 60)
        self.assertIn("60 answered 304 Not Modified", plancost.summary_lines(cost)[0])
        line = plancost.ledger_line(cost)
        self.assertIn(" not_modified=60 -->", line)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}], ACTIONS_BOT)
        self.assertEqual(entry["not_modified"], 60)


if __name__ == "__main__":
    unittest.main()
