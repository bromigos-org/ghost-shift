"""A repository's dependency caches in a work run (docs/caches.md, "A
repository's caches in a run"), part 1: the prepare job works out
the keys of the repository's caches from its clone at the run's base, the
same keys cache.yml builds, and the cachelookup job asks the broker which are
kept: the kept ones are announced with their archives' hashes, and the rest
are listed as missing.
"""

import dataclasses
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)

import repo_cache_lookup  # noqa: E402
from agentlib import brokerclient, config, depcache, repocache  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONT = "http://sandbox-cache-front.sandbox-cache-example.svc.cluster.local:8080"
GO_MOD = b"module example.com/app\n\ngo 1.24.2\n\nrequire golang.org/x/text v0.21.0\n"
GO_SUM = b"golang.org/x/text v0.21.0 h1:abc=\ngolang.org/x/text v0.21.0/go.mod h1:def=\n"
PACKAGE_JSON = b'{"name": "web", "packageManager": "pnpm@9.15.4"}\n'
PNPM_LOCK = b"lockfileVersion: '9.0'\npackages:\n  left-pad@1.3.0:\n    resolution: {integrity: sha512-abc}\n"


def git(cwd, *args):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "HOME": cwd,
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True).stdout.decode().strip()


def repository(root, files: dict) -> str:
    """A repository with `files` committed; then a clone of it with no files
    checked out, as the prepare job keeps it. Returns (clone, commit)."""
    source = os.path.join(root, "source")
    os.makedirs(source)
    git(source, "init", "-q", "-b", "main")
    for path, data in files.items():
        os.makedirs(os.path.dirname(os.path.join(source, path)) or source, exist_ok=True)
        with open(os.path.join(source, path), "wb") as handle:
            handle.write(data)
    git(source, "add", "-A")
    git(source, "commit", "-q", "-m", "lock files")
    commit = git(source, "rev-parse", "HEAD")
    clone = os.path.join(root, "clone")
    git(root, "clone", "-q", "--no-checkout", source, clone)
    return clone, commit


def business_cfg(**changes):
    with open(os.path.join(ROOT, "business.yml"), encoding="utf-8") as handle:
        cfg = config.parse(handle.read(), need_timezone=False)
    return dataclasses.replace(cfg, **{"cache_front": FRONT, "accounts_source": "broker", **changes})


class KeysFromTheClone(unittest.TestCase):
    def test_the_keys_are_cache_ymls_for_each_architecture(self):
        with tempfile.TemporaryDirectory() as root:
            clone, commit = repository(root, {"go.mod": GO_MOD, "go.sum": GO_SUM, "web/package.json": PACKAGE_JSON, "web/pnpm-lock.yaml": PNPM_LOCK})
            line = repocache.ask_from_clone("app", (("go", "."), ("pnpm", "web")), "any", clone, commit, ["bromigos-org"])
        ask = json.loads(line)
        self.assertEqual((ask["repo"], ask["commit"], ask["refused"]), ("app", commit, []))
        # The same key cache.yml's prepare step works out (scripts/sandbox_cache.py).
        go = {name: data for name, data in (("go.mod", GO_MOD), ("go.sum", GO_SUM))}
        pnpm = {"package.json": PACKAGE_JSON, "pnpm-lock.yaml": PNPM_LOCK}
        expected = [{"ecosystem": "go", "dir": ".", "arch": arch, "key": depcache.cache_key("go", ".", go, "go1.24.2", arch)} for arch in depcache.ARCHES]
        expected += [{"ecosystem": "pnpm", "dir": "web", "arch": arch, "key": depcache.cache_key("pnpm", "web", pnpm, "pnpm@9.15.4", arch)}
                     for arch in depcache.ARCHES]
        self.assertEqual(ask["entries"], expected)
        self.assertEqual(repocache.checked_ask(line)["entries"], expected)

    def test_a_changed_lock_file_is_another_key(self):
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            first = repocache.ask_from_clone("app", (("go", "."),), "amd64", *repository(one, {"go.mod": GO_MOD, "go.sum": GO_SUM}), ["bromigos-org"])
            second = repocache.ask_from_clone("app", (("go", "."),), "amd64",
                                              *repository(two, {"go.mod": GO_MOD, "go.sum": GO_SUM + b"golang.org/x/net v0.1.0 h1:x=\n"}), ["bromigos-org"])
        keys = [json.loads(line)["entries"][0]["key"] for line in (first, second)]
        self.assertEqual(len(json.loads(first)["entries"]), 1, "amd64 alone")
        self.assertNotEqual(keys[0], keys[1])

    def test_a_refused_or_missing_lock_file_is_said_and_asks_nothing(self):
        own = GO_MOD + b"require github.com/bromigos-org/private v1.0.0\n"
        with tempfile.TemporaryDirectory() as root:
            clone, commit = repository(root, {"go.mod": own, "go.sum": GO_SUM, "web/package.json": PACKAGE_JSON})
            ask = json.loads(repocache.ask_from_clone("app", (("go", "."), ("pnpm", "web")), "amd64", clone, commit, ["bromigos-org"]))
        self.assertEqual(ask["entries"], [])
        self.assertEqual([(r["ecosystem"], r["dir"]) for r in ask["refused"]], [("go", "."), ("pnpm", "web")])
        self.assertIn("own organisation", ask["refused"][0]["why"])
        self.assertIn("web/pnpm-lock.yaml", ask["refused"][1]["why"])

    def test_no_cache_listed_is_no_ask(self):
        self.assertEqual(repocache.ask_from_clone("app", (), "amd64", "/nonexistent", "0" * 40, ["bromigos-org"]), "")

    def test_an_ask_that_is_not_one_is_refused(self):
        good = {"repo": "app", "commit": "a" * 40, "entries": [{"ecosystem": "go", "dir": ".", "arch": "amd64", "key": "b" * 64}], "refused": []}
        self.assertEqual(repocache.checked_ask(json.dumps(good))["entries"], good["entries"])
        for bad in ({**good, "repo": "../x"}, {**good, "extra": 1},
                    {**good, "entries": [{**good["entries"][0], "key": "B" * 64}]},
                    {**good, "entries": [{**good["entries"][0], "dir": "../up"}]},
                    {**good, "entries": [{**good["entries"][0], "ecosystem": "pip"}]},
                    {**good, "entries": good["entries"] * 2}):
            with self.assertRaises(repocache.NotDone):
                repocache.checked_ask(json.dumps(bad))
        with self.assertRaises(repocache.NotDone):
            repocache.checked_ask("")


