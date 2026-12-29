"""The checks and runs of a repository on the lab forge
(agentlib/forgechecks.py): the same meaning as GitHub's, on what a real
Forgejo and its runner answered (tests/forge_checks_proof.py keeps it), and
never a guess."""
import base64
import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import planner  # noqa: E402
from agentlib.forgechecks import UNREAD, ForgeChecks  # noqa: E402, UNREAD
from agentlib.forgeread import ForgeError  # noqa: E402
from test_forge_read import Asked, Recorded  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "forge-checks-15.0.13.json")
SHA, AT = "a" * 40, "2026-12-22T07:00:00Z"
GITHUB = ".github/workflows"


def client(ask, **more):
    return ForgeChecks(ask, "acme", first=1, people={1: "nick"}, logs=lambda owner, repo, task, most: {"state": "log", "text": f"{repo} {task} {most}", "cut": False}, **more)


def meaning(t: unittest.TestCase, forge, n: dict) -> None:
    """What each read says of the story the proof tells the forge: `red` has a workflow with a failed job, `green`
    only good ones, `pull` is of a pull request from the fork."""
    red, green = n["red"], n["green"]
    said = {c["name"]: (c["status"], c["conclusion"]) for c in forge.check_runs("acme", "app", red)}
    t.assertEqual(said, {"CI / good (push)": ("completed", "success"), "CI / Bad one (push)": ("completed", "failure"), "CI / after (push)": ("completed", "skipped"),
                         "CI / off (push)": ("completed", "skipped"), "CI / many (1) (push)": ("completed", "success"), "CI / many (2) (push)": ("completed", "success"),
                         "/ only (push)": ("completed", "success"), "Slow / wait (push)": ("in_progress", None), "Slow / never (push)": ("queued", None)})
    t.assertTrue(all(c["started_at"] and c["completed_at"] for c in forge.check_runs("acme", "app", red) if c["conclusion"] in ("success", "failure")))
    # What a job wrote with its own token passes nothing: neither of its own run, nor of another's.
    lied = {c["name"]: (c["status"], c["conclusion"]) for c in forge.check_runs("acme", "other", n["lied"])}
    t.assertEqual(lied, {"Lies / bad (push)": ("completed", "failure"), "Lies / never (push)": ("completed", "failure"), "Lies / liar (push)": ("completed", "success"),
                         "Lies / off (push)": ("completed", "skipped"), "/ only (push)": ("completed", "success")})
    t.assertEqual(forge.statuses("acme", "other", n["lied"]), [])
    # A job that ran nothing has not passed, though its run succeeded and a job says so; one the branch requires fails the commit.
    quiet = forge.check_runs("acme", "other", n["quiet"])
    t.assertEqual({c["name"]: c["conclusion"] for c in quiet}, {"Quiet / off (push)": "skipped", "Quiet / behind (push)": "skipped", "Quiet / gone (push)": "skipped",
                                                               "Quiet / liar (push)": "success", "/ only (push)": "success"})
    t.assertEqual(forge.skipped_required("acme", "other", "quiet", quiet), ["Quiet / behind (push)", "Quiet / off (push)"])
    t.assertEqual(planner.commit_state(forge, "acme", "other", n["quiet"], "main"), ("success", [], []))
    t.assertEqual(planner.commit_state(forge, "acme", "other", n["quiet"], "quiet"), ("failure", [f"Quiet / {job} (push) ({planner.RAN_NOTHING})" for job in ("behind", "off")], []))
    # What others say of the commit is a status, also one that copies a workflow's name and link.
    t.assertEqual([(s["context"], s["state"], s["creator"]["login"]) for s in forge.statuses("acme", "app", red)],
                  [("lab / deployed", "success", "nick"), ("CI / Bad one (push)", "success", "writer@forge")])
    t.assertEqual([s["state"] for s in forge.commit_statuses("acme", "app", red)], ["success", "success", "pending"])
    t.assertEqual(forge.required_checks("acme", "app", "main"), {"CI / good (push)", "lab / deployed"})
    t.assertEqual(forge.required_checks("acme", "app", "agent/issue-9"), set())
    with t.assertRaises(ForgeError):
        forge.required_checks("acme", "app", "by-pattern")
    # The runs of a commit, and the engine's own reading of it all.
    runs = {r["workflow_id"]: r for r in forge.runs_for_sha("acme", "app", red)}
    t.assertEqual({k: (r["status"], r["conclusion"], r["event"], r["head_branch"], r["path"]) for k, r in runs.items()},
                  {"ci.yml": ("completed", "failure", "push", "main", f"{GITHUB}/ci.yml"), "ok.yml": ("completed", "success", "push", "main", f"{GITHUB}/ok.yml"),
                   "slow.yml": ("in_progress", None, "push", "main", f"{GITHUB}/slow.yml")})
    t.assertNotEqual(runs["ci.yml"]["id"], runs["ci.yml"]["run_number"])
    t.assertEqual({c["check_suite"]["id"] for c in forge.check_runs("acme", "app", red) if c["name"].startswith("CI /")}, {runs["ci.yml"]["check_suite_id"]})
    t.assertNotIn("run_attempt", runs["ci.yml"], "a list doesn't know it, and doesn't say 1")
    t.assertEqual(planner.commit_state(forge, "acme", "app", green, "main"), ("success", [], []))
    state, failed, pending = planner.commit_state(forge, "acme", "app", red, "main")
    t.assertEqual((state, failed), ("pending", ["CI / Bad one (push)", "workflow ci.yml"]))
    t.assertEqual(pending, ["Slow / never (push)", "Slow / wait (push)", "workflow slow.yml"])
    # Of a pull request: its branch, not its number.
    (pull,) = [r for r in forge.runs_for_sha("acme", "app", n["pull"]) if r["event"] == "pull_request"]
    t.assertEqual((pull["head_branch"], pull["pull_requests"]), ("agent/issue-9", [{"number": n["number"]}]))
    # One run: run twice, so on its second attempt.
    again = forge.workflow_run("acme", "app", runs["ci.yml"]["id"])
    t.assertEqual((again["run_attempt"], again["head_sha"], again["conclusion"]), (2, red, "failure"))
    jobs = {j["name"]: (j["status"], j["conclusion"], j["run_attempt"]) for j in forge.run_jobs("acme", "app", runs["ci.yml"]["id"])}
    t.assertEqual(jobs, {"good": ("completed", "success", 2), "Bad one": ("completed", "failure", 2), "off": ("completed", "skipped", 2), "after": ("completed", "skipped", 1),
                         "many (1)": ("completed", "success", 2), "many (2)": ("completed", "success", 2)})
    # A failed check's log goes by its task: the second time's, of the job of that name.
    bad = next(c for c in forge.check_runs("acme", "app", red) if c["name"] == "CI / Bad one (push)")
    task = next(j["id"] for j in forge.run_jobs("acme", "app", runs["ci.yml"]["id"]) if j["name"] == "Bad one")
    t.assertEqual(forge.job_log_tail("acme", "app", bad["id"], 100), f"app {task} 100")
    t.assertEqual(forge.job_log_tail("acme", "app", task, 100), f"app {task} 100")
    t.assertEqual({j["name"]: j["status"] for j in forge.run_jobs("acme", "app", runs["slow.yml"]["id"])}, {"wait": "in_progress", "never": "queued"})
    # Lists by workflow, time and branch.
    ok = forge.workflow_runs("acme", "app", workflow="ok.yml")
    t.assertEqual([r["conclusion"] for r in ok if r["event"] == "workflow_dispatch"], ["success"])
    t.assertEqual(ok, sorted(ok, key=lambda r: -r["id"]))
    t.assertEqual(forge.workflow_runs("acme", "app", created=">=2040-01-01T00:00:00Z"), [])
    t.assertEqual(len(forge.workflow_runs("acme", "app", created=">=2020-01-01T00:00:00Z")), len(forge.workflow_runs("acme", "app")))
    t.assertEqual(forge.workflow_runs_since("acme", "app", "ok.yml", "2020-01-01T00:00:00Z"), (ok, True))
    t.assertEqual([(r["name"], r["status"]) for r in forge.unfinished_runs("acme", "app", "slow.yml")], [("slow.yml", "in_progress")])
    t.assertEqual(forge.unfinished_runs("acme", "app", "ok.yml"), [])
    t.assertEqual({r["head_branch"] for r in forge.branch_runs("acme", "app", "main")}, {"main"})
    t.assertEqual(forge.branch_runs("acme", "app", "nowhere"), [])
    t.assertEqual(sorted(forge.workflow_paths("acme", "app", red)), [f"{GITHUB}/{name}.yml" for name in ("ci", "ok", "slow")])


