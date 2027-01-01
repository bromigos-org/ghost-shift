"""The media manifests (docs/media-keeper.md): the digest agrees with the
repositories' own tools/media/media.py, the states, the media doctor's
opt-in check and collection, `_media.json` for the keeper's digest, and the
loader's `media-read`, `checks` and `monthly`."""

import json
import os
import shutil
import tempfile
import unittest
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import fake_github  # noqa: F401  (puts scripts/ on the path)

import doctor as doctor_steps
import schedule
from agentlib import doctor, feed, media, schedules
from agentlib.github import GitHub

HERE = os.path.dirname(os.path.abspath(__file__))
LA = ZoneInfo("America/Los_Angeles")
HEAD = "f" * 40
MADE = "e" * 40

MANIFEST = """
format = 1
repo = "app"
public = true
licence = "MIT"

[jobs.render]
run = "tools/render.py {out} --only {ids}"
shell = true

[jobs.vm]
run = "tools/vm.sh {out}"

[[assets]]
id = "hero"
out = ["docs/images/hero.webp"]
how = "render"
job = "render"
pick = "hero.webp"
sources = ["desktop/waybar/"]
shows = "the desktop"

[[assets]]
id = "store-shift"
out = "store/01.png"
how = "test"
job = "render"
pick = "01.png"
sources = ["lib/shift.py"]
store = true
shows = "the store's first picture"

[[assets]]
id = "boot"
out = ["docs/images/boot.webp"]
how = "vm"
job = "vm"
pick = "boot.png"
sources = ["grub/"]
shows = "the boot menu"

[[assets]]
id = "tour"
out = ["docs/images/tour.webp"]
how = "hand"
sources = ["desktop/waybar/"]
shows = "the tour with callouts"
note = "callouts drawn by hand"

[[assets]]
id = "gone"
out = ["docs/images/gone.webp"]
how = "render"
job = "render"
pick = "gone.webp"
sources = ["desktop/waybar/"]
shows = "a picture nobody committed"

[[assets]]
id = "fresh"
out = ["docs/images/fresh.webp"]
how = "render"
job = "render"
pick = "fresh.webp"
sources = ["widgets/"]
shows = "the panels"

[[assets]]
id = "new"
out = ["docs/images/new.webp"]
how = "render"
job = "render"
pick = "new.webp"
sources = ["widgets/"]
shows = "never locked"
upstream = "vector:holo/"
"""

TREE = {
    "media.toml": "0" * 40, "docs/images/hero.webp": "1" * 40, "store/01.png": "2" * 40, "docs/images/boot.webp": "3" * 40,
    "docs/images/tour.webp": "4" * 40, "docs/images/fresh.webp": "5" * 40, "docs/images/new.webp": "6" * 40,
    "desktop/waybar/style.css": "7" * 40, "lib/shift.py": "8" * 40, "grub/theme.txt": "9" * 40, "widgets/draw.py": "a" * 40,
}


def lock_for(tree, changed=()):
    """A lock made when every source was as in `tree`, except the paths in
    `changed` (which then had another blob)."""
    before = {p: ("d" * 40 if p in changed else s) for p, s in tree.items()}
    out = {}
    for asset_id, sources, outs in [("hero", ["desktop/waybar/"], ["docs/images/hero.webp"]), ("store-shift", ["lib/shift.py"], ["store/01.png"]),
                                    ("boot", ["grub/"], ["docs/images/boot.webp"]), ("tour", ["desktop/waybar/"], ["docs/images/tour.webp"]),
                                    ("gone", ["desktop/waybar/"], ["docs/images/gone.webp"]), ("fresh", ["widgets/"], ["docs/images/fresh.webp"])]:
        digest, n = media.sources_digest(before, sources)
        out[asset_id] = {"sources": digest, "files": n, "outs": {o: tree.get(o) for o in outs}, "commit": MADE, "made": "2026-11-01T00:00Z"}
    return json.dumps(out)


