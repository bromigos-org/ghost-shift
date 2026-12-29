"""A repository's dependency caches in a work run (docs/caches.md, "A
repository's caches in a run"), part 2: the model's job starts
from the prepared store the cachelookup job announced. It fetches the
archive for its own machine from the cache front, uses it only if its
SHA-256 is the announced one, unpacks it outside the checkout and gives the
writer's tools its place (GOMODCACHE, pnpm's store-dir). When the cache lets
it down, the run downloads as before, the finish job writes an
`agent-repo-cache` line on the Runs ledger, and the shift doctor's
`repo_cache` check counts those the way `mcp_cache` counts the MCP kit's.
"""

import hashlib
import io
import json
import os
import re
import tempfile
import unittest
import urllib.error
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)


import account_source  # noqa: E402
import work  # noqa: E402
from agentlib import depcache, doctor, markers, repocache, schedules  # noqa: E402
import test_act_and_work  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONT = "http://sandbox-cache-front.sandbox-cache-example.svc.cluster.local:8080"
ACTIONS_BOT = "github-actions[bot]"
MODULE_ZIP = b"PK\x03\x04 a module's zip"


def go_archive() -> bytes:
    """A Go store as cache.yml packs it: cache/download/ in a stored zstd frame."""
    with tempfile.TemporaryDirectory() as root:
        folder = os.path.join(root, "cache", "download", "golang.org", "x", "text", "@v")
        os.makedirs(folder)
        with open(os.path.join(folder, "v0.21.0.zip"), "wb") as handle:
            handle.write(MODULE_ZIP)
        out = io.BytesIO()
        depcache.pack_stored(root, "cache/download", out)
        return out.getvalue()


def announcement(data: bytes, arch: str = "amd64", sha: str = "", **changes) -> str:
    entry = {"ecosystem": "go", "dir": ".", "arch": arch, "key": "1" * 64, "sha256": sha or hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    return repocache.announcement("app", FRONT, "c" * 40, changes.get("found", [entry]), changes.get("missing", []), [])


def server(data: bytes, seen: list):
    def fetch(url, path):
        seen.append(url)
        with open(path, "wb") as handle:
            handle.write(data)
        return hashlib.sha256(data).hexdigest()
    return fetch


class StartFrom(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "agent-depcache")

    def test_the_announced_store_for_this_machine_is_unpacked_and_named(self):
        data, seen = go_archive(), []
        env, lines, miss = repocache.start_from(announcement(data), self.root, machine="x86_64", fetch=server(data, seen))
        self.assertEqual(seen, [f"{FRONT}/app/go/amd64/{'1' * 64}/{hashlib.sha256(data).hexdigest()}.tar.zst"])
        self.assertEqual((env, miss), ({"GOMODCACHE": os.path.join(self.root, "go")}, ""))
        with open(os.path.join(self.root, "go", "cache", "download", "golang.org", "x", "text", "@v", "v0.21.0.zip"), "rb") as handle:
            self.assertEqual(handle.read(), MODULE_ZIP)
        self.assertIn("came from the sandbox cache", lines[-1])
        self.assertEqual([n for n in os.listdir(self.root) if n.endswith(".tar.zst")], [], "the archive itself is not kept")

    def test_pnpm_gets_its_store_dir(self):
        self.assertEqual(repocache.env_for("pnpm", "/s"), {"npm_config_store_dir": "/s", "pnpm_config_store_dir": "/s"})

    def test_an_archive_that_is_not_the_announced_one_is_never_used(self):
        data = go_archive()
        env, lines, miss = repocache.start_from(announcement(data, sha="e" * 64), self.root, machine="x86_64", fetch=server(data, []))
        self.assertEqual((env, miss), ({}, "hash"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "go")))
        self.assertIn("not the one announced", lines[-1])

    def test_a_front_that_refuses_or_does_not_answer_or_a_broken_archive_says_why(self):
        def refused(url, path):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        def silent(url, path):
            raise OSError("no route")
        data = go_archive()
        for fetch, code in ((refused, "refused"), (silent, "unreachable"), (server(b"not an archive", []), "unpack")):
            text = announcement(data) if code != "unpack" else announcement(b"not an archive")
            env, _lines, miss = repocache.start_from(text, self.root, machine="x86_64", fetch=fetch)
            self.assertEqual((env, miss), ({}, code), code)

    def test_nothing_for_this_machine_or_nothing_announced_is_no_miss(self):
        data = go_archive()
        fetch = mock.Mock(side_effect=AssertionError("nothing is fetched"))
        for text, machine in ((announcement(data, arch="arm64"), "x86_64"), ("", "x86_64"), ("{}", "x86_64"), (announcement(data), "riscv64")):
            self.assertEqual(repocache.start_from(text, self.root, machine=machine, fetch=fetch)[::2], ({}, ""))
        missing = [{"ecosystem": "go", "dir": ".", "arch": "amd64", "key": "2" * 64}]
        _env, lines, miss = repocache.start_from(announcement(data, found=[], missing=missing), self.root, machine="x86_64", fetch=fetch)
        self.assertEqual(miss, "")
        self.assertIn("not kept for amd64 yet", lines[0])