class Meaning(unittest.TestCase):
    maxDiff = None

    def test_every_read_means_what_github_means(self):
        with open(FIXTURE, encoding="utf-8") as handle:
            kept = json.load(handle)
        meaning(self, client(Recorded(kept["asks"])), kept["numbers"])


HOME = {"full_name": "acme/app", "default_branch": "main"}
STATUSES, RUNS, TASKS = f"repos/acme/app/commits/{SHA}/statuses", "repos/acme/app/actions/runs", "repos/acme/app/actions/tasks"
FOLDER = {"repos/acme/app": (200, HOME), "repos/acme/app/branches/main": (200, {"name": "main", "commit": {"id": SHA}}),
          "repos/acme/app/contents/.forgejo/workflows": (200, [{"type": "file", "path": ".forgejo/workflows/ci.yml", "sha": "f4c5f7e0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6"}])}


def named(text="name: CI\n"):
    """The workflow's file, as the forge gives one, and its folder."""
    sha = hashlib.sha1(b"blob %d\0" % len(text) + text.encode()).hexdigest()
    there = ".forgejo/workflows/ci.yml"
    return {**FOLDER, "repos/acme/app/contents/.forgejo/workflows": (200, [{"type": "file", "path": there, "sha": sha}]),
            f"repos/acme/app/contents/{there}": (200, {"type": "file", "path": there, "sha": sha, "size": len(text), "encoding": "base64", "content": base64.b64encode(text.encode()).decode(),
                                                         "url": f"http://forge/api/v1/repos/acme/app/contents/{there}?ref={SHA}"})}