class PrepareStep(unittest.TestCase):
    def test_the_prepare_step_asks_for_the_repositorys_listed_caches_only(self):
        import work
        from agentlib import projects
        import types
        projects_ = {"app": types.SimpleNamespace(name="app", cache=(("go", "."),)), "other": types.SimpleNamespace(name="other", cache=())}
        registry = types.SimpleNamespace(get=projects_.get)
        cfg = business_cfg()
        with tempfile.TemporaryDirectory() as root:
            clone, commit = repository(root, {"go.mod": GO_MOD, "go.sum": GO_SUM})
            with mock.patch.object(projects, "load", return_value=registry), mock.patch("sys.stdout", new=io.StringIO()):
                line = work.repo_cache_ask(cfg, "app", "amd64", clone, commit)
                self.assertEqual(work.repo_cache_ask(cfg, "other", "amd64", clone, commit), "")
            with mock.patch.object(projects, "load", side_effect=projects.ProjectsError("x")), mock.patch("sys.stdout", new=io.StringIO()):
                self.assertEqual(work.repo_cache_ask(cfg, "app", "amd64", clone, commit), "", "never stops the run")
        self.assertEqual([(e["ecosystem"], e["arch"]) for e in json.loads(line)["entries"]], [("go", "amd64")])


class Lookup(unittest.TestCase):
    def ask(self):
        entries = [{"ecosystem": "go", "dir": ".", "arch": "amd64", "key": "1" * 64}, {"ecosystem": "go", "dir": ".", "arch": "arm64", "key": "2" * 64},
                   {"ecosystem": "pnpm", "dir": "web", "arch": "amd64", "key": "3" * 64}]
        return json.dumps({"repo": "app", "commit": "c" * 40, "entries": entries, "refused": []})

    def environ(self, cfg, **changes):
        return {"AGENT_BROKER_URL": "http://agent-broker.example:8080", "GITHUB_REPOSITORY": f"{cfg.org}/{cfg.control_repo}",
                "REPO_CACHE_ASK": self.ask(), **changes}

    def test_kept_keys_are_announced_and_the_rest_listed_as_missing(self):
        cfg, asked = business_cfg(), []

        def answer(request, max_bytes, timeout):
            body = json.loads(request.data)
            asked.append((request.full_url, body, request.headers.get("Authorization")))
            if body["ecosystem"] == "go":
                return 200, {"found": [{"arch": "amd64", "key": "1" * 64, "sha256": "f" * 64, "bytes": 1234},
                                       {"arch": "amd64", "key": "9" * 64, "sha256": "f" * 64, "bytes": 1}]}   # never asked: left out
            return 200, {"found": []}
        with mock.patch.object(brokerclient, "identity_token", return_value="id-token") as minted:
            line = repo_cache_lookup.announce(self.environ(cfg), cfg, answer=answer)
        # One ask per ecosystem, each with a fresh identity token.
        self.assertEqual(minted.call_count, 2)
        self.assertEqual([(url, body["repo"], body["ecosystem"], len(body["entries"]), auth) for url, body, auth in asked],
                         [("http://agent-broker.example:8080/v1/cache/lookup", "app", "go", 2, "Bearer id-token"),
                          ("http://agent-broker.example:8080/v1/cache/lookup", "app", "pnpm", 1, "Bearer id-token")])
        announced = json.loads(line)
        self.assertEqual(announced["front"], FRONT)
        self.assertEqual(announced["found"], [{"ecosystem": "go", "dir": ".", "arch": "amd64", "key": "1" * 64, "sha256": "f" * 64, "bytes": 1234}])
        self.assertEqual([(e["ecosystem"], e["arch"], e["key"]) for e in announced["missing"]], [("go", "arm64", "2" * 64), ("pnpm", "amd64", "3" * 64)])
        self.assertEqual(repocache.read_announcement(line), announced)
        self.assertIn("not kept: pnpm in web for amd64", repo_cache_lookup.words(line))

    def test_nothing_kept_is_still_announced_all_missing(self):
        cfg = business_cfg()
        with mock.patch.object(brokerclient, "identity_token", return_value="id-token"):
            line = repo_cache_lookup.announce(self.environ(cfg), cfg, answer=lambda request, max_bytes, timeout: (200, {"found": []}))
        self.assertEqual((len(json.loads(line)["found"]), len(json.loads(line)["missing"])), (0, 3))

    def test_no_front_no_broker_another_repository_no_ask_or_a_refusal_is_no_announcement(self):
        cfg = business_cfg()
        nothing = lambda request, max_bytes, timeout: (200, {"found": []})  # noqa: E731
        cases = ((business_cfg(cache_front=""), self.environ(cfg), nothing), (business_cfg(accounts_source="github-secrets"), self.environ(cfg), nothing),
                 (cfg, self.environ(cfg, AGENT_BROKER_URL=""), nothing), (cfg, self.environ(cfg, GITHUB_REPOSITORY="someone/else"), nothing),
                 (cfg, self.environ(cfg, REPO_CACHE_ASK=""), nothing), (cfg, self.environ(cfg), lambda request, max_bytes, timeout: (404, {})),
                 (cfg, self.environ(cfg), lambda request, max_bytes, timeout: (403, {})),
                 (cfg, self.environ(cfg), lambda request, max_bytes, timeout: (503, {})))
        for config_, environ, answer in cases:
            with mock.patch.object(brokerclient, "identity_token", return_value="id-token"), self.assertRaises(repo_cache_lookup.NotDone):
                repo_cache_lookup.announce(environ, config_, answer=answer)

    def test_the_step_never_fails_the_run(self):
        with mock.patch.object(repo_cache_lookup, "announce", side_effect=repo_cache_lookup.NotDone("no ask")), \
                mock.patch("sys.stdout", new=io.StringIO()) as said:
            self.assertEqual(repo_cache_lookup.main(), 0)
        self.assertIn("downloads its dependencies as before", said.getvalue())
        with mock.patch.object(repo_cache_lookup, "announce", side_effect=OSError("x")), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(repo_cache_lookup.main(), 0)


class Workflow(unittest.TestCase):
    def test_the_prepare_job_hands_the_ask_to_the_lookup_job(self):
        with open(os.path.join(ROOT, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("      repo_cache_ask: ${{ steps.prepare.outputs.repo_cache_ask }}\n", text)
        job = text.split("\n  cachelookup:\n", 1)[1].split("\n  ticket:\n", 1)[0]
        self.assertIn("    needs: prepare\n", job)
        self.assertIn("    environment: agents\n", job)
        self.assertIn("needs.prepare.outputs.repo_cache_ask != ''", job)
        self.assertIn("          REPO_CACHE_ASK: ${{ needs.prepare.outputs.repo_cache_ask }}\n", job)
        self.assertIn("        run: python3 scripts/repo_cache_lookup.py\n", job)
        self.assertIn("      repo_cache: ${{ steps.lookup.outputs.repo_cache }}\n", job)
        # No GitHub token and nothing of the repository: no App token, no artifact, no clone.
        for absent in ("create-github-app-token", "GH_TOKEN", "github.token", "download-artifact", "upload-artifact", "work.py"):
            self.assertNotIn(absent, job)


if __name__ == "__main__":
    unittest.main()