class RunStartsFromTheStore(test_act_and_work.WorkRun):
    """Done when: a run starts from the prepared store (the writer's CLI gets
    the unpacked store's place). On WorkRun's own set-up; only the tests
    below are loaded from here (`load_tests`)."""
    OWN = ("test_the_writer_gets_the_prepared_store", "test_a_miss_is_in_the_report_and_the_run_goes_on", "test_no_announcement_changes_nothing")

    def test_the_writer_gets_the_prepared_store(self):
        data = go_archive()
        with mock.patch.object(repocache, "_fetch", server(data, [])), mock.patch("platform.machine", return_value="x86_64"):
            code, report = self.run_step(AGENT_REPO_CACHE=announcement(data))
        self.assertEqual(code, 0)
        ((_binary, _prompt, kwargs),) = self.calls
        store = kwargs["extra_env"]["GOMODCACHE"]
        self.assertEqual(store, os.path.join(self.tmp.name, "agent-depcache", "go"))
        self.assertTrue(os.path.isfile(os.path.join(store, "cache", "download", "golang.org", "x", "text", "@v", "v0.21.0.zip")))
        self.assertNotIn("repo_cache", report)

    def test_a_miss_is_in_the_report_and_the_run_goes_on(self):
        data = go_archive()
        with mock.patch.object(repocache, "_fetch", server(data, [])), mock.patch("platform.machine", return_value="x86_64"):
            code, report = self.run_step(AGENT_REPO_CACHE=announcement(data, sha="e" * 64))
        self.assertEqual(code, 0)
        ((_binary, _prompt, kwargs),) = self.calls
        self.assertNotIn("GOMODCACHE", kwargs["extra_env"])
        self.assertEqual(report["repo_cache"], "hash")

    def test_no_announcement_changes_nothing(self):
        code, report = self.run_step()
        self.assertEqual(code, 0)
        ((_binary, _prompt, kwargs),) = self.calls
        self.assertNotIn("GOMODCACHE", kwargs["extra_env"])
        self.assertNotIn("repo_cache", report)