def made(*rows):
    rows = [{"id": n, "name": name, "run_number": number[0] if number else 1, "status": state, "created_at": AT, "updated_at": AT, "run_started_at": AT} for n, name, state, *number in rows]
    return {TASKS: (200, {"workflow_runs": rows[::-1], "total_count": len(rows)})}


def status(number, context="CI / x (push)", state="success", said="Successful in 1s", run=1, **more):
    return {"id": number, "context": context, "status": state, "description": said, "target_url": f"/acme/app/actions/runs/{run}/jobs/0", "creator": None,
            "created_at": AT, "updated_at": AT, **more}


def run(number, **more):
    return {"id": number + 100, "index_in_repo": number, "workflow_id": "ci.yml", "prettyref": "main", "commit_sha": SHA, "status": "success", "event": "push",
            "trigger_event": "push", "need_approval": False, "title": "t", "created": AT, "started": AT, "updated": AT, "stopped": "1970-01-01T00:00:00Z",
            "trigger_user": {"login": "x", "id": 9}, "html_url": "http://f", **more}


LOG = """2026-12-22T11:32:33.8877291Z Runner 6361 (version:v13.3.0) received task 3 of job flow, triggered by event: push
2026-12-22T11:32:33.8971885Z ⭐ Run Main Set up
2026-12-22T11:32:33.9042182Z ready
2026-12-22T11:32:33.9087183Z ::error::It broke
2026-12-22T11:32:33.9134195Z ⚙️ [runner]: RUN exit status 1
2026-12-22T11:32:33.9149233Z 🏁  Job failed
2026-12-22T11:32:33.9258049Z Job 'flow' failed
"""


class WhatAJobSaid(unittest.TestCase):
    """LOG is a runner 13.3.0's own, of a job whose second step failed: it never writes that one's name."""

    def said(self, text=LOG, **more):
        return ForgeChecks(None, "acme", first=1, logs=lambda *_a: {"state": "log", "text": text, "cut": False, **more}).job_said("acme", "app", 3)

    def test_its_errors_and_no_step_when_the_log_names_only_the_first(self):
        self.assertEqual(self.said(), {"step": "", "text": LOG, "notes": [{"annotation_level": "failure", "message": "It broke", "title": ""}]})
        self.assertEqual(self.said(LOG.replace("ready", "⭐ Run Main Tests"))["step"], "Tests")

    def test_a_log_cut_short_or_away_is_an_error(self):
        no_end = LOG[:LOG.index("::error::It broke")].rsplit("\n", 1)[0] + "\n"
        for text, more in ((LOG, {"cut": True}), (no_end, {}), ("no runner's log\n", {}), (LOG, {"state": "missing"})):
            with self.assertRaises(ForgeError):
                self.said(text, **more)