class Digest(unittest.TestCase):
    def test_the_digest_is_media_pys(self):
        """tests/fixtures/media/digests.json was written by bromigOS's
        tools/media/media.py over these blobs: both must agree, or a lock
        made by one is stale to the other."""
        with open(os.path.join(HERE, "fixtures", "media", "digests.json"), encoding="utf-8") as handle:
            fixture = json.load(handle)
        for case in fixture["cases"]:
            self.assertEqual(media.sources_digest(fixture["blobs"], case["sources"]), (case["digest"], case["files"]), case["sources"])

    def test_globs(self):
        self.assertTrue(media.glob_re("desktop/").match("desktop/a/b.py"))
        self.assertTrue(media.glob_re("**/*.py").match("a.py"))
        self.assertTrue(media.glob_re("**/*.py").match("a/b/c.py"))
        self.assertFalse(media.glob_re("lib/*.py").match("lib/a/b.py"))
        self.assertTrue(media.glob_re("w?.py").match("wx.py"))
        self.assertFalse(media.glob_re("w?.py").match("w/.py"))


class Assess(unittest.TestCase):
    def rows(self, lock, tree=TREE):
        result = media.assess(MANIFEST, lock, tree, "acme", "app", HEAD)
        return {r["id"]: r for r in result["assets"]}, result

    def test_states(self):
        rows, result = self.rows(lock_for(TREE, changed=("desktop/waybar/style.css", "lib/shift.py")))
        self.assertEqual({k: v["state"] for k, v in rows.items()},
                         {"hero": "stale", "store-shift": "stale", "boot": "fresh", "tour": "stale", "gone": "missing", "fresh": "fresh", "new": "unlocked"})
        self.assertEqual(result["counts"], {"stale": 3, "fresh": 2, "missing": 1, "unlocked": 1})
        self.assertEqual(rows["hero"]["changes"], f"https://github.com/acme/app/compare/{MADE[:12]}...{HEAD[:12]}")
        self.assertNotIn("changes", rows["boot"])
        self.assertEqual(rows["new"]["upstream"], "vector:holo/")
        self.assertEqual(rows["tour"]["note"], "callouts drawn by hand")

    def test_who_may_remake_it(self):
        rows, _ = self.rows(lock_for(TREE))
        self.assertEqual((rows["hero"]["self_start"], rows["hero"]["shell"]), (True, True))
        # A store listing's picture is remade like any other; a person uploads it.
        self.assertEqual((rows["store-shift"]["self_start"], rows["store-shift"]["store"]), (True, True))
        self.assertEqual((rows["boot"]["self_start"], rows["boot"]["shell"]), (True, False))
        self.assertFalse(rows["tour"]["self_start"])

    def test_an_output_changed_by_hand_is_unverified(self):
        tree = dict(TREE, **{"docs/images/fresh.webp": "b" * 40})
        rows, _ = self.rows(lock_for(TREE), tree)
        self.assertEqual(rows["fresh"]["state"], "unverified")

    def test_no_lock_and_a_broken_manifest(self):
        rows, _ = self.rows(None)
        self.assertEqual({r["state"] for k, r in rows.items() if k != "gone"}, {"unlocked"})
        self.assertIn("error", media.assess("not = [toml", None, TREE))

    def test_compact_lists_the_worst_first(self):
        _, result = self.rows(lock_for(TREE, changed=("desktop/waybar/style.css", "lib/shift.py")))
        small = media.compact(result)
        self.assertEqual([r["id"] for r in small["not_fresh"]], ["gone", "store-shift", "hero", "tour", "new"])
        self.assertEqual(small["fresh_ids"], ["boot", "fresh"])


