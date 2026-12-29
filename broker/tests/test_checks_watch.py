"""The checks watcher (checkswatch.py; docs/events.md, "The checks watcher";
docs/sessions.md, "Live checks"): each business's GitHub Actions runs while
they run, read once with its events App's installation token and sent to the
session store. GitHub and the store are fakes that answer as they do. No
network."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import checkswatch  # noqa: E402
import relay  # noqa: E402
import tickkeeper  # noqa: E402

NOW = 1796000000.0     # 2026-11-30
TOKEN = "ghs_watch" + "w" * 30
SHA = "3f2a9c1" + "0" * 33
MAIN = "9" * 40


def iso(at):
    return tickkeeper._iso(at)


def gh_run(run_id, status="in_progress", sha=SHA, prs=(), branch="fix", event="pull_request", updated=NOW - 60, repo="example-org/app"):
    return {"id": run_id, "name": "CI", "display_title": "Fix the parser", "path": ".github/workflows/ci.yml", "status": status,
            "conclusion": None if status != "completed" else "success", "run_attempt": 1, "event": event, "head_sha": sha, "head_branch": branch,
            "created_at": iso(NOW - 300), "run_started_at": iso(NOW - 290), "updated_at": iso(updated),
            "html_url": f"https://github.com/{repo}/actions/runs/{run_id}",
            "pull_requests": [{"number": n, "base": {"repo": {"name": repo.split("/")[1]}}} for n in prs]}


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.fail = {}
        self.runs = {"in_progress": [gh_run(11, prs=(7,))], "queued": [gh_run(12, status="queued", sha=MAIN, branch="main", event="push")]}
        self.head_runs = [gh_run(11, prs=(7,)), gh_run(10, status="completed", prs=(7,), updated=NOW - 40 * 60)]

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace(checkswatch.GITHUB_API, "")
        self.calls.append((method, path, headers.get("Authorization", "")[:16], headers.get("If-None-Match"), json.loads(body) if body else None))
        for prefix, answer in self.fail.items():
            if path.startswith(prefix):
                return answer
        etag = {"ETag": f'W/"{abs(hash(path)) % 10 ** 8}"'}
        if headers.get("If-None-Match") == etag["ETag"].lower() or headers.get("If-None-Match") == etag["ETag"]:
            return 304, {"etag": etag["ETag"]}, b""
        tag = {"etag": etag["ETag"]}
        if method == "GET" and path.startswith("/app/installations"):
            return 200, {}, json.dumps([{"id": 4242, "account": {"login": "example-org"}}, {"id": 4343, "suspended_at": iso(NOW)}]).encode()
        if method == "POST" and path == "/app/installations/4242/access_tokens":
            return 201, {}, json.dumps({"token": TOKEN, "expires_at": iso(NOW + 3600)}).encode()
        if method == "GET" and path.startswith("/installation/repositories"):
            return 200, tag, json.dumps({"repositories": [{"full_name": "example-org/app"}, {"full_name": "example-org/old", "archived": True}]}).encode()
        if method == "GET" and path.startswith("/repos/example-org/app/actions/runs?status="):
            state = path.split("status=")[1].split("&")[0]
            return 200, tag, json.dumps({"workflow_runs": self.runs.get(state, [])}).encode()
        if method == "GET" and path == "/repos/example-org/app/pulls/7":
            return 200, tag, json.dumps({"number": 7, "head": {"sha": SHA}}).encode()
        if method == "GET" and path.startswith(f"/repos/example-org/app/actions/runs?head_sha={SHA}"):
            return 200, tag, json.dumps({"workflow_runs": self.head_runs}).encode()
        if method == "GET" and path.startswith("/repos/example-org/app/actions/runs/") and "/jobs" in path:
            return 200, tag, json.dumps({"jobs": [{"id": 1, "name": "Tests", "status": "in_progress", "conclusion": None, "runner_name": "ci-1",
                                                   "started_at": iso(NOW - 200), "completed_at": None,
                                                   "steps": [{"status": "completed"}, {"status": "completed"}, {"status": "in_progress"},
                                                             {"status": "queued"}]}]}).encode()
        return 404, {}, b'{"message":"Not Found"}'


class FakeStore:
    url = "http://store.example:8091/v1/append"

    def __init__(self):
        self.posts = []
        self.wanted = [{"repo": "example-org/app", "number": 7, "session_id": "ses_" + "a" * 26}]

    def token(self):
        return "relay-token"

    def send(self, url, headers, data, timeout, method="POST"):
        assert headers["Session-Tenant"] == "example-co"
        if url.endswith("/v1/checks/wanted"):
            return 200, json.dumps({"schema": 1, "prs": self.wanted}).encode()
        if url.endswith("/v1/checks/live"):
            self.posts.append(json.loads(data))
            return 200, json.dumps({"schema": 1, "kept": 3, "refused": 0}).encode()
        return 404, b"{}"


class ChecksWatchTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.dir.name, "example-co"))
        for name, value in (("github_app_id", "123"), ("github_app_private_key", "not a key: the fake JWT maker never reads it\n")):
            with open(os.path.join(self.dir.name, "example-co", name), "w") as handle:
                handle.write(value)
        self.github, self.store, self.logs = FakeGitHub(), FakeStore(), []
        self.now = [NOW]
        self.watch = checkswatch.ChecksWatch(["example-co"], self.dir.name, self.store, log=lambda **f: self.logs.append(f), send=self.github,
                                             clock=lambda: self.now[0], jwt=lambda app_id, key, now: "jwt.of.app")

    def tearDown(self):
        self.dir.cleanup()

    def test_a_pass_sends_the_whole_set(self):
        self.assertEqual(self.watch.check("example-co"), "watching")
        (body,) = self.store.posts
        self.assertEqual((body["schema"], body["read_at"]), (1, iso(NOW)))
        (pr,) = body["prs"]
        self.assertEqual((pr["repo"], pr["number"], pr["head_sha"]), ("example-org/app", 7, SHA))
        self.assertEqual([r["id"] for r in pr["runs"]], [11], "the run that finished 40 minutes ago is left out")
        run = pr["runs"][0]
        self.assertEqual((run["display_title"], run["workflow"], run["branch"], run["started_at"]), ("Fix the parser", ".github/workflows/ci.yml", "fix",
                                                                                                    iso(NOW - 290)))
        self.assertEqual(run["jobs"], [{"name": "Tests", "status": "in_progress", "conclusion": None, "started_at": iso(NOW - 200),
                                        "completed_at": None, "steps_done": 2, "steps_total": 4, "runner": "ci-1"}])
        (other,) = body["other"]
        self.assertEqual((other["id"], other["repo"], other["branch"], other["head_sha"], other["status"]), (12, "example-org/app", "main", MAIN, "queued"))
        # Only the store's own keys: what sessions.py check_live_checks takes.
        self.assertEqual(set(body), {"schema", "read_at", "prs", "other"})
        self.assertLessEqual(set(run), {"id", "name", "display_title", "workflow", "status", "conclusion", "attempt", "event", "created_at",
                                        "started_at", "updated_at", "url", "jobs", "branch"})

    def test_the_token_asks_for_reads_only_and_the_archived_repository_is_skipped(self):
        self.watch.check("example-co")
        mints = [c for c in self.github.calls if c[0] == "POST"]
        self.assertEqual([(c[1], c[4]) for c in mints], [("/app/installations/4242/access_tokens",
                                                         {"permissions": {"actions": "read", "pull_requests": "read", "metadata": "read"}})],
                         "the suspended installation gets no token")
        self.assertFalse([c for c in self.github.calls if "/example-org/old/" in c[1]])
        self.assertTrue(all(c[2].startswith("Bearer ghs_watch") for c in self.github.calls if c[1].startswith("/repos/")))

    def test_the_next_pass_reads_with_etags_and_reuses_the_answers(self):
        self.watch.check("example-co")
        self.assertEqual(self.watch.check("example-co"), "not_yet", "at most every two minutes")
        self.now[0] += checkswatch.PASS_SECONDS
        before = len(self.github.calls)
        self.assertEqual(self.watch.check("example-co"), "watching")
        again = self.github.calls[before:]
        repo_reads = [c for c in again if c[1].startswith("/repos/")]
        self.assertTrue(repo_reads and all(c[3] for c in repo_reads), "every read sends the ETag of its last answer")
        self.assertFalse([c for c in again if c[1].startswith("/app/installations") or c[1].startswith("/installation/")],
                         "installations and repositories are read again hourly")
        self.assertEqual(self.store.posts[0], dict(self.store.posts[1], read_at=iso(NOW)), "a 304 gives the same set")

    def test_a_rate_limit_backs_off_until_its_reset(self):
        self.github.fail["/repos/example-org/app/actions/runs?status=in_progress"] = (403, {"x-ratelimit-remaining": "0",
                                                                                           "x-ratelimit-reset": str(int(NOW + 900))}, b"{}")
        self.assertEqual(self.watch.check("example-co"), "rate_limited")
        self.assertEqual(self.store.posts, [], "nothing half-read is sent")
        self.now[0] += checkswatch.PASS_SECONDS
        self.assertEqual(self.watch.check("example-co"), "backing_off")
        self.assertEqual(self.logs[-1]["result"], "rate_limited")
        self.assertNotIn(TOKEN, json.dumps(self.logs))

    def test_no_app_waits_an_hour(self):
        os.remove(os.path.join(self.dir.name, "example-co", "github_app_id"))
        self.assertEqual(self.watch.check("example-co"), "no_app")
        self.assertFalse(self.github.calls)

    def test_a_store_that_is_away(self):
        self.store.url = ""
        self.assertEqual(self.watch.check("example-co"), "store_unreachable")
        self.assertFalse(self.github.calls)


# The forge's answers as a real Forgejo 15.0.13 gave them (control#5000's recording, broker/tests/fixtures):
# its runs and its tasks of a repository `acme/app`, served here as the business's `example-org/app`
# at the forge's https address (the recording's forge had no TLS).
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "forge-runs-15.0.13.json"), encoding="utf-8") as _handle:
    RECORDED = json.load(_handle)
FORGE_API, FORGE_WEB = "http://forgejo-http.forgejo-example.svc:3000", "https://forge.example.test"
FNOW = tickkeeper._parse_time("2026-12-22T09:45:00Z")     # four minutes after the recording's last run ended


# The forge numbers a moved repository's pull requests from pullkeys.FIRST (scripts/agentlib/pullkeys.py), far above
# GitHub's: the recording's #1 is served as that.
PULL = checkswatch.FORGE_FIRST_PULL


def recorded(kind, repo="example-org/app"):
    raw = json.dumps(RECORDED[kind]).replace("http://agents-forge-checks-proof:3000/acme/app/", f"{FORGE_WEB}/{repo}/")
    return json.loads(raw.replace('"prettyref": "#1"', f'"prettyref": "#{PULL}"').replace('"head_branch": "#1"', f'"head_branch": "#{PULL}"'))


class FakeForge:
    """The lab forge's API, as the reader sees it: GET only, as the engine's account with `Sudo`."""

    def __init__(self):
        self.calls, self.down, self.status, self.web, self.webs = [], False, 200, FORGE_WEB, {}
        self.repos = {"example-org/app": (recorded("runs"), recorded("tasks"))}
        self.open_pulls = {"example-org/app": []}            # what `pulls?state=open` lists
        self.statuses = json.loads(json.dumps(RECORDED["statuses"]).replace('"/acme/app/', '"/example-org/app/'))
        self.pulls = {PULL: "5765fa8573151bed20f0585be05b3d2679a57d4a"}     # the recording's pull request #1, at the commit its run ran on

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        asked = url.split("/api/v1/", 1)[-1]
        if self.down or (getattr(self, "away_at", "") and asked.startswith(self.away_at)):
            raise OSError("away")
        for start, refused in getattr(self, "refuse", {}).items():
            if asked.startswith(start):
                return refused, "", b'{"message":"no","url":"' + FORGE_API.encode() + b'/api/swagger"}'

        if self.status != 200:
            return self.status, "", b'{"message":"no","url":"' + FORGE_API.encode() + b'/api/swagger"}'
        empty = {"workflow_runs": [], "total_count": 0}
        # Each repository here has its working copy too, with nothing in it unless a test says otherwise.
        known = {**{repo.replace("example-org/", "example-org-work/", 1): (empty, empty) for repo in self.repos if repo.startswith("example-org/")},
                 **self.repos}
        for repo, (runs, tasks) in known.items():
            if url == f"{FORGE_API}/api/v1/repos/{repo}":
                return 200, "", json.dumps({"full_name": repo, "html_url": f"{self.webs.get(repo, self.web)}/{repo}"}).encode()
            if url.startswith(f"{FORGE_API}/api/v1/repos/{repo}/actions/runs?"):
                return 200, str(runs["total_count"]), json.dumps(runs).encode()
            if url.startswith(f"{FORGE_API}/api/v1/repos/{repo}/actions/tasks?"):
                return 200, str(tasks["total_count"]), json.dumps(tasks).encode()
            if url.startswith(f"{FORGE_API}/api/v1/repos/{repo}/pulls?state=open&") and repo in self.open_pulls:
                rows = self.open_pulls[repo] if "page=1&" in url or url.endswith("page=1") else []
                return 200, str(len(self.open_pulls[repo])), json.dumps(rows).encode()
            if url.startswith(f"{FORGE_API}/api/v1/repos/{repo}/pulls/"):
                number = int(url.rsplit("/", 1)[1])
                if number in self.pulls:
                    return 200, "", json.dumps({"number": number, "head": {"sha": self.pulls[number]}}).encode()
            if url.startswith(f"{FORGE_API}/api/v1/repos/{repo}/commits/") and "/statuses?" in url and "page=1&" in url:
                rows = self.statuses.get(url.split("/commits/")[1].split("/")[0])
                if rows is not None:
                    return 200, str(len(rows)), json.dumps(rows).encode()
        return 404, "", b'{"message":"not found","url":"' + FORGE_API.encode() + b'/api/swagger"}'


class FakeHomes:
    """homes.py's Homes as the tick said it: {repository name: "github" | "forge" | None (not known)}."""

    def __init__(self, homes, owner="example-org", told=True):
        self.homes, self.owner, self.said = homes, owner, told

    def told(self, business):
        return self.said

    def home_of(self, business, repository, now):
        owner, _, name = repository.lower().partition("/")
        return self.homes.get(name, "github") if owner == self.owner else None

    def snapshot(self, now):
        return {"example-co": {"owner": self.owner, "homes": {n: h for n, h in self.homes.items() if h}, "at": now, "run": 1, "moved": []}}