class Lists(unittest.TestCase):
    """The reads that the shift doctor's addresses turn into (agentlib/homeaddress.py)."""

    def test_the_newest_runs_and_whether_that_is_all(self):
        rows = [run(n) for n in (3, 2, 1)]
        forge = client(Asked({**FOLDER, RUNS: (200, {"total_count": 3, "workflow_runs": rows}, 3)}))
        found, whole = forge.runs_list("acme", "app", per_page=2)
        self.assertEqual(([r["run_number"] for r in found], whole), ([3, 2], False))
        found, whole = forge.runs_list("acme", "app", per_page=5)
        self.assertEqual(([r["run_number"] for r in found], whole), ([3, 2, 1], True))

    def test_a_forks_run_is_not_the_repositorys_own(self):
        rows = [run(2, is_fork_pull_request=False), run(1, is_fork_pull_request=True), run(3)]
        forge = client(Asked({**FOLDER, RUNS: (200, {"total_count": 3, "workflow_runs": rows}, 3)}))
        self.assertEqual({r["run_number"]: (r["head_repository"] or {}).get("full_name") for r in forge.runs_list("acme", "app")[0]}, {2: "acme/app", 1: None, 3: None})

    def test_a_blob_is_what_its_name_says_or_an_error(self):
        data = b"\x00picture"
        sha = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
        path, answer = f"repos/acme/app/git/blobs/{sha}", {"sha": sha, "size": len(data), "encoding": "base64", "content": base64.b64encode(data).decode()}
        self.assertEqual(client(Asked({"repos/acme/app": (200, HOME), path: (200, answer)})).blob("acme", "app", sha), answer)
        for more in ({"content": base64.b64encode(b"\x00another").decode()}, {"content": None}):
            with self.assertRaises(ForgeError):
                client(Asked({"repos/acme/app": (200, HOME), path: (200, {**answer, **more})})).blob("acme", "app", sha)

    def test_every_attempt_of_a_jobs_run_cannot_be_told(self):
        with self.assertRaises(ForgeError):
            client(Asked({})).jobs_list("acme", "app", 5, filter="all")