class FakeApi:
    """GitHub's API for one repository with a manifest and one without."""

    def __init__(self, lock=None):
        self.lock = lock_for(TREE, changed=("desktop/waybar/style.css",)) if lock is None else lock
        self.calls = []

    def get(self, path, **params):
        import base64

        from agentlib.github import GitHubError

        self.calls.append(path)
        if path in ("repos/acme/app/contents/media.toml", "repos/acme/app/contents/media.lock.json"):
            text = MANIFEST if path.endswith("toml") else self.lock
            return {"type": "file", "encoding": "base64", "sha": "0" * 40, "size": len(text), "content": base64.b64encode(text.encode()).decode()}
        if path.endswith("/contents/media.toml"):
            raise GitHubError(404, "GET", path, "Not Found")
        if path == f"repos/acme/app/git/trees/{HEAD}":
            tree = dict(TREE, **({"media.lock.json": "l" * 40} if self.lock else {}))
            return {"truncated": False, "tree": [{"path": p, "type": "blob", "sha": s} for p, s in tree.items()]}
        raise AssertionError(f"unexpected call {path}")

    def branch_sha(self, owner, name, branch):
        return HEAD

    file_text, file_bytes = GitHub.file_text, GitHub.file_bytes


class Fetch(unittest.TestCase):
    REPOS = [{"name": "app", "default_branch": "main"}, {"name": "site", "default_branch": "main"}]

    def test_snapshot(self):
        data = media.snapshot(FakeApi(), "acme", self.REPOS)
        app, site = data["repositories"]
        self.assertEqual(site, {"repository": "site", "manifest": False})
        self.assertEqual(app["counts"]["stale"], 2)
        self.assertEqual(app["manifest_url"], f"https://github.com/acme/app/blob/{HEAD[:12]}/media.toml")

    def test_write_media_beside_the_snapshot(self):
        class Cfg:
            org = "acme"

        dest = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, dest)
        with open(os.path.join(dest, "index.md"), "w", encoding="utf-8") as handle:
            handle.write("# Snapshot\n")
        schedule.write_media(FakeApi(), Cfg(), self.REPOS, dest)
        with open(os.path.join(dest, "_media.json"), encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual([r["repository"] for r in data["repositories"]], ["app", "site"])
        with open(os.path.join(dest, "index.md"), encoding="utf-8") as handle:
            index = handle.read()
        self.assertIn("| `app` | 3 fresh, 1 missing, 2 stale, 1 unlocked |", index)
        self.assertIn("No manifest: `site`.", index)
        # Every address in it is a source a citing digest may name.
        from agentlib import citations

        sources = citations.collect_sources(dest, "acme", "control")
        self.assertIn("_media.json", sources)
        self.assertIn(f"https://github.com/acme/app/compare/{MADE[:12]}...{HEAD[:12]}", sources)

    def test_a_truncated_tree_is_said(self):
        api = FakeApi()
        original = api.get

        def get(path, **params):
            data = original(path, **params)
            return dict(data, truncated=True) if "/git/trees/" in path else data

        api.get = get
        result = media.fetch_repo(api, "acme", self.REPOS[0])
        self.assertIn("too large", result["error"])


class MediaCheck(unittest.TestCase):
    def collection(self, lock=None):
        collected = doctor_steps.Collector(FakeApi(lock), "acme", Fetch.REPOS, datetime(2026, 11, 30, 17, tzinfo=timezone.utc),
                                           checks=("media",), media_read=True, lab_read=False).collect()
        return collected

    def test_only_the_media_is_collected(self):
        api = FakeApi()
        collected = doctor_steps.Collector(api, "acme", Fetch.REPOS, datetime(2026, 11, 30, 17, tzinfo=timezone.utc),
                                           checks=("media",), media_read=True, lab_read=False).collect()
        self.assertFalse([c for c in api.calls if "/actions/" in c or "/pulls" in c or "/releases" in c])
        self.assertEqual([r["repository"] for r in collected["media"]], ["app"])
        self.assertEqual(collected["checks"], ["media"])

    def test_findings(self):
        lock = lock_for(TREE, changed=("desktop/waybar/style.css", "lib/shift.py", "grub/theme.txt"))
        findings, problems = doctor_steps.findings_from(self.collection(lock), None)
        self.assertEqual(problems, [])  # no lab line: this doctor does not read the lab
        by_key = {f.key: f for f in findings}
        self.assertEqual(sorted(by_key), ["media:app:by-hand", "media:app:render"])
        render = by_key["media:app:render"]
        self.assertEqual((render.action, render.repo, render.facts["ids"]), ("pr", "app", ["gone", "hero", "store-shift"]))
        self.assertIn("python3 tools/media/media.py run --only gone,hero,store-shift", render.ticket_body)
        self.assertIn("Play Console", render.ticket_body)
        self.assertIn("Kind: docs", render.ticket_body)
        hand = by_key["media:app:by-hand"]
        self.assertEqual((hand.action, hand.facts["ids"]), ("none", ["boot", "tour"]))
        self.assertIn("media", doctor.PUBLIC_SAFE)

    def test_the_fingerprint_is_the_assets_due_not_the_digest(self):
        one = doctor.check_media(self.collection(lock_for(TREE, changed=("desktop/waybar/style.css",))))
        tree2 = dict(TREE, **{"desktop/waybar/style.css": "c" * 40})
        rows = media.assess(MANIFEST, lock_for(TREE, changed=("desktop/waybar/style.css",)), tree2, "acme", "app", HEAD)
        two = doctor.check_media({"media": [dict(rows, repository="app", head=HEAD)]})
        self.assertEqual({f.key: f.fingerprint for f in one if f.action == "pr"}, {f.key: f.fingerprint for f in two if f.action == "pr"})

    def test_the_shift_doctor_never_runs_it(self):
        data = {"media": self.collection(lock_for(TREE, changed=("desktop/waybar/style.css",)))["media"]}
        findings, _ = doctor.run_checks(data, None)
        self.assertFalse([f for f in findings if f.check == "media"])
        findings, _ = doctor.run_checks(dict(data, checks=["media"]), None)
        self.assertTrue(findings)
        self.assertEqual({f.check for f in findings}, {"media"})

    def test_the_loaders_checks_are_the_doctors(self):
        self.assertEqual(schedules.DOCTOR_CHECKS, tuple(name for name, _ in doctor.CHECKS))
        self.assertEqual(schedules.OPT_IN_CHECKS, doctor.OPT_IN)


BASE = """---
name: Media keeper
when: {when}
tools: {tools}
{extra}---
A prompt long enough to count as a prompt for the loader.
"""


class Loader(unittest.TestCase):
    def parse(self, when="mon 09:30", tools="[github-read, media-read]", extra=""):
        return schedules.parse("job", BASE.format(when=when, tools=tools, extra=extra))

    def test_monthly(self):
        job = self.parse(when="monthly 1 10:00")
        self.assertEqual((job.month_day, job.at.hour), (1, 10))
        self.assertTrue(schedules.on_day(job, date(2026, 12, 1)))
        self.assertFalse(schedules.on_day(job, date(2026, 12, 2)))
        self.assertTrue(schedules.is_due(job, datetime(2026, 12, 1, 18, 30, tzinfo=timezone.utc), LA, 3))   # 10:30 in Los Angeles
        self.assertFalse(schedules.is_due(job, datetime(2026, 12, 2, 18, 30, tzinfo=timezone.utc), LA, 3))
        self.assertEqual(feed.next_time(job, datetime(2026, 12, 2, 18, 30, tzinfo=timezone.utc), LA),
                         datetime(2027, 1, 1, 18, 0, tzinfo=timezone.utc))
        for bad in ("monthly 29 10:00", "monthly 0 10:00", "monthly 10:00"):
            with self.assertRaises(schedules.ScheduleError):
                self.parse(when=bad)

    def test_a_weekly_job_is_unchanged(self):
        job = self.parse()
        self.assertEqual(job.month_day, 0)
        self.assertTrue(schedules.on_day(job, date(2026, 11, 30)))  # a Monday
        self.assertFalse(schedules.on_day(job, date(2026, 12, 1)))

    def test_media_read_comes_with_github_read(self):
        with self.assertRaises(schedules.ScheduleError):
            self.parse(tools="[media-read]")

    def test_checks_are_a_doctors_and_the_media_check_reads_the_manifests(self):
        with self.assertRaises(schedules.ScheduleError):
            self.parse(extra="checks: [media]\n")
        with self.assertRaises(schedules.ScheduleError):
            self.parse(tools="[github-read]", extra="kind: doctor\nchecks: [media]\n")
        with self.assertRaises(schedules.ScheduleError):
            self.parse(extra="kind: doctor\nchecks: [nonsense]\n")
        job = self.parse(extra="kind: doctor\nchecks: [media]\n")
        self.assertEqual(job.checks, ("media",))

    def test_media_read_never_starts_a_ghost_from_a_digest(self):
        with self.assertRaises(schedules.ScheduleError):
            self.parse(extra="may_file: 2\nauto_start: true\n")

    def test_the_shipped_jobs(self):
        jobs = {j.id: j for j in schedules.load_all(os.path.join(os.path.dirname(HERE), "schedules"))}
        if "media-keeper" not in jobs:
            self.skipTest("this copy keeps no media keeper")
        keeper, med = jobs["media-keeper"], jobs["media-doctor"]
        self.assertEqual((keeper.file_to, keeper.citations, keeper.model, keeper.auto_start), ("tracker", True, "local", False))
        self.assertEqual((med.kind, med.checks), ("doctor", ("media",)))
        watch = jobs["visual-watch"]
        # Its cadence is the business's own choice (a copy may run it weekly or daily).
        self.assertEqual((watch.tools, watch.file_to), (("web",), "tracker"))


if __name__ == "__main__":
    unittest.main()


BRANCH_SHA = "b" * 40


class ReshootApi(FakeApi):
    """The same repository with a re-shoot workflow, its branch `branch` (a
    sha, or None) `ahead` of main, and `pr` open from it (or None)."""

    def __init__(self, branch=None, ahead=1, pr=None, fail=None):
        super().__init__(lock_for(TREE, changed=("desktop/waybar/style.css", "lib/shift.py")))
        self.branch, self.ahead, self.pr, self.fail = branch, ahead, pr, fail

    def get(self, path, **params):
        if path == f"repos/acme/app/git/trees/{HEAD}":
            found = super().get(path, **params)
            found["tree"].append({"path": media.RESHOOT_WORKFLOW, "type": "blob", "sha": "9" * 40})
            return found
        if path.startswith("repos/acme/app/compare/"):
            self.calls.append(path)
            return {"ahead_by": self.ahead, "behind_by": 0, "commits": [{"commit": {"message": "Re-shoot 2 pictures", "committer": {"date": "2026-12-02T21:00:00Z"}}}]}
        return super().get(path, **params)

    def branch_sha(self, owner, name, branch):
        if branch == media.RESHOOT_BRANCH:
            if self.fail:
                from agentlib.github import GitHubError
                raise GitHubError(self.fail, "GET", branch, "boom")
            return self.branch
        return HEAD

    def pulls_for_branch(self, owner, name, branch, state="all"):
        self.calls.append(f"pulls:{branch}:{state}")
        return [{"number": self.pr}] if self.pr else []


class ReshootInCI(unittest.TestCase):
    """docs/media-keeper.md, "Re-shoots in CI": a repository with its own
    media-reshoot.yml is re-shot by its CI, never by a ghost (2 Dec 2026: 17
    ghost runs stopped on the shell's egress refusing GitHub's downloads)."""

    def findings(self, api):
        collected = doctor_steps.Collector(api, "acme", Fetch.REPOS, datetime(2026, 11, 30, 17, tzinfo=timezone.utc),
                                           checks=("media",), media_read=True, lab_read=False).collect()
        return {f.key: f for f in doctor.check_media(collected)}

    def test_no_branch_dispatches_the_workflow_and_files_no_ghost_ticket(self):
        found = self.findings(ReshootApi())
        self.assertNotIn("media:app:render", found, "no ghost's ticket for a repository that re-shoots in CI")
        step = found["media:app:reshoot"]
        self.assertEqual(step.action, "dispatch")
        self.assertEqual(step.dispatch, {"repo": "app", "workflow": "media-reshoot.yml", "ref": "main", "inputs": {"only": "gone,hero,store-shift"}})
        self.assertEqual(found["media:app:by-hand"].action, "none", "what needs a person still does")

    def test_a_branch_ahead_with_no_pull_request_is_opened_once(self):
        found = self.findings(ReshootApi(branch=BRANCH_SHA))
        step = found["media:app:reshoot-pr"]
        self.assertEqual(step.action, "open_pr")
        self.assertEqual({k: step.pull[k] for k in ("repo", "head", "base", "sha")}, {"repo": "app", "head": "media/reshoot", "base": "main", "sha": BRANCH_SHA})
        self.assertNotIn("media:app:reshoot", found, "no dispatch over a re-shoot already made")

    def test_an_open_pull_request_or_a_branch_merged_already(self):
        self.assertEqual(self.findings(ReshootApi(branch=BRANCH_SHA, pr=41))["media:app:reshoot"].action, "none")
        self.assertEqual(self.findings(ReshootApi(branch=BRANCH_SHA, ahead=0))["media:app:reshoot"].action, "dispatch", "merged: due again means a new run")

    def test_an_unreadable_branch_does_nothing(self):
        step = self.findings(ReshootApi(fail=500))["media:app:reshoot"]
        self.assertEqual(step.action, "none")
        self.assertIn("could not read the re-shoot branch: 500", step.summary)

    def moves(self, finding, before, now):
        notes = []
        job = schedules.parse("media-doctor", BASE.format(when="daily 09:05", tools="[github-read, media-read]", extra="kind: doctor\nchecks: [media]\n"))
        return schedule.media_moves([finding], before, {"app": {}}, job, notes, now), notes

    def test_the_file_job_dispatches_once_a_day_for_the_same_pictures(self):
        step = self.findings(ReshootApi())["media:app:reshoot"]
        now = datetime(2026, 12, 2, 21, tzinfo=timezone.utc)
        (dispatches, pulls), _ = self.moves(step, {}, now)
        self.assertEqual(([d["workflow"] for d in dispatches], pulls), (["media-reshoot.yml"], []))
        api = Recorder()
        done = schedule.media_act(api, "acme", {"dispatches": dispatches}, {}, now)
        self.assertEqual(api.calls, [("POST", "repos/acme/app/actions/workflows/media-reshoot.yml/dispatches",
                                      {"ref": "main", "inputs": {"only": "gone,hero,store-shift"}})])
        held = {step.key: {"ticket": done[step.key], "fingerprint": step.fingerprint}}
        (again, _), notes = self.moves(step, held, now.replace(hour=23))
        self.assertEqual(again, [])
        self.assertIn("dispatched at 2026-12-02T21:00:00Z", notes[0])
        (later, _), _ = self.moves(step, held, datetime(2026, 12, 3, 18, tzinfo=timezone.utc))
        self.assertEqual(len(later), 1, "still due a day later: dispatched again")

    def test_the_file_job_opens_the_pull_request_once_per_branch_commit(self):
        step = self.findings(ReshootApi(branch=BRANCH_SHA))["media:app:reshoot-pr"]
        now = datetime(2026, 12, 2, 21, tzinfo=timezone.utc)
        (_, pulls), _ = self.moves(step, {}, now)
        api = Recorder()
        done = schedule.media_act(api, "acme", {"pulls": pulls}, outcomes := {}, now)
        method, path, body = api.calls[0]
        self.assertEqual((method, path, body["head"], body["base"]), ("POST", "repos/acme/app/pulls", "media/reshoot", "main"))
        self.assertTrue(done[step.key].startswith("acme/app#7 fp="))
        self.assertIn("Opened", outcomes[step.key])
        (_, again), _ = self.moves(step, {step.key: {"ticket": done[step.key]}}, now)
        self.assertEqual(again, [])
        other = doctor.Finding(step.key, "media", "info", step.title, step.summary, [], "open_pr", "app", {"repo": "app", "sha": "c" * 40}, pull=step.pull)
        (_, fresh), _ = self.moves(other, {step.key: {"ticket": done[step.key]}}, now)
        self.assertEqual(len(fresh), 1, "a new commit on the branch is a new pull request's worth")


class Recorder:
    def __init__(self):
        self.calls = []

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        return {"number": 7, "html_url": ""} if path.endswith("/pulls") else {}