class ForgeHome(unittest.TestCase):
    """A repository whose home is the lab forge is read there, in the same shape; one that can't be read says so."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        for business, files in (("example-co", (("github_app_id", "123"), ("github_app_private_key", "not a key\n"))),):
            os.makedirs(os.path.join(self.dir.name, "apps", business))
            for name, value in files:
                with open(os.path.join(self.dir.name, "apps", business, name), "w") as handle:
                    handle.write(value)
        os.makedirs(os.path.join(self.dir.name, "forge", "example-co"))
        for name, value in (("username", "engine"), ("password", "p" * 24)):
            with open(os.path.join(self.dir.name, "forge", "example-co", name), "w") as handle:
                handle.write(value)
        self.github, self.store, self.logs, self.forge = FakeGitHub(), FakeStore(), [], FakeForge()
        self.store.wanted = [{"repo": "example-org/app", "number": PULL, "session_id": "ses_" + "a" * 26}]
        self.homes = FakeHomes({"app": "forge"})
        self.now = [FNOW]
        self.watch = checkswatch.ChecksWatch(["example-co"], os.path.join(self.dir.name, "apps"), self.store, log=lambda **f: self.logs.append(f),
                                             send=self.github, clock=lambda: self.now[0], jwt=lambda app_id, key, now: "jwt.of.app",
                                             homes=lambda: self.homes, owners={"example-co": "example-org"},
                                             forge=checkswatch.ForgeRuns({"example-co": FORGE_API}, os.path.join(self.dir.name, "forge"), http=self.forge))

    def tearDown(self):
        self.dir.cleanup()

    def test_its_runs_come_from_the_forge_in_the_same_shape(self):
        self.assertEqual(self.watch.check("example-co"), "watching")
        (body,) = self.store.posts
        self.assertEqual(body["forge"], FORGE_WEB)
        self.assertNotIn("unread", body)
        self.assertFalse([c for c in self.github.calls if c[1].startswith("/repos/example-org/app/")], "its GitHub copy's runs are not its own")
        # The wanted pull request #1: its run that failed four minutes ago, with its jobs as they last ran.
        (pr,) = body["prs"]
        self.assertEqual((pr["repo"], pr["number"], pr["head_sha"]), ("example-org/app", PULL, "5765fa8573151bed20f0585be05b3d2679a57d4a"))
        (run,) = pr["runs"]
        self.assertEqual({k: run[k] for k in ("id", "name", "workflow", "status", "conclusion", "attempt", "event", "branch", "url", "display_title")},
                         {"id": 9, "name": "ci.yml", "workflow": "ci.yml", "status": "completed", "conclusion": "failure", "attempt": 1,
                          "event": "pull_request", "branch": None, "url": f"{FORGE_WEB}/example-org/app/actions/runs/6", "display_title": "work"})
        self.assertEqual((run["created_at"], run["started_at"], run["updated_at"]), ("2026-12-22T09:41:23Z", "2026-12-22T09:41:24Z", "2026-12-22T09:41:26Z"))
        self.assertEqual([(j["name"], j["status"], j["conclusion"]) for j in run["jobs"]],
                         [("good", "completed", "success"), ("Bad one", "completed", "failure"), ("off", "completed", "skipped"),
                          ("many (1)", "completed", "success"), ("many (2)", "completed", "success")])
        self.assertEqual({(j["steps_done"], j["steps_total"], j["runner"]) for j in run["jobs"]}, {(0, 0, None)}, "Forgejo 15 tells no steps")
        # The run still going on main (its stop time the forge's 1970), with its job waiting for a runner.
        (other,) = body["other"]
        self.assertEqual((other["id"], other["repo"], other["branch"], other["status"], other["conclusion"], other["head_sha"]),
                         (7, "example-org/app", "main", "in_progress", None, other["head_sha"]))
        self.assertEqual([(j["name"], j["status"], j["completed_at"]) for j in other["jobs"]], [("wait", "in_progress", None)])
        # Only the store's own keys, as check_live_checks takes them.
        for record in (run, other):
            self.assertLessEqual(set(record) - {"repo", "head_sha"}, {"id", "name", "display_title", "workflow", "status", "conclusion", "attempt", "event",
                                                                     "created_at", "started_at", "updated_at", "url", "jobs", "branch"})

    def test_it_reads_as_the_reader_and_only_reads(self):
        self.watch.check("example-co")
        self.assertEqual(sorted({c[0].split("?")[0] for c in self.forge.calls}),
                         [f"{FORGE_API}/api/v1/repos/example-org-work/app/actions/runs", f"{FORGE_API}/api/v1/repos/example-org/app",
                          f"{FORGE_API}/api/v1/repos/example-org/app/actions/runs", f"{FORGE_API}/api/v1/repos/example-org/app/actions/tasks",
                          f"{FORGE_API}/api/v1/repos/example-org/app/pulls/{PULL}"])
        for _url, headers in self.forge.calls:
            self.assertEqual(headers["Sudo"], "ghost-reviewer")
            self.assertTrue(headers["Authorization"].startswith("Basic "))
        self.assertNotIn("p" * 24, json.dumps(self.logs))

    def test_a_push_that_started_no_workflow_leaves_the_head_without_checks(self):
        self.forge.pulls[PULL] = "c" * 40
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["prs"], [], "the older commit's run is not the head's")
        self.assertEqual(sorted({c[0].split("?")[0].rsplit("/api/v1/", 1)[1] for c in self.forge.calls}),
                         ["repos/example-org-work/app/actions/runs", "repos/example-org/app", "repos/example-org/app/actions/runs",
                          "repos/example-org/app/actions/tasks", f"repos/example-org/app/pulls/{PULL}"])

    def test_a_pull_request_the_forge_does_not_give_says_so(self):
        self.forge.pulls = {}
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "forge_missing"}])
        self.assertEqual((body["prs"], [o["id"] for o in body["other"]]), ([], [7]), "that one's runs alone: the rest still shown")

    def test_a_task_it_cannot_read_is_said(self):
        _runs, tasks = self.forge.repos["example-org/app"]
        tasks["workflow_runs"].insert(0, {"id": 99, "run_number": 4, "name": "wait", "status": None})
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["unread"], [{"repo": "example-org/app", "why": "forge_run_unreadable"}])

    def test_a_rerun_is_its_attempt(self):
        runs, tasks = self.forge.repos["example-org/app"]
        run = next(r for r in runs["workflow_runs"] if r["index_in_repo"] == 2)
        run.update(status="running", stopped="1970-01-01T00:00:00Z")
        self.watch.check("example-co")
        (body,) = self.store.posts
        again = next(o for o in body["other"] if o["id"] == run["id"])
        self.assertEqual(again["attempt"], 2, "its jobs ran twice")
        self.assertEqual(len(again["jobs"]), 5, "each job once, as it last ran")

    def test_jobs_placed_by_the_commits_statuses(self):
        """Two jobs of one name (the statuses name two places), each run twice; and a status a writer made is not read."""
        runs, tasks = self.forge.repos["example-org/app"]
        run = next(r for r in runs["workflow_runs"] if r["index_in_repo"] == 2)
        run.update(status="running", stopped="1970-01-01T00:00:00Z")
        sha = run["commit_sha"]
        good = [t for t in tasks["workflow_runs"] if t["run_number"] == 2 and t["name"] == "good"]
        # A second job named `good`, run twice: ahead of the first's first time, then after its second, failing then.
        tasks["workflow_runs"] += [dict(good[-1], id=2, status="success"), dict(good[0], id=50, status="failure")]
        rows = self.forge.statuses[sha]
        twin = next(r for r in rows if r["context"] == "CI / good (push)")
        rows.append(dict(twin, id=900, target_url=twin["target_url"].rsplit("/", 1)[0] + "/9"))
        rows.append(dict(twin, id=901, target_url=twin["target_url"].rsplit("/", 1)[0] + "/8", creator={"id": 3, "login": "writer"}))
        rows.append({k: v for k, v in dict(twin, id=902, target_url=twin["target_url"].rsplit("/", 1)[0] + "/7").items() if k != "creator"})
        self.watch.check("example-co")
        again = next(o for o in self.store.posts[0]["other"] if o["id"] == run["id"])
        self.assertEqual(again["attempt"], 2, "the jobs of one name each ran twice")
        goods = [j for j in again["jobs"] if j["name"] == "good"]
        self.assertEqual(sorted(j["conclusion"] for j in goods), ["failure", "success", "success", "success"],
                         "two jobs named `good`: which ran again can't be told, so every time is shown")
        self.assertEqual(len(again["jobs"]), 8, "the others, one job each, as they last ran")
        # Of the statuses, the forge's own alone: a writer's, or one with no creator field, is no job's place.
        found = self.watch.forge._places("example-co", "example-org/app", "example-org/app", sha)
        self.assertEqual(found[(2, "CI / good")], {0, 9})
        self.assertEqual(checkswatch._places_by_name(found, 2, {"good": [], "Bad one": []}), {(2, "good"): 2, (2, "Bad one"): 1})
        # A workflow with no name: its statuses read `/ <job> (<event>)`.
        self.assertEqual(checkswatch._places_by_name({(1, "/ only"): {0}}, 1, {"only": []}), {(1, "only"): 1})

    def test_two_names_alike_on_a_screen_are_two_jobs(self):
        stamp = {"run_started_at": "2026-12-22T09:41:24Z", "updated_at": "2026-12-22T09:41:25Z"}
        named, bad = checkswatch._forge_tasks([dict(stamp, id=1, run_number=3, name="unit  tests", status="failure"),
                                               dict(stamp, id=2, run_number=3, name="unit tests", status="success"),
                                               dict(stamp, id=3, run_number=3, name="unit  tests", status="failure"),
                                               dict(stamp, id=4, run_number=3, name="unit tests", status="failure")])
        self.assertEqual((sorted(named[3]), bad), (["unit  tests", "unit tests"], 0))
        places = checkswatch._places_by_name({(3, "CI / unit  tests"): {0}, (3, "CI / unit tests"): {1}}, 3, named[3])
        self.assertEqual(places, {(3, "unit  tests"): 1, (3, "unit tests"): 1}, "each status its own job's")
        jobs, attempt = checkswatch._forge_jobs(3, named[3], places)
        self.assertEqual((sorted(j["conclusion"] for j in jobs), attempt), (["failure", "failure"], 2), "each as it last ran, each ran twice")
        # Only two jobs of one name, each run twice: every task shown, and the attempt is at least two.
        twins, _bad = checkswatch._forge_tasks([dict(stamp, id=n, run_number=5, name="shard", status="success") for n in range(1, 5)])
        jobs, attempt = checkswatch._forge_jobs(5, twins[5], {(5, "shard"): 2})
        self.assertEqual((len(jobs), attempt), (4, 2))
        self.assertEqual(checkswatch._forge_jobs(5, twins[5], None)[1], 1, "places not known: no count is claimed")

    def test_empty_statuses_fold_nothing(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        run = next(r for r in runs["workflow_runs"] if r["index_in_repo"] == 2)
        run.update(status="running", stopped="1970-01-01T00:00:00Z")
        self.forge.statuses[run["commit_sha"]] = []
        self.watch.check("example-co")
        again = next(o for o in self.store.posts[0]["other"] if o["id"] == run["id"])
        self.assertEqual((again["attempt"], len(again["jobs"])), (1, 10), "a run with no statuses (started by hand): every task shown")

    def test_two_jobs_of_one_name_are_two_jobs(self):
        """Without the commit's statuses a rerun can't be told from two jobs of one name: every task is shown, none hidden."""
        runs, _tasks = self.forge.repos["example-org/app"]
        run = next(r for r in runs["workflow_runs"] if r["index_in_repo"] == 2)
        run.update(status="running", stopped="1970-01-01T00:00:00Z")
        self.forge.statuses = {}
        self.watch.check("example-co")
        again = next(o for o in self.store.posts[0]["other"] if o["id"] == run["id"])
        self.assertEqual((again["attempt"], len(again["jobs"])), (1, 10))
        self.assertEqual(sum(1 for j in again["jobs"] if j["conclusion"] == "failure"), 2, "both failures of `Bad one` shown")

    def test_a_forge_that_cannot_be_read_says_so(self):
        for case, why in ((lambda: setattr(self.forge, "down", True), "forge_away"), (lambda: setattr(self.forge, "status", 403), "forge_refused"),
                          (lambda: setattr(self.forge, "status", 500), "forge_failed")):
            with self.subTest(why=why):
                self.forge.down, self.forge.status = False, 200
                case()
                self.store.posts.clear()
                self.now[0] += checkswatch.PASS_SECONDS
                self.assertEqual(self.watch.check("example-co"), "quiet")
                (body,) = self.store.posts
                self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": why}])
                self.assertEqual((body["prs"], body["other"]), ([], []), "nothing of it shown as if it had no runs")

    def test_a_forge_away_is_asked_once_a_pass(self):
        self.homes = FakeHomes({"app": "forge", "site": "forge", "docs": "forge"})
        self.forge.down = True
        self.watch.check("example-co")
        self.assertEqual(len(self.forge.calls), 1, "one forge: the first that times out says it for all")
        self.assertEqual([u["why"] for u in self.store.posts[0]["unread"]], ["forge_away"] * 3)
        # Away midway through a repository (its pull request, then its statuses): no more asked, nothing of it shown.
        self.forge.down, self.forge.calls, self.store.posts = False, [], []
        class AwayAtPulls(FakeForge):
            def __call__(me, url, headers, timeout):
                if "/pulls/" in url:
                    me.calls.append((url, dict(headers)))
                    raise OSError("away")
                return FakeForge.__call__(me, url, headers, timeout)
        self.forge.__class__ = AwayAtPulls
        self.store.wanted = [{"repo": "example-org/app", "number": PULL + n, "session_id": "ses_" + "a" * 26} for n in range(20)]
        self.now[0] += checkswatch.PASS_SECONDS
        self.watch.check("example-co")
        self.assertEqual(sum(1 for c in self.forge.calls if "/pulls/" in c[0]), 1, "one timeout a pass")
        self.assertEqual([u["why"] for u in self.store.posts[0]["unread"]], ["forge_away"] * 3)
        self.assertEqual((self.store.posts[0]["prs"], self.store.posts[0]["other"]), ([], []))

    def test_a_forge_away_at_the_statuses(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        next(r for r in runs["workflow_runs"] if r["index_in_repo"] == 2).update(status="running", stopped="1970-01-01T00:00:00Z")

        class AwayAtStatuses(FakeForge):
            def __call__(me, url, headers, timeout):
                if "/statuses?" in url:
                    me.calls.append((url, dict(headers)))
                    raise OSError("away")
                return FakeForge.__call__(me, url, headers, timeout)
        self.forge.__class__ = AwayAtStatuses
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "forge_away"}])
        self.assertEqual((body["prs"], body["other"]), ([], []), "nothing half-read shown")

    def test_wanted_forge_runs_take_their_jobs_first(self):
        self.homes = FakeHomes({"app": "forge", "site": "github"})
        self.github.runs = {"in_progress": [gh_run(1000 + n, sha=MAIN, branch="main", event="push", repo="example-org/site") for n in range(20)]}
        self.github.head_runs = []
        real_installs = FakeGitHub.__call__

        def calls(me, method, url, headers, body, timeout):
            path = url.replace(checkswatch.GITHUB_API, "")
            if path.startswith("/installation/repositories"):
                return 200, {}, json.dumps({"repositories": [{"full_name": "example-org/site"}]}).encode()
            if path.startswith("/repos/example-org/site/actions/runs?status="):
                state = path.split("status=")[1].split("&")[0]
                return 200, {}, json.dumps({"workflow_runs": me.runs.get(state, [])}).encode()
            if path.startswith("/repos/example-org/site/actions/runs/") and "/jobs" in path:
                return 200, {}, json.dumps({"jobs": [{"id": n, "name": f"j{n}", "status": "in_progress", "steps": []} for n in range(60)]}).encode()
            return real_installs(me, method, url, headers, body, timeout)
        self.github.__class__ = type("Busy", (FakeGitHub,), {"__call__": calls})
        self.watch.check("example-co")
        (body,) = self.store.posts
        (pr,) = body["prs"]
        self.assertEqual((pr["repo"], len(pr["runs"][0]["jobs"])), ("example-org/app", 5), "its jobs, before GitHub's used the budget")

    def test_a_wanted_pull_request_with_no_token_to_read_it(self):
        self.homes = FakeHomes({"app": "forge"})
        self.store.wanted.append({"repo": "other-org/site", "number": 3, "session_id": "ses_" + "e" * 26})
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["unread"], [{"repo": "other-org/site", "why": "no_token"}])
        self.assertFalse([c for c in self.github.calls if "/other-org/" in c[1]], "never with another owner's token")

    def test_a_wanted_pull_requests_runs_are_its_heads(self):
        """GitHub names the pull request on an older commit's run too: only the head's are its checks."""
        self.homes = FakeHomes({"app": "github"})
        self.store.wanted = [{"repo": "example-org/app", "number": 7, "session_id": "ses_" + "a" * 26}]
        self.github.runs = {"in_progress": [gh_run(11, prs=(7,)), gh_run(13, sha="1" * 40, prs=(7,))]}
        self.watch.check("example-co")
        (pr,) = self.store.posts[0]["prs"]
        self.assertEqual([r["id"] for r in pr["runs"]], [11])

    def test_the_forges_first_number_is_the_engines(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "..", "scripts", "agentlib", "pullkeys.py"), encoding="utf-8") as handle:
            self.assertIn(f"FIRST = {checkswatch.FORGE_FIRST_PULL} ", handle.read())

    def test_a_pull_request_from_before_the_move_is_not_asked_of_the_forge(self):
        self.store.wanted = [{"repo": "example-org/app", "number": 7, "session_id": "ses_" + "a" * 26}]
        self.watch.check("example-co")
        self.assertFalse([c for c in self.forge.calls if "/pulls/" in c[0]])
        self.assertEqual(self.store.posts[0]["prs"], [])

    def test_a_full_page_of_archived_ones_is_still_full(self):
        self.homes = FakeHomes({"app": "forge", "vault": "github"})
        page = [{"full_name": f"example-org/old{n:03d}", "archived": True} for n in range(checkswatch.MAX_REPOS)]
        self.github.fail["/installation/repositories"] = (200, {}, json.dumps({"repositories": page}).encode())
        self.watch.check("example-co")
        self.assertIn({"repo": "example-org/vault", "why": "not_listed"}, self.store.posts[0]["unread"])

    def test_a_full_app_list_is_said_of_its_owner_alone(self):
        self.homes = FakeHomes({"app": "forge", "vault": "github"})
        page = [{"full_name": f"other-org/r{n:03d}"} for n in range(checkswatch.MAX_REPOS)]
        self.github.fail["/installation/repositories"] = (200, {}, json.dumps({"repositories": page}).encode())
        self.watch.check("example-co")
        self.assertIn({"repo": "example-org/vault", "why": "not_installed"}, self.store.posts[0]["unread"], "another owner's full list says nothing of ours")

    def test_a_full_app_list_is_not_said_to_be_uninstalled(self):
        self.homes = FakeHomes({"app": "forge", "vault": "github"})
        page = [{"full_name": "example-org/app"}, {"full_name": "example-org/old", "archived": True}]
        page += [{"full_name": f"example-org/r{n:03d}"} for n in range(checkswatch.MAX_REPOS - len(page))]
        self.github.fail["/installation/repositories"] = (200, {}, json.dumps({"repositories": page}).encode())
        self.watch.check("example-co")
        self.assertIn({"repo": "example-org/vault", "why": "not_listed"}, self.store.posts[0]["unread"],
                      "a full page, an archived one among it: maybe cut, so not said to be uninstalled")

    def test_a_head_out_of_shape_is_missing_not_a_crash(self):
        self.homes = FakeHomes({"app": "github"})
        self.store.wanted = [{"repo": "example-org/app", "number": 7, "session_id": "ses_" + "a" * 26}]
        self.github.fail["/repos/example-org/app/pulls/7"] = (200, {}, b'{"number": 7, "head": ["x"]}')
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["unread"], [{"repo": "example-org/app", "why": "github_missing"}])
        self.assertEqual(self.store.posts[0]["prs"], [], "its running run is not shown as its head's")

    def test_a_running_run_of_a_wanted_pull_request_comes_first(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        pr_run = next(r for r in runs["workflow_runs"] if r["prettyref"] == f"#{PULL}")
        pr_run.update(status="running", stopped="1970-01-01T00:00:00Z", updated="2026-12-22T09:41:00Z")
        for n in range(checkswatch.MAX_RUNS):
            runs["workflow_runs"].insert(0, dict(pr_run, id=100 + n, index_in_repo=100 + n, status="success", updated="2026-12-22T09:44:00Z",
                                                 html_url=f"{FORGE_WEB}/example-org/app/actions/runs/{100 + n}"))
        self.watch.check("example-co")
        (pr,) = self.store.posts[0]["prs"]
        self.assertEqual(len(pr["runs"]), checkswatch.MAX_RUNS)
        self.assertIn(pr_run["id"], [r["id"] for r in pr["runs"]], "the one still running is kept")

    def test_no_account_for_the_forge_says_so(self):
        os.remove(os.path.join(self.dir.name, "forge", "example-co", "password"))
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["unread"], [{"repo": "example-org/app", "why": "no_account"}])
        self.assertFalse(self.forge.calls)

    def test_a_home_not_known_says_so(self):
        self.homes = FakeHomes({"app": None})
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "home_unknown"}])
        self.assertFalse([c for c in self.github.calls if c[1].startswith("/repos/example-org/app/actions/")], "nor read where it may not live")
        self.assertFalse(self.forge.calls)

    def test_github_away_the_forge_is_still_read(self):
        """With GitHub not answering, the forge's repositories are still shown; GitHub's say why they are not."""
        self.homes = FakeHomes({"app": "github", "site": "forge"})
        self.forge.repos = {"example-org/site": (recorded("runs", "example-org/site"), recorded("tasks", "example-org/site"))}
        self.github.fail["/repos/example-org/app/actions/runs?status=in_progress"] = (403, {"x-ratelimit-remaining": "0",
                                                                                           "x-ratelimit-reset": str(int(FNOW + 900))}, b"{}")
        self.assertEqual(self.watch.check("example-co"), "watching")
        (body,) = self.store.posts
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "rate_limited"}])
        self.assertEqual([(o["repo"], o["id"]) for o in body["other"]], [("example-org/site", 7)])
        # Backing off from GitHub: the forge is read every pass all the same.
        self.now[0] += checkswatch.PASS_SECONDS
        self.assertEqual(self.watch.check("example-co"), "watching")
        self.assertEqual(self.store.posts[-1]["unread"], [{"repo": "example-org/app", "why": "backing_off"}])
        # No App at all: the same.
        os.remove(os.path.join(self.dir.name, "apps", "example-co", "github_app_id"))
        self.watch.keep["example-co"] = checkswatch.Keep()
        self.now[0] += checkswatch.PASS_SECONDS
        self.assertEqual(self.watch.check("example-co"), "watching")
        self.assertEqual([(o["repo"], o["id"]) for o in self.store.posts[-1]["other"]], [("example-org/site", 7)])

    def test_github_refusing_a_runs_jobs_keeps_the_forge(self):
        self.homes = FakeHomes({"app": "github", "site": "forge", "docs": None})
        self.forge.repos = {"example-org/site": (recorded("runs", "example-org/site"), recorded("tasks", "example-org/site"))}
        self.store.wanted = [{"repo": "example-org/app", "number": 7, "session_id": "ses_" + "a" * 26},
                             {"repo": "example-org/docs", "number": 2, "session_id": "ses_" + "b" * 26}]
        self.github.fail["/repos/example-org/app/actions/runs/11/jobs"] = (429, {"retry-after": "60"}, b"{}")
        self.assertEqual(self.watch.check("example-co"), "watching")
        (body,) = self.store.posts
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "rate_limited"}, {"repo": "example-org/docs", "why": "home_unknown"}])
        self.assertEqual(([p["repo"] for p in body["prs"]], [(o["repo"], o["id"]) for o in body["other"]]), ([], [("example-org/site", 7)]),
                         "nothing half-read of GitHub")

    def test_a_forge_with_nothing_running_still_clears_the_screen(self):
        """No GitHub App, and the forge's runs all ended long ago: the set sent is empty, not left as it was."""
        os.remove(os.path.join(self.dir.name, "apps", "example-co", "github_app_id"))
        runs, _tasks = self.forge.repos["example-org/app"]
        for run in runs["workflow_runs"]:
            run.update(status="success", stopped=run["updated"])
        self.now[0] = FNOW + 2 * 3600
        self.assertEqual(self.watch.check("example-co"), "quiet")
        (body,) = self.store.posts
        self.assertEqual((body["prs"], body["other"]), ([], []))
        self.assertNotIn("unread", body)

    def test_a_run_it_cannot_read_is_said_beside_the_rest(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        runs["workflow_runs"][0]["html_url"] = "http://forge.example.test/example-org/app/actions/runs/8"
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "forge_run_unreadable"}])
        self.assertEqual([o["id"] for o in body["other"]], [7], "the rest still shown")

    def test_only_the_pull_requests_head_is_its_runs(self):
        """A newer push to pull request #1: the older commit's run is not the head's, however recent."""
        runs, _tasks = self.forge.repos["example-org/app"]
        newer = dict(next(r for r in runs["workflow_runs"] if r["prettyref"] == f"#{PULL}"), id=12, index_in_repo=9, commit_sha="a" * 40, status="running",
                     created="2026-12-22T09:43:00Z", updated="2026-12-22T09:43:01Z", stopped="1970-01-01T00:00:00Z",
                     html_url=f"{FORGE_WEB}/example-org/app/actions/runs/9")
        runs["workflow_runs"].insert(0, newer)
        self.forge.pulls[PULL] = "a" * 40
        self.watch.check("example-co")
        (pr,) = self.store.posts[0]["prs"]
        self.assertEqual((pr["head_sha"], [r["id"] for r in pr["runs"]]), ("a" * 40, [12]))

    def test_an_unreadable_newest_push_hides_the_older_ones(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        newer = dict(next(r for r in runs["workflow_runs"] if r["prettyref"] == f"#{PULL}"), id=12, index_in_repo=9, commit_sha="a" * 40,
                     created="2026-12-22T09:43:00Z", html_url="http://forge.example.test/example-org/app/actions/runs/9")
        runs["workflow_runs"].insert(0, newer)
        self.forge.pulls[PULL] = "a" * 40
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual(body["prs"], [], "the older push's run is not shown as the head's")
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "forge_run_unreadable"}])

    def test_rows_out_of_shape_alone(self):
        runs, tasks = self.forge.repos["example-org/app"]
        runs["workflow_runs"].insert(0, ["not", "a", "run"])
        runs["workflow_runs"].insert(0, dict(runs["workflow_runs"][1], id=99, status=["running"]))
        tasks["workflow_runs"].insert(0, dict(tasks["workflow_runs"][0], status={"x": 1}))
        tasks["workflow_runs"].insert(0, "task")
        long_file = "w" * 200
        next(r for r in runs["workflow_runs"] if isinstance(r, dict) and r["id"] == 7)["workflow_id"] = long_file
        self.assertEqual(self.watch.check("example-co"), "watching")
        (body,) = self.store.posts
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "forge_run_unreadable"}])
        (other,) = body["other"]
        self.assertEqual((other["id"], other["name"], other["workflow"]), (7, "w" * 120, long_file), "a name within the store's line, the file whole")

    def test_an_unreadable_run_of_the_pull_request_hides_its_others(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        runs["workflow_runs"].insert(0, {"id": 12, "prettyref": f"#{PULL}", "status": "running", "created": ""})
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "forge_run_unreadable"}], "the head's runs, and that not all are read")
        # A pull request no screen follows: its head is not asked, so an unreadable run of it hides its others.
        self.store.wanted, self.store.posts = [], []
        rows = runs["workflow_runs"]
        rows[1:] = [dict(r, status="running", stopped="1970-01-01T00:00:00Z") if r.get("prettyref") == f"#{PULL}" else r for r in rows[1:]]
        self.now[0] += checkswatch.PASS_SECONDS
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["prs"], [])

    def test_a_branch_named_like_a_pull_request_is_none(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        push = dict(next(r for r in runs["workflow_runs"] if r["prettyref"] == f"#{PULL}"), id=12, index_in_repo=9, commit_sha="b" * 40, status="running",
                    event="push", trigger_event="push", html_url=f"{FORGE_WEB}/example-org/app/actions/runs/9")
        runs["workflow_runs"].insert(0, push)
        self.assertIsNone(checkswatch._forge_run(push, "example-org/app"), "a branch the store can't name: unreadable, said so")
        self.watch.check("example-co")
        (body,) = self.store.posts
        (pr,) = body["prs"]
        self.assertEqual((pr["head_sha"], [r["id"] for r in pr["runs"]]), ("5765fa8573151bed20f0585be05b3d2679a57d4a", [9]), "the pull request's own, still")
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "forge_run_unreadable"}])

    def test_a_repository_the_tick_named_and_the_app_does_not_hold(self):
        self.homes = FakeHomes({"app": "forge", "vault": "github"})
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["unread"], [{"repo": "example-org/vault", "why": "not_installed"}])

    def test_a_github_repository_with_no_list_of_runs_says_so(self):
        self.homes = FakeHomes({"app": "github"})
        self.store.wanted = []
        self.github.fail["/repos/example-org/app/actions/runs?status=queued"] = (404, {}, b'{"message":"Not Found"}')
        self.assertEqual(self.watch.check("example-co"), "watching")
        (body,) = self.store.posts
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "github_missing"}])

    def test_a_wanted_pull_request_github_gives_no_runs_for(self):
        self.homes = FakeHomes({"app": "github"})
        self.store.wanted = [{"repo": "example-org/app", "number": 7, "session_id": "ses_" + "a" * 26}]
        self.github.fail[f"/repos/example-org/app/actions/runs?head_sha={SHA}"] = (404, {}, b'{"message":"Not Found"}')
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["unread"], [{"repo": "example-org/app", "why": "github_missing"}])
        self.store.posts.clear()
        self.github.fail = {"/repos/example-org/app/pulls/7": (404, {}, b'{"message":"Not Found"}')}
        self.now[0] += checkswatch.PASS_SECONDS
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["unread"], [{"repo": "example-org/app", "why": "github_missing"}])

    def test_the_ticks_repositories_first_when_too_many_are_unread(self):
        names = {f"r{n:03d}": None for n in range(checkswatch.MAX_UNREAD)}
        self.homes = FakeHomes(dict(names, app="forge", aaa=None))      # aaa: a wanted pull request's, not the tick's
        self.homes.snapshot = lambda now: {"example-co": {"owner": "example-org", "homes": dict(names, app="forge"), "at": now, "run": 1, "moved": []}}
        self.store.wanted = [{"repo": "example-org/aaa", "number": 3, "session_id": "ses_" + "c" * 26}]
        self.watch.check("example-co")
        unread = self.store.posts[0]["unread"]
        self.assertEqual(len(unread), checkswatch.MAX_UNREAD)
        self.assertEqual({u["why"] for u in unread}, {"home_unknown"})
        self.assertNotIn("example-org/aaa", [u["repo"] for u in unread], "the tick's own named first")

    def test_a_business_whose_tick_never_said_is_on_github_as_before(self):
        self.homes = FakeHomes({"app": "forge"}, told=False)
        self.store.wanted = [{"repo": "example-org/app", "number": 7, "session_id": "ses_" + "a" * 26}]
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual(set(body), {"schema", "read_at", "prs", "other"})
        self.assertEqual([r["id"] for r in body["prs"][0]["runs"]], [11])
        self.assertFalse(self.forge.calls)

    def test_another_owners_repository_stays_on_github(self):
        self.assertEqual(self.watch.home("example-co", "someone-else/app", FNOW), "github")
        self.assertEqual(self.watch.home("example-co", "example-org/app", FNOW), "forge")

    def test_one_forge_address_a_business(self):
        self.homes = FakeHomes({"app": "forge", "site": "forge"})
        self.forge.repos["example-org/site"] = (json.loads(json.dumps(recorded("runs", "example-org/site")).replace(FORGE_WEB, "https://other.example.test")),
                                                recorded("tasks", "example-org/site"))
        self.forge.webs["example-org/site"] = "https://other.example.test"     # the site names itself there too: its runs are its own, of another forge
        self.store.wanted.append({"repo": "example-org/site", "number": 4, "session_id": "ses_" + "d" * 26})   # one the forge doesn't give
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual(body["forge"], FORGE_WEB)
        self.assertEqual(body["unread"], [{"repo": "example-org/site", "why": "forge_link_elsewhere"}])
        self.assertEqual({o["repo"] for o in body["other"]}, {"example-org/app"})

    def test_the_forges_address_is_the_one_it_names_itself_by(self):
        """Every run of the first repository linking elsewhere: not shown, whatever came first."""
        self.homes = FakeHomes({"app": "forge", "site": "forge"})
        self.forge.repos["example-org/site"] = (recorded("runs", "example-org/site"), recorded("tasks", "example-org/site"))
        runs, _tasks = self.forge.repos["example-org/app"]
        for run in runs["workflow_runs"]:
            run["html_url"] = run["html_url"].replace(FORGE_WEB, "https://aaa.example.test")
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual(body["forge"], FORGE_WEB)
        self.assertEqual(body["unread"], [{"repo": "example-org/app", "why": "forge_link_elsewhere"}])
        self.assertEqual({o["repo"] for o in body["other"]}, {"example-org/site"})

    def test_a_link_elsewhere_is_the_word_said(self):
        runs, tasks = self.forge.repos["example-org/app"]
        runs["workflow_runs"][0]["html_url"] = runs["workflow_runs"][0]["html_url"].replace(FORGE_WEB, "https://aaa.example.test")
        tasks["workflow_runs"].insert(0, "task")
        self.forge.pulls = {}
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["unread"], [{"repo": "example-org/app", "why": "forge_link_elsewhere"}])

    def test_a_link_elsewhere_outranks_a_failed_read(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        runs["workflow_runs"][0]["html_url"] = runs["workflow_runs"][0]["html_url"].replace(FORGE_WEB, "https://aaa.example.test")
        real = self.forge.__call__
        self.forge.__class__ = type("TasksFail", (FakeForge,), {"__call__": lambda me, url, headers, timeout: (500, "", b"{}") if "/actions/tasks" in url
                                                                 else real(url, headers, timeout)})
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["unread"], [{"repo": "example-org/app", "why": "forge_link_elsewhere"}])

    def test_a_link_to_another_run_is_none_of_this_ones(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        run = next(r for r in runs["workflow_runs"] if r["index_in_repo"] == 4)
        self.assertIsNotNone(checkswatch._forge_run(run, "example-org/app"))
        self.assertIsNone(checkswatch._forge_run(dict(run, html_url=run["html_url"].replace("/runs/4", "/runs/5")), "example-org/app"))

    def test_times_with_an_offset_are_utc(self):
        self.assertEqual(checkswatch._forge_time("2026-12-22T01:41:24-08:00"), "2026-12-22T09:41:24Z")
        self.assertEqual(checkswatch._forge_time("9999-12-31T23:59:59.999999Z"), "9999-12-31T23:59:59Z", "never rounded into another year")
        self.assertEqual(checkswatch._forge_time("2026-12-22T09:41:24.123456789Z"[:26] + "Z"), "2026-12-22T09:41:24Z")
        for bad in ("1970-01-01T00:00:00Z", "2026-12-22T09:41:24", "soon", None, "2026-13-22T09:41:24Z", "0001-01-01T00:00:00+01:00",
                    "2026-12-22T09:41:24+00:60", "2026-12-22T09:41:24+15:00"):
            with self.subTest(bad=bad):
                self.assertIsNone(checkswatch._forge_time(bad))

    def test_a_repository_the_tick_said_moved_and_then_left_out(self):
        self.homes = FakeHomes({"app": "forge"})
        self.homes.snapshot = lambda now: {"example-co": {"owner": "example-org", "homes": None, "at": now, "run": 2, "moved": ["vault"]}}
        self.homes.home_of = lambda business, repo, now: None
        self.store.wanted = []
        self.watch.check("example-co")
        self.assertIn({"repo": "example-org/vault", "why": "home_unknown"}, self.store.posts[0]["unread"])

    def test_a_home_is_one_answer_all_through_a_pass(self):
        self.homes = FakeHomes({"app": "forge"})
        moves = iter(["forge", "github", "github"])
        real = self.homes.home_of
        self.homes.home_of = lambda business, repo, now: next(moves, "github") if repo.endswith("/app") else real(business, repo, now)
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertFalse([c for c in self.github.calls if c[1].startswith("/repos/example-org/app/actions/")], "moved mid-pass: not read on GitHub too")
        self.assertEqual({o["repo"] for o in body["other"]}, {"example-org/app"})

    def test_a_run_that_links_elsewhere_is_left_out(self):
        runs, _tasks = self.forge.repos["example-org/app"]
        for run, link in zip([r for r in runs["workflow_runs"] if r["index_in_repo"] == 4], [f"{FORGE_WEB}/example-org/other/actions/runs/4"]):
            run["html_url"] = link
        for bad in ("http://forge.example.test/example-org/app/actions/runs/4", f"{FORGE_WEB}/example-org/app/actions/runs/4/../../x"):
            with self.subTest(bad=bad):
                self.assertIsNone(checkswatch._forge_run(dict(runs["workflow_runs"][0], html_url=bad), "example-org/app"))
        self.watch.check("example-co")
        self.assertEqual(self.store.posts[0]["other"], [], "the running run named another repository: not this one's")


class WorkingCopy(unittest.TestCase):
    """A repository whose home is the forge is tested in its working copy (`example-org-work/app`) before a change
    lands: those runs are shown as the repository's own, each with the pull request its branch is open as, or none."""

    setUp, tearDown = ForgeHome.setUp, ForgeHome.tearDown
    WORK, ISSUE_SHA = "example-org-work/app", "453f042d8e628e9b3f4e2ddf1fa5cb774cf90896"

    def work(self, status="running", updated=None, **pulls):
        """The working copy with the recording's runs, its `agent/issue-9` push (id 11) `status`, all ended at `updated`
        when given; `pulls`: what is open in the home."""
        runs = recorded("runs", self.WORK)
        for run in runs["workflow_runs"]:
            run["updated"] = updated or run["updated"]
            if run["id"] == 11:
                run["status"] = status
            elif run["status"] == "running":
                run["status"] = "success"            # its own `main` run: the home's main is what is shown running
        self.forge.repos[self.WORK] = (runs, recorded("tasks", self.WORK))
        self.forge.open_pulls["example-org/app"] = pulls.get("open", [])

    def pull(self, number, ref="agent/issue-9", sha=ISSUE_SHA, origin=WORK):
        return {"number": number, "head": {"ref": ref, "sha": sha, "repo": {"full_name": origin}}, "base": {"ref": "main"}}

    def again(self):
        """The next pass."""
        self.store.posts.clear()
        self.forge.calls.clear()
        self.now[0] += checkswatch.PASS_SECONDS

    def forge_runs(self):
        (body,) = self.store.posts
        return {run["id"]: (pr["repo"], pr["number"], run) for pr in body["prs"] for run in pr["runs"]} | \
               {run["id"]: (run["repo"], None, run) for run in body.get("other", [])}, body

    def test_a_change_tested_there_shows_under_its_pull_request(self):
        self.work(open=[self.pull(PULL + 1)])
        self.assertEqual(self.watch.check("example-co"), "watching")
        runs, body = self.forge_runs()
        repo, number, run = runs[11]
        self.assertEqual((repo, number, run["branch"], run["status"], run["url"]),
                         ("example-org/app", PULL + 1, "agent/issue-9", "in_progress", f"{FORGE_WEB}/{self.WORK}/actions/runs/8"))
        self.assertEqual([j["name"] for j in run["jobs"]], ["only"], "its jobs, from the working copy's tasks")
        self.assertEqual({7, 9}, set(runs) - {11}, "the home's own runs as before")
        self.assertNotIn("unread", body)
        self.assertNotIn(self.WORK, [pr["repo"] for pr in body["prs"]] + [r["repo"] for r in body.get("other", [])], "one repository, its own name")

    def test_no_pull_request_or_two_of_one_branch_is_none(self):
        for pulls in ([], [self.pull(PULL + 1), self.pull(PULL + 2)], [self.pull(PULL + 1, origin="someone/app")], [self.pull(PULL + 1, ref="agent/issue-8")]):
            self.again()
            self.work(open=pulls)
            self.watch.check("example-co")
            repo, number, run = self.forge_runs()[0][11]
            self.assertEqual((repo, number, run["branch"]), ("example-org/app", None, "agent/issue-9"), pulls)

    def test_an_older_push_of_a_change_is_not_its_heads(self):
        self.work(open=[self.pull(PULL + 1, sha="c" * 40)])
        self.watch.check("example-co")
        self.assertNotIn(11, self.forge_runs()[0])

    def test_one_that_ended_shows_only_for_a_wanted_pull_request(self):
        self.work(status="failure", open=[self.pull(PULL + 1)])
        self.watch.check("example-co")
        self.assertNotIn(11, self.forge_runs()[0], "not wanted: an ended run is not shown")
        self.again()
        self.store.wanted.append({"repo": "example-org/app", "number": PULL + 1, "session_id": "ses_" + "b" * 26})
        self.watch.check("example-co")
        repo, number, run = self.forge_runs()[0][11]
        self.assertEqual((number, run["conclusion"]), (PULL + 1, "failure"))
        self.again()
        self.now[0] = FNOW + checkswatch.RECENT_SECONDS + 300
        self.watch.check("example-co")
        self.assertNotIn(11, self.forge_runs()[0], "long over")

    def test_nothing_going_on_there_is_one_call(self):
        self.work(status="success", updated="2026-12-21T09:41:27Z")
        self.watch.check("example-co")
        asked = [c[0].split("/api/v1/", 1)[1].split("?")[0] for c in self.forge.calls]
        self.assertEqual([a for a in asked if "example-org-work" in a or "pulls?" in a or a.endswith("/pulls")], [f"repos/{self.WORK}/actions/runs"])
        self.assertEqual(self.logs[-1]["forge_calls"], len(self.forge.calls), "said in the pass's line")

    def test_a_working_copy_not_shown_is_said_by_name_and_the_home_still_shown(self):
        for status, word in ((404, "forge_missing"), (403, "forge_refused")):
            self.again()
            self.forge.refuse = {f"repos/{self.WORK}/": status}
            self.watch.check("example-co")
            runs, body = self.forge_runs()
            self.assertEqual(body["unread"], [{"repo": self.WORK, "why": word}])
            self.assertEqual({7, 9}, set(runs), "the home's runs are shown all the same")

    def test_the_open_list_not_read_is_said_and_its_runs_not_shown(self):
        self.work(open=[self.pull(PULL + 1)])
        self.forge.refuse = {"repos/example-org/app/pulls?state=open": 500}
        self.watch.check("example-co")
        runs, body = self.forge_runs()
        self.assertEqual(body["unread"], [{"repo": self.WORK, "why": "forge_failed"}])
        self.assertEqual({7, 9}, set(runs))

    def test_the_forge_going_away_midway_shows_nothing_of_it(self):
        self.work(open=[self.pull(PULL + 1)])
        self.forge.away_at = f"repos/{self.WORK}/actions/tasks"
        self.watch.check("example-co")
        (body,) = self.store.posts
        self.assertEqual((body["prs"], body.get("other", []), body["unread"]), ([], [], [{"repo": "example-org/app", "why": "forge_away"}]))

    def test_calls_a_pass(self):
        """Two repositories at home on the forge, then seven: three calls each with nothing going on in a working copy
        and none wanted; a change running in each working copy adds two (its open list and its tasks)."""
        for count in (2, 7):
            names = [f"app{n}" for n in range(count)]
            self.homes.homes = {name: "forge" for name in names}
            self.forge.repos = {f"example-org/{name}": ({"workflow_runs": [], "total_count": 0},) * 2 for name in names}
            self.store.wanted = []
            self.again()
            self.watch.check("example-co")
            self.assertEqual(len(self.forge.calls), 3 * count, count)
            for name in names:
                runs = recorded("runs", f"example-org-work/{name}")
                runs["workflow_runs"] = [dict(runs["workflow_runs"][0], status="running")]
                self.forge.repos[f"example-org-work/{name}"] = (runs, recorded("tasks", f"example-org-work/{name}"))
                self.forge.open_pulls[f"example-org/{name}"] = [self.pull(PULL + 1, origin=f"example-org-work/{name}")]
            self.again()
            self.watch.check("example-co")
            self.assertEqual(len(self.forge.calls), 5 * count, count)


class WithTheTicksWord(unittest.TestCase):
    """The same, with homes.py's own Homes as the broker keeps it from the tick's `POST /v1/homes`."""

    def test_what_the_tick_said_is_where_it_reads(self):
        import homes  # beside checkswatch.py
        kept = homes.Homes({"example-co": "example-org"})
        forge, store = FakeForge(), FakeStore()
        store.wanted = [{"repo": "example-org/app", "number": PULL, "session_id": "ses_" + "a" * 26}]
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "forge", "example-co"))
            for name, value in (("username", "engine"), ("password", "p" * 24)):
                with open(os.path.join(root, "forge", "example-co", name), "w") as handle:
                    handle.write(value)
            watch = checkswatch.ChecksWatch(["example-co"], os.path.join(root, "apps"), store, log=lambda **f: None, send=FakeGitHub(),
                                            clock=lambda: FNOW, jwt=lambda app_id, key, now: "jwt.of.app", homes=lambda: kept,
                                            owners={"example-co": "example-org"},
                                            forge=checkswatch.ForgeRuns({"example-co": FORGE_API}, os.path.join(root, "forge"), http=forge))
            self.assertEqual(watch.forge_repos("example-co", FNOW), [], "nothing said yet: GitHub, as before")
            self.assertEqual(watch.check("example-co"), "no_app")
            kept.replace("example-co", {"app": "forge", "site": "github"}, 1, FNOW - 60)
            self.assertEqual(watch.forge_repos("example-co", FNOW), ["example-org/app"])
            watch.keep["example-co"] = checkswatch.Keep()
            self.assertEqual(watch.check("example-co"), "watching", "read on the forge with no GitHub App at all")
            self.assertEqual([o["id"] for o in store.posts[-1]["other"]], [7])
            # The tick's word grown old: not known any more, and said so, for every repository it named.
            self.assertEqual(watch.forge_repos("example-co", FNOW + homes.MAX_AGE_SECONDS), [])
            self.assertIsNone(watch.home("example-co", "example-org/app", FNOW + homes.MAX_AGE_SECONDS))
            later = [FNOW + homes.MAX_AGE_SECONDS]
            watch.clock = lambda: later[0]
            self.assertEqual(watch.check("example-co"), "quiet")
            self.assertEqual(store.posts[-1]["unread"], [{"repo": "example-org/app", "why": "home_unknown"}, {"repo": "example-org/site", "why": "home_unknown"}])
            self.assertEqual((store.posts[-1]["prs"], store.posts[-1]["other"]), ([], []), "the old runs are not left on the screen")

    def test_the_ticks_current_word_before_an_old_move(self):
        import homes  # beside checkswatch.py
        kept = homes.Homes({"example-co": "example-org"})
        kept.replace("example-co", {"aaa": "forge"}, 1, FNOW - 120)
        kept.replace("example-co", {f"z{n:03d}": "github" for n in range(checkswatch.MAX_UNREAD)}, 2, FNOW - 60)
        store = FakeStore()
        store.wanted = []
        with tempfile.TemporaryDirectory() as root:
            watch = checkswatch.ChecksWatch(["example-co"], os.path.join(root, "apps"), store, log=lambda **f: None, send=FakeGitHub(), clock=lambda: FNOW,
                                            homes=lambda: kept, owners={"example-co": "example-org"})
            watch.check("example-co")
        repos = [u["repo"] for u in store.posts[-1]["unread"]]
        self.assertEqual(len(repos), checkswatch.MAX_UNREAD)
        self.assertIn(f"example-org/z{checkswatch.MAX_UNREAD - 1:03d}", repos)
        self.assertNotIn("example-org/aaa", repos)

    def test_a_cold_start_without_the_app_names_githubs_repositories(self):
        import homes  # beside checkswatch.py
        kept = homes.Homes({"example-co": "example-org"})
        kept.replace("example-co", {"app": "github", "site": "github"}, 1, FNOW - 60)
        store = FakeStore()
        with tempfile.TemporaryDirectory() as root:
            watch = checkswatch.ChecksWatch(["example-co"], os.path.join(root, "apps"), store, log=lambda **f: None, send=FakeGitHub(), clock=lambda: FNOW,
                                            homes=lambda: kept, owners={"example-co": "example-org"})
            self.assertEqual(watch.check("example-co"), "quiet")
        self.assertEqual(store.posts[-1]["unread"], [{"repo": "example-org/app", "why": "no_app"}, {"repo": "example-org/site", "why": "no_app"}])


class OnByDefault(unittest.TestCase):
    def test_checks_watch_false_turns_it_off(self):
        config = relay.parse_events_config(json.dumps({"businesses": {"a": {"sources": []}, "b": {"sources": [], "checks_watch": False}}}), {"a", "b"})
        self.assertEqual(config.unwatched, ("b",))

        class Settings:
            businesses = [type("B", (), {"name": "a"}), type("B", (), {"name": "b"})]
        self.assertEqual(checkswatch.businesses_of(Settings, config), ["a"])
        with self.assertRaises(relay.EventsConfigError):
            relay.parse_events_config(json.dumps({"businesses": {"a": {"sources": [], "checks_watch": "no"}}}), {"a"})


if __name__ == "__main__":
    unittest.main()