class NeverAGuess(unittest.TestCase):
    def checks(self, *rows, runs=None, jobs=(), text="name: CI\n"):
        """`rows`: the commit's statuses. `runs`: its runs, one that succeeded unless said otherwise. `jobs`: what their tasks did."""
        runs = [run(1)] if runs is None else runs
        return client(Asked({**named(text), STATUSES: (200, list(rows), len(rows)), RUNS: (200, {"workflow_runs": runs, "total_count": len(runs)}), **made(*jobs)}))

    def test_the_latest_word_counts_whatever_order_they_come_in(self):
        forge = self.checks(status(9, state="failure", said="Failing after 1s"), status(8, state="pending", said="Has started running"), jobs=[(1, "x", "failure")], runs=[run(1, status="failure")])
        self.assertEqual([(c["conclusion"], c["id"]) for c in forge.check_runs("acme", "app", SHA)], [("failure", -10_000)])
        for other in (9, -9, 0, None):
            with self.assertRaises(ForgeError):
                ForgeChecks(None, "acme", first=1).job_log_tail("acme", "app", other, 10)

    def test_only_a_workflows_own_word_is_a_check(self):
        for more in ({"creator": {"login": "writer", "id": 3}}, {"target_url": "https://elsewhere/acme/app/actions/runs/1/jobs/0"}, {"target_url": "/acme/other/actions/runs/1/jobs/0"},
                     {"target_url": ""}, {"target_url": None}):
            forge = self.checks(status(1, **more))
            self.assertEqual((forge.check_runs("acme", "app", SHA), len(forge.statuses("acme", "app", SHA))), ([], 1 if more.get("creator") else 0), more)

    def said(self, forge):
        return {c["name"]: (c["status"], c["conclusion"]) for c in forge.check_runs("acme", "app", SHA)}

    def test_the_engines_own_word_is_told_from_every_others(self):
        """The account broker says as `forge-engine` what the lab runs (shipping.py `lab_wrote`): by that account's own login, whatever name the business gave it."""
        for maker, by_engine in (({"login": "forge-engine", "id": 3}, True), ({"login": "writer", "id": 3}, False), ({"login": "forge-engine2", "id": 4}, False)):
            forge = self.checks(status(1, context="lab/running/lead", creator=maker), status(2, context="lab/running/lead", state="failure"))
            self.assertEqual([s["by_engine"] for s in forge.commit_statuses("acme", "app", SHA)], [by_engine], maker)

    def test_a_word_no_run_bears_out_is_nobodys(self):
        """Any job can write a status with its own token, of any name and on any commit; it has no maker, as a workflow's own."""
        for name, more, runs in (("another commit's run", {}, [run(1, commit_sha="b" * 40)]), ("a run that isn't there", {"run": 7}, None), ("another event", {"context": "CI / x (pull_request)"}, None),
                                 ("another workflow", {"context": "Other / x (push)"}, None), ("no workflow", {"context": "x"}, None), ("no run at all", {}, [])):
            own = [status(2, context="CI / y (push)")] if more else []
            forge = self.checks(status(1, **more), *own, runs=runs, jobs=[(1, "y", "success")])
            self.assertEqual((self.said(forge), forge.statuses("acme", "app", SHA)), ({"CI / y (push)": ("completed", "success")} if own else {}, []), name)
        with self.assertRaises(ForgeError):         # a run none of whose jobs is known by its name: the name is read wrong, and what failed would be hidden
            self.said(self.checks(status(1, context="Other / x (push)")))

    def test_a_workflow_file_the_forge_can_not_read_is_a_failed_check(self):
        """Seen on Forgejo 15.0.13, 2026-12-27: `pull_request: 'null'`. The run failed at once, with no job; the change stood still, and no fix run came."""
        its = status(2, context="other.yml / Say what add returns (push)", state="failure", said="Failing after 0s", run=2)
        broken = run(2, workflow_id="other.yml", status="failure")
        forge = self.checks(status(1), its, runs=[run(1), broken], jobs=[(1, "x", "success")])
        checks = {c["name"]: c for c in forge.check_runs("acme", "app", SHA)}
        self.assertEqual({name: c["conclusion"] for name, c in checks.items()}, {"CI / x (push)": "success", its["context"]: "failure"})
        self.assertEqual((checks[its["context"]]["output"]["title"], forge.job_log_tail("acme", "app", checks[its["context"]]["id"], 100)), (UNREAD, UNREAD))
        # Never where it isn't that: jobs that ran under a name read wrong, a run that did not fail, another file's name.
        for runs, jobs, row in (([broken], [(1, "x", "failure", 2)], its), ([{**broken, "status": "success"}], [], its), ([broken], [], {**its, "context": "ci.yml / t (push)"})):
            with self.assertRaises(ForgeError):
                self.said(self.checks(row, runs=runs, jobs=jobs))

    def test_nothing_a_status_says_changes_how_a_job_is(self):
        failed, passed = ([run(1, status="failure")], [(1, "x", "failure")]), ([run(1)], [(1, "x", "success")])
        for state, words in (("success", "Successful in 1s"), ("pending", "Has been skipped"), ("success", "Has been skipped"), ("failure", "Has been cancelled"), ("pending", "Has started running"), ("error", "")):
            for (runs, jobs), want in ((failed, "failure"), (passed, "success")):
                forge = self.checks(status(1), status(2, state=state, said=words), runs=runs, jobs=jobs)
                self.assertEqual(self.said(forge), {"CI / x (push)": ("completed", want)}, (state, words))
        # A newer run failed; a status written last names the older one, which had passed.
        forge = self.checks(status(1), status(2, run=2, state="failure"), status(3), runs=[run(1), run(2, status="failure")], jobs=[(1, "x", "success"), (2, "x", "failure", 2)])
        self.assertEqual(self.said(forge), {"CI / x (push)": ("completed", "failure")})

    def test_two_jobs_of_one_name_have_passed_when_both_did(self):
        twins = [status(n, target_url=f"/acme/app/actions/runs/1/jobs/{n}") for n in (1, 2)]
        for one, two, want in (("failure", "success", "failure"), ("success", "failure", "failure"), ("success", "success", "success")):
            forge = self.checks(*twins, runs=[run(1, status=want)], jobs=[(1, "x", one), (2, "x", two)])
            self.assertEqual(self.said(forge), {"CI / x (push)": ("completed", want)})
        for runs, want in (([run(1)], ("completed", "skipped")), ([run(1, status="running")], ("queued", None))):         # one of them ran nothing
            self.assertEqual(self.said(self.checks(*twins, runs=runs, jobs=[(1, "x", "success")])), {"CI / x (push)": want})

    def test_a_success_its_run_does_not_have_is_none(self):
        failed, going = [run(1, status="failure")], [run(1, status="running")]
        for runs, jobs, want in ((failed, [(1, "x", "failure")], ("completed", "failure")), (failed, [(1, "x", "success")], ("completed", "success")), (failed, [], ("completed", "failure")),
                                 (failed, [(1, "x", "failure"), (2, "x", "success")], ("completed", "success")), (failed, [(1, "x", "cancelled")], ("completed", "cancelled")),
                                 (failed, [(1, "x", "skipped")], ("completed", "skipped")), ([run(1)], [(1, "x", "skipped")], ("completed", "skipped")),
                                 ([run(1, status="skipped")], [], ("completed", "skipped")), ([run(1)], [(1, "other", "success")], ("completed", "skipped")), (going, [], ("queued", None)), (going, [(1, "x", "running")], ("in_progress", None)),
                                 (going, [(1, "x", "success")], ("completed", "success")), ([run(1)], [], ("completed", "skipped")), ([run(1)], [(1, "x", "success")], ("completed", "success"))):
            self.assertEqual(self.said(self.checks(status(1), runs=runs, jobs=jobs)), {"CI / x (push)": want}, (runs[0]["status"], jobs))
        # One said to be skipped, which ran and failed; and one that never ran.
        skipped = status(1, said="Has been skipped")
        self.assertEqual(self.said(self.checks(skipped, runs=failed, jobs=[(1, "x", "failure")])), {"CI / x (push)": ("completed", "failure")})
        self.assertEqual(self.said(self.checks(skipped, runs=failed)), {"CI / x (push)": ("completed", "skipped")})

    def test_the_workflows_name_as_its_file_gives_it(self):
        for text, name in (("name: CI\non: push\n", "CI"), ("# x\nname:  'A: b'   # c\n", "A: b"), ('name: "Q"\r\n', "Q"), ('name: "CI\\u0020\\"B\\""\n', 'CI "B"'), ("name: 'it''s' # x\n", "it's"), ("name: a#b: c\n", "a#b: c"), ("on: push\njobs:\n  name: x\n", "")):
            context = f"{name} / x (push)".strip()
            self.assertEqual(list(self.said(self.checks(status(1, context=context), text=text))), [context])
        for text in ("name: >\n  CI\n", '"name": CI\n', 'name: "\\x43I"\n', "name: &x CI\n", "{name: CI, on: push}\n", "name: CI\n  Build\n", "name:\n  CI\n"):
            with self.assertRaises(ForgeError, msg=text):       # not read: an error, never "no checks", also beside a status that fits a file without a name
                self.said(self.checks(status(1), status(2, context="/ fake (push)"), text=text))

    def test_a_commits_own_files_are_asked_once(self):
        forge = self.checks(status(1))
        for _ in range(3):
            self.said(forge)
        self.assertEqual(len([path for path, _params in forge._ask.seen if "/contents/" in path]), 2)

    def test_a_word_it_does_not_know_is_no_pass(self):
        for state, said, want in (("error", "odd", ("completed", "failure")), ("warning", "odd", ("completed", "failure")), ("pending", "odd", ("completed", "failure"))):
            (check,) = self.checks(status(1, state=state, said=said)).check_runs("acme", "app", SHA)
            self.assertEqual((check["status"], check["conclusion"]), want)
        for bad in ({"status": "fine"}, {"status": None}, {"context": None}, {"created_at": None}):
            with self.assertRaises(ForgeError):
                self.checks(status(1, **bad)).check_runs("acme", "app", SHA)

    def test_required_by_a_pattern_or_not_said(self):
        def forge(**more):
            return client(Asked({"repos/acme/app/branches/main": (200, {"name": "main", "enable_status_check": True, "status_check_contexts": ["a"], **more})}))
        self.assertEqual(forge().required_checks("acme", "app", "main"), {"a"})
        self.assertEqual(forge(enable_status_check=False).required_checks("acme", "app", "main"), set())
        for more in ({"status_check_contexts": ["CI / *"]}, {"status_check_contexts": ["a", "[ab]"]}, {"enable_status_check": None}, {"name": "other"}, {"status_check_contexts": "a"}, {"status_check_contexts": None}):
            with self.assertRaises(ForgeError):
                forge(**more).required_checks("acme", "app", "main")

    def test_a_required_check_that_was_skipped(self):
        def names(*checks, required=("CI / a (push)",), **more):
            forge = client(Asked({"repos/acme/app/branches/main": (200, {"name": "main", "enable_status_check": True, "status_check_contexts": list(required), **more})}))
            return forge.skipped_required("acme", "app", "main", [{"name": name, "conclusion": conclusion} for name, conclusion in checks])
        self.assertEqual(names(("CI / a (pull_request)", "skipped"), ("CI / b (pull_request)", "skipped")), ["CI / a (pull_request)"])
        self.assertEqual(names(("CI / a (pull_request)", "skipped"), ("CI / a (push)", "success")), [])       # it did run, by the other event
        self.assertEqual(names(("CI / a (push)", "skipped"), ("CI / a (pull_request)", "success")), ["CI / a (push)"])
        self.assertEqual(names(("CI / a (pull_request)", "skipped"), ("CI / a (workflow_dispatch)", "success"), ("CI / a (schedule)", "success")), ["CI / a (pull_request)"])
        self.assertEqual(names(("CI / a (pull_request)", "success")), [])
        self.assertEqual(names(("CI / a (pull_request)", "skipped"), enable_status_check=False), [])
        self.assertEqual(client(Asked({})).skipped_required("acme", "app", "main", [{"name": "x", "conclusion": "success"}]), [], "nothing skipped asks for nothing")

    def test_the_page_a_run_is_on(self):
        """The list of tasks is the repository's: of an old commit it isn't read from the top."""
        rows = [{"id": n, "name": "x" if n == 100 else "y", "run_number": 1 if 96 <= n <= 104 else 2, "status": "success", "created_at": f"2026-12-{1 + n // 1440:02}T{n // 60 % 24:02}:{n % 60:02}:00Z"}
                for n in range(20_000, 0, -1)]
        for moved in (0, 3):                    # so many jobs begun between two pages
            forge = client(Asked({**named(), STATUSES: (200, [status(1)], 1), RUNS: (200, {"workflow_runs": [run(1, created="2026-12-01T01:36:00Z", updated="2026-12-01T01:44:30Z")], "total_count": 1}),
                                  TASKS: lambda params: (200, {"workflow_runs": rows[max(0, (int(params["page"]) - 1) * 50 - moved * len(asked)):][:50], "total_count": len(rows)})}))
            asked = forge._ask.seen
            self.assertEqual(self.said(forge), {"CI / x (push)": ("completed", "success")}, moved)
            pages = [params["page"] for path, params in asked if path == TASKS]
            self.assertLess(len(pages), 16, pages)

    def test_two_runs_of_one_commit_far_apart(self):
        """What ran between them isn't read."""
        def at(n):
            return (datetime(2026, 11, 1) + timedelta(minutes=n)).isoformat() + "Z"
        rows = [{"id": n, "name": "x" if n in (5, 29_990) else "y", "run_number": {5: 1, 29_990: 2}.get(n, 9), "status": "success", "created_at": at(n)} for n in range(30_000, 0, -1)]
        runs = [run(2, created=at(29_989), updated=at(29_991)), run(1, created=at(4), updated=at(6))]
        forge = client(Asked({**named(), STATUSES: (200, [status(1), status(2, run=2)], 2), RUNS: (200, {"workflow_runs": runs, "total_count": 2}),
                              TASKS: lambda params: (200, {"workflow_runs": rows[(int(params["page"]) - 1) * 50:][:50], "total_count": len(rows)})}))
        self.assertEqual(self.said(forge), {"CI / x (push)": ("completed", "success")})
        self.assertLess(len([1 for path, _params in forge._ask.seen if path == TASKS]), 30)

    def runs(self, *rows, **more):
        return client(Asked({**FOLDER, RUNS: (200, {"workflow_runs": list(rows), "total_count": len(rows)}), **more}))

    def test_a_run_that_waits_for_a_yes_did_not_succeed(self):
        (one,) = self.runs(run(1, status="blocked", need_approval=True)).runs_for_sha("acme", "app", SHA)
        self.assertEqual((one["status"], one["conclusion"], one["path"]), ("completed", "action_required", ".forgejo/workflows/ci.yml"))
        for bad in ({"status": "unknown"}, {"commit_sha": "main"}, {"workflow_id": ""}, {"created": None}):
            with self.assertRaises(ForgeError):
                self.runs(run(1, **bad)).runs_for_sha("acme", "app", SHA)

    def test_a_run_made_while_the_pages_are_read(self):
        pages = {"1": [run(n) for n in range(60, 10, -1)], "2": [run(n) for n in range(11, 0, -1)]}
        forge = client(Asked({**FOLDER, RUNS: lambda params: (200, {"workflow_runs": pages[str(params["page"])], "total_count": 60})}))
        self.assertEqual([r["run_number"] for r in forge.workflow_runs("acme", "app")], list(range(60, 0, -1)))
        self.assertEqual(forge.workflow_runs_since("acme", "app", "ci.yml", "2020-01-01T00:00:00Z", max_pages=0)[1], False)

    def test_a_list_cut_short_is_no_list(self):
        for found in ({"workflow_runs": [run(1)], "total_count": 2}, {"workflow_runs": None, "total_count": 1}, {"workflow_runs": [run(1)]}, {"total_count": 0, "workflow_runs": "x"}, {}):
            with self.assertRaises(ForgeError, msg=found):
                client(Asked({**FOLDER, RUNS: (200, found)})).runs_for_sha("acme", "app", SHA)
        self.assertEqual(client(Asked({**FOLDER, RUNS: (200, {"workflow_runs": None, "total_count": 0})})).runs_for_sha("acme", "app", SHA), [])

    def jobs(self, tasks, *rows, state="success"):
        forge = client(Asked({**named(), STATUSES: (200, list(rows), len(rows)), f"{RUNS}/101": (200, run(1, status=state)), RUNS: (200, {"workflow_runs": [run(1, status=state)], "total_count": 1}),
                              **made(*tasks)}))
        return forge.workflow_run("acme", "app", 101)["run_attempt"], [(j["name"], j["status"], j["conclusion"], j["run_attempt"]) for j in forge.run_jobs("acme", "app", 101)]

    def test_two_jobs_of_one_name_are_not_one_run_twice(self):
        twins = [status(n, target_url=f"/acme/app/actions/runs/1/jobs/{n}") for n in (1, 2)]
        self.assertEqual(self.jobs([(1, "x", "failure"), (2, "x", "success")], *twins), (1, [("x", "completed", "failure", 1), ("x", "completed", "success", 1)]))
        self.assertEqual(self.jobs([(1, "x", "failure"), (2, "x", "success")], twins[0]), (2, [("x", "completed", "success", 2)]))

    def test_a_job_that_waits_to_run_again_is_not_done(self):
        waits = [status(1), status(2, state="pending", said="Waiting to run")]
        self.assertEqual(self.jobs([(1, "x", "failure")], *waits, state="waiting")[1], [("x", "queued", None, 2)])

    def test_a_time_it_can_not_be_asked_by(self):
        with self.assertRaises(ForgeError):
            self.runs().workflow_runs("acme", "app", created="2026-12-01..2026-12-02")


if __name__ == "__main__":
    unittest.main()