class Ledger(unittest.TestCase):
    def test_the_runs_line_reads_back_and_is_strict(self):
        text = markers.repo_cache_line("app", 7, 601, "refused")
        self.assertTrue(text.startswith("<!-- agent-repo-cache repo=app issue=7 run=601 why=refused -->\n"))
        (seen,) = markers.repo_cache_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": "2026-12-09T10:00:00Z"}], ACTIONS_BOT)
        self.assertEqual((seen["repo"], seen["issue"], seen["run"], seen["why"]), ("app", 7, 601, "refused"))
        self.assertEqual(markers.repo_cache_entries([{"body": text, "user": {"login": "someone"}, "created_at": "2026-12-09T10:00:00Z"}], ACTIONS_BOT), [])
        with self.assertRaises(ValueError):
            markers.repo_cache_line("app", 7, 601, "other")

    def test_the_doctor_counts_them_like_the_mcp_kits(self):
        lines = [{"repo": "app", "issue": 7, "run": 601, "why": "refused"}, {"repo": "web", "issue": 8, "run": 602, "why": "hash"},
                 {"repo": "web", "issue": 9, "run": 603, "why": "nonsense"}]
        (finding,) = doctor.check_repo_cache({"repo_cache": lines, "control_repo": "control", "taken_at": "2026-12-09T10:00:00Z"})
        self.assertEqual((finding.key, finding.check, finding.action, finding.repo), ("repo_cache:2026-12-09", "repo_cache", "ticket", "control"))
        self.assertIn("2 ghost run(s)", finding.summary)
        self.assertEqual(doctor.check_repo_cache({"repo_cache": [], "taken_at": "2026-12-09T10:00:00Z"}), [])
        self.assertIn("repo_cache", schedules.DOCTOR_CHECKS)
        self.assertIn("repo_cache", [name for name, _ in doctor.CHECKS])
        self.assertIn("repo_cache", doctor.CONTROL_REPO_CHECKS)

    def test_the_report_carries_it_to_the_finish_job(self):
        with open(os.path.join(ROOT, "scripts", "work.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('**({"repo_cache": said["repo_cache"]} if said.get("repo_cache") in repocache.MISS_CODES else {}),', source)
        self.assertIn('markers.repo_cache_line(name, inputs["issue"], runtime.run_id(), run["repo_cache"])', source)


class Workflow(unittest.TestCase):
    def test_the_model_job_waits_for_the_lookup_and_gets_its_announcement(self):
        with open(os.path.join(ROOT, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            text = handle.read()
        agent = text.split("\n  agent:\n", 1)[1].split("\n  verify:\n", 1)[0]
        self.assertIn("    needs: [prepare, cachelookup, ticket]\n", agent)
        self.assertIn("          AGENT_REPO_CACHE: ${{ needs.cachelookup.outputs.repo_cache }}\n", agent)
        self.assertEqual(agent.count('"$RUNNER_TEMP/agent-depcache"'), 2, "removed with everything else")
        # The ticket job does not wait for the lookup, in either form; without
        # the broker the model's job still waits for it, and it still runs.
        secrets = account_source.convert(text, "work.yml", "github-secrets")
        self.assertRegex(secrets, r"(?m)^    needs: \[prepare, cachelookup\]$")
        ticket = text.split("\n  ticket:\n", 1)[1].split("\n  agent:\n", 1)[0]
        self.assertIn("    needs: prepare\n", ticket)
        lookup = text.split("\n  cachelookup:\n", 1)[1].split("\n  ticket:\n", 1)[0]
        condition = re.search(r"(?m)^    if: (.*)$", lookup).group(1)
        self.assertNotIn("AGENT_BROKER_URL", condition)
        # Nothing to ask: no machine for it, and the model's job starts behind a skipped one.
        self.assertTrue(condition.endswith(account_source.CACHE_LOOKUP_ASKED), condition)
        self.assertIn("    if: always() && !cancelled() && ", agent)
        # In the other form the model's job would not, so there it always runs.
        there = secrets.split("\n  cachelookup:\n", 1)[1].split("\n  agent:\n", 1)[0]
        self.assertNotIn("repo_cache_ask", re.search(r"(?m)^    if: (.*)$", there).group(1))
        self.assertEqual(account_source.convert(secrets, "work.yml", "broker"), text, "and back again")


def load_tests(loader, tests, pattern):
    """These tests, never WorkRun's own again (test_act_and_work runs those)."""
    suite = unittest.TestSuite()
    for case in (StartFrom, Ledger, Workflow):
        suite.addTests(loader.loadTestsFromTestCase(case))
    suite.addTests(RunStartsFromTheStore(name) for name in RunStartsFromTheStore.OWN)
    return suite


if __name__ == "__main__":
    unittest.main()
