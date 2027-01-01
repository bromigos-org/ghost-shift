"""A company's ghost sandbox, described once and reused (ticket 32;
agentlib/sandboxsnap.py, docs/caches.md "The company's sandbox snapshot").

Each part of the ticket's Done-when, end to end through the same steps the
workflows run: the description builds a snapshot (cache.yml's prepare,
build and scan steps for ecosystem `sandbox`), a run starts from it (the
ledgers job's lookup, the model's job's `start_from`), and a change to the
description, or a new week, is another key that the finish job builds once.
No network: downloads, the broker and the cache front are stand-ins."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

import sandbox_cache  # noqa: E402
import sandbox_lookup  # noqa: E402
from agentlib import brokerclient, depcache, markers, runtime, sandboxsnap  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMMIT = "c" * 40
WHEN = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def tool_tarball() -> bytes:
    """A tool's release: a folder with bin/hello and a link to it, as real releases have."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        script = b"#!/bin/sh\necho hello from the snapshot\n"
        info = tarfile.TarInfo("hello-1.0/bin/hello")
        info.size, info.mode = len(script), 0o755
        archive.addfile(info, io.BytesIO(script))
        link = tarfile.TarInfo("hello-1.0/bin/hi")
        link.type, link.linkname = tarfile.SYMTYPE, "hello"
        archive.addfile(link)
    return out.getvalue()


TARBALL = tool_tarball()
BINARY = b"#!/bin/sh\necho jq stand-in\n"
DOWNLOADS = {"https://downloads.example.org/hello-1.0-linux-amd64.tar.gz": TARBALL, "https://downloads.example.org/jq-linux-amd64": BINARY}


def description_text(setting="4096") -> str:
    return f"""# The company's sandbox
hosts: [registry.npmjs.org, proxy.golang.org]
env:
  NODE_OPTIONS: "--max-old-space-size={setting}"
secrets: [NPM_TOKEN]
tools:
  hello:
    unpack: tar.gz
    bin: [hello-1.0/bin]
    amd64:
      url: https://downloads.example.org/hello-1.0-linux-amd64.tar.gz
      sha256: {hashlib.sha256(TARBALL).hexdigest()}
  jq:
    amd64:
      url: https://downloads.example.org/jq-linux-amd64
      sha256: {hashlib.sha256(BINARY).hexdigest()}
setup: ["mkdir -p etc && echo ready > etc/motd"]
"""


def get(url):
    return DOWNLOADS[url]


class Description(unittest.TestCase):
    def test_it_reads_strictly_and_canonically(self):
        d = sandboxsnap.parse(description_text())
        self.assertEqual(d["hosts"], ["proxy.golang.org", "registry.npmjs.org"])
        self.assertEqual(d["env"], {"NODE_OPTIONS": "--max-old-space-size=4096"})
        self.assertEqual(d["secrets"], ["NPM_TOKEN"])
        self.assertEqual(d["tools"]["jq"]["bin"], ["jq"])
        self.assertNotIn("arm64", sandboxsnap.for_arch(d, "arm64")["tools"].get("jq", {}))
        for bad, why in (("other: 1\n", "only hosts"), ("env:\n  PATH: /x\n", "not a setting"), ("env:\n  GH_TOKEN: x\n", "not a setting"),
                         ("secrets: [npm-token=abc]\n", "names only"), ("tools:\n  x:\n    amd64:\n      url: http://a.example/x\n      sha256: " + "a" * 64 + "\n",
                                                                       r"url \(https\)"),
                         ("tools:\n  x:\n    unpack: zip\n    amd64:\n      url: https://a.example/x\n      sha256: " + "a" * 64 + "\n", "file or tar.gz"),
                         ("tools:\n  x:\n    unpack: tar.gz\n    bin: [../up]\n    amd64:\n      url: https://a.example/x\n      sha256: " + "a" * 64 + "\n", "bin")):
            with self.subTest(bad=bad), self.assertRaisesRegex(sandboxsnap.Refused, why):
                sandboxsnap.parse(bad)

    def test_a_change_or_a_new_week_is_another_key(self):
        d = sandboxsnap.parse(description_text())
        week = sandboxsnap.week(WHEN)
        self.assertEqual(week, "2026-W50")
        same = sandboxsnap.key(sandboxsnap.parse(description_text()), "amd64", week)
        self.assertEqual(sandboxsnap.key(d, "amd64", week), same, "the same description, the same key")
        self.assertNotEqual(sandboxsnap.key(sandboxsnap.parse(description_text("8192")), "amd64", week), same, "a changed setting")
        self.assertNotEqual(sandboxsnap.key(d, "amd64", sandboxsnap.week(WHEN + timedelta(days=7))), same, "a new week")
        self.assertNotEqual(sandboxsnap.key(d, "arm64", week), same, "another architecture")


class Steps:
    """cache.yml's prepare, build and scan steps for ecosystem `sandbox`, run
    as the workflow runs them, in a checkout holding `text` as sandbox.yml."""

    def __init__(self, case, text):
        self.temp = tempfile.mkdtemp()
        case.addCleanup(shutil.rmtree, self.temp, True)
        self.checkout = os.path.join(self.temp, "checkout")
        for name in sandbox_cache.CONTROL_FILES:
            os.makedirs(os.path.dirname(os.path.join(self.checkout, name)), exist_ok=True)
            shutil.copy(os.path.join(ROOT, name), os.path.join(self.checkout, name))
        with open(os.path.join(self.checkout, sandboxsnap.FILE), "w", encoding="utf-8") as handle:
            handle.write(text)
        self.outputs = os.path.join(self.temp, "outputs")
        self.env = {"ECOSYSTEM": "sandbox", "TARGET_REPO": "agents", "LOCK_DIR": ".", "CACHE_ARCH": "amd64", "GITHUB_REPOSITORY": "example-org/agents",
                    "GITHUB_REPOSITORY_OWNER": "example-org", "GITHUB_SHA": COMMIT, "RUNNER_TEMP": self.temp, "GITHUB_OUTPUT": self.outputs, "GH_TOKEN": ""}

    def step(self, name):
        cwd = os.getcwd()
        os.chdir(self.checkout)
        try:
            with mock.patch.dict(os.environ, self.env), mock.patch("sys.stdout", new=io.StringIO()), \
                    mock.patch.object(sandboxsnap, "_get", get), mock.patch.object(sandboxsnap, "week", lambda now=None: "2026-W50"):
                return getattr(sandbox_cache, name)()
        finally:
            os.chdir(cwd)

    def output(self, name):
        with open(self.outputs, encoding="utf-8") as handle:
            return [line.split("=", 1)[1].strip() for line in handle if line.startswith(name + "=")][-1]

    def built(self):
        """prepare, build, scan: (the plan's key, the archive, its manifest)."""
        for name in ("prepare", "build", "scan"):
            assert self.step(name) == 0, name
        with tarfile.open(os.path.join(self.temp, "cache-ok.tar")) as bundle:
            manifest = json.loads(bundle.extractfile("manifest.json").read())
            archive = bundle.extractfile("store.tar.zst").read()
        return self.output("key"), archive, manifest


class DescriptionBuildsASnapshot(unittest.TestCase):
    def test_the_description_builds_a_checked_snapshot(self):
        key, archive, manifest = Steps(self, description_text()).built()
        self.assertEqual(key, sandboxsnap.key(sandboxsnap.parse(description_text()), "amd64", "2026-W50"))
        self.assertEqual((manifest["ecosystem"], manifest["key"], manifest["toolchain"], manifest["repo"]), ("sandbox", key, "sandbox@2026-W50", "agents"))
        self.assertEqual(manifest["sha256"], hashlib.sha256(archive).hexdigest())
        with tarfile.open(fileobj=depcache.zstd_stored_reader(io.BytesIO(archive)), mode="r|") as members:
            names = {m.name: m for m in members}
        self.assertIn("sandbox/tools/hello/hello-1.0/bin/hello", names)
        self.assertTrue(names["sandbox/tools/hello/hello-1.0/bin/hi"].isfile(), "a link inside the snapshot becomes a copy")
        self.assertIn("sandbox/tools/jq/jq", names)
        self.assertIn("sandbox/etc/motd", names, "the setup step ran")
        self.assertIn("sandbox/sandbox.json", names)

    def test_a_download_that_does_not_match_its_pin_builds_nothing(self):
        steps = Steps(self, description_text().replace(hashlib.sha256(BINARY).hexdigest(), "b" * 64))
        self.assertEqual(steps.step("prepare"), 0)
        self.assertEqual(steps.step("build"), 1)

    def test_only_this_repositorys_own_description(self):
        steps = Steps(self, description_text())
        steps.env["TARGET_REPO"] = "another"
        self.assertEqual(steps.step("prepare"), 1)

    def test_a_snapshot_that_says_it_is_another_is_not_published(self):
        snapshot = os.path.join(tempfile.mkdtemp(), "x")
        self.addCleanup(shutil.rmtree, os.path.dirname(snapshot), True)
        d = sandboxsnap.parse(description_text())
        top = sandboxsnap.build(d, "amd64", "2026-W50", snapshot, get=get)
        with open(os.path.join(top, "sandbox.json"), encoding="utf-8") as handle:
            said = json.load(handle)
        sandboxsnap.check_built(said, said["key"])
        for change in ({"key": "e" * 64}, {"path": ["../../bin"]}, {"env": {"LD_PRELOAD": "/x.so"}}):
            with self.subTest(change=change), self.assertRaises(sandboxsnap.Refused):
                sandboxsnap.check_built({**said, **change}, said["key"])


class Broker:
    """The broker's lookup over the keys it keeps: {key: sha256}."""
    def __init__(self):
        self.kept = {}

    def answer(self, request, max_bytes, timeout):
        body = json.loads(request.data)
        assert body["ecosystem"] == "sandbox"
        return 200, {"found": [{"arch": e["arch"], "key": e["key"], "sha256": self.kept[e["key"]], "bytes": 1} for e in body["entries"] if e["key"] in self.kept]}


class ARunStartsFromIt(unittest.TestCase):
    def setUp(self):
        self.control = FakeGitHub()
        self.control.run_ledger()
        self.cfg = fx.cfg()
        patcher = mock.patch.object(runtime, "now", lambda: NOW)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def announce(self, text, broker, now=WHEN):
        with open(os.path.join(self.root, sandboxsnap.FILE), "w", encoding="utf-8") as handle:
            handle.write(text)
        cfg = mock.Mock(org="example-org", control_repo="agents", cache_front="http://sandbox-cache-front.example:8080", accounts_source="broker")
        environ = {"AGENT_BROKER_URL": "http://agent-broker.example:8080", "GITHUB_REPOSITORY": "example-org/agents"}
        with mock.patch.object(brokerclient, "identity_token", return_value="id-token"):
            return sandbox_lookup.announce(environ, cfg, root=self.root, now=now, answer=broker.answer)

    def start(self, announced, archive, machine="x86_64"):
        where = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, where, True)
        asked = []

        def fetch(url, path):
            asked.append(url)
            with open(path, "wb") as handle:
                handle.write(archive)
            return hashlib.sha256(archive).hexdigest()
        env, lines = sandboxsnap.start_from(announced, where, machine=machine, base_path="/usr/bin:/bin", fetch=fetch)
        return env, lines, asked

    def test_a_run_starts_from_the_snapshot_and_a_change_rebuilds_it(self):
        broker = Broker()
        # No snapshot kept yet: the run starts as before, and the finish job starts its build once.
        first = self.announce(description_text(), broker)
        data = json.loads(first)
        self.assertEqual(data["found"], [])
        (missing,) = [e for e in data["missing"] if e["arch"] == "amd64"]
        sent = sandbox_lookup.rebuild(self.control, self.cfg, first, "lane-amd64", "main", NOW, 4242)
        self.assertIn(missing["key"], [e["key"] for e in sent])
        self.assertIn(("dispatch", "cache.yml", "main", {"repo": "agents", "ecosystem": "sandbox", "dir": ".", "arch": "amd64", "runner": "lane-amd64"}),
                      self.control.did("dispatch"))
        comment = [c for c in self.control.did("comment") if f"key={missing['key']}" in c[3]][0]
        self.assertIn("agent-cache-build repo=agents ecosystem=sandbox dir=. arch=amd64", comment[3])
        # A second run before the build is kept sends nothing again.
        for c in self.control.did("comment"):
            self.control.comment_map[(CONTROL, 3)].append({"body": c[3], "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5), "id": 7})
        self.assertEqual(sandbox_lookup.rebuild(self.control, self.cfg, first, "lane-amd64", "main", NOW, 4243), [])
        # cache.yml builds it (the same steps), the broker keeps it: the next run starts from it.
        key, archive, _manifest = Steps(self, description_text()).built()
        self.assertEqual(key, missing["key"])
        broker.kept[key] = hashlib.sha256(archive).hexdigest()
        kept = self.announce(description_text(), broker)
        self.assertEqual([e["key"] for e in json.loads(kept)["found"] if e["arch"] == "amd64"], [key])
        env, lines, asked = self.start(kept, archive)
        self.assertEqual(asked, [f"http://sandbox-cache-front.example:8080/agents/sandbox/amd64/{key}/{broker.kept[key]}.tar.zst"])
        self.assertEqual(env["NODE_OPTIONS"], "--max-old-space-size=4096")
        tools = env["PATH"].split(":")
        self.assertTrue(tools[0].endswith("sandbox/tools/hello/hello-1.0/bin") and tools[1].endswith("sandbox/tools/jq"))
        self.assertEqual(tools[-2:], ["/usr/bin", "/bin"])
        hello = subprocess.run([os.path.join(tools[0], "hello")], capture_output=True, text=True, check=True).stdout
        self.assertEqual(hello, "hello from the snapshot\n")
        self.assertIn("started from the company's snapshot", lines[-1])
        # The description changes: another key, not kept. The run still starts from... nothing of the old
        # description (its key is not asked), and the finish job builds the new one.
        changed = self.announce(description_text("8192"), broker)
        data = json.loads(changed)
        self.assertEqual([e for e in data["found"] if e["arch"] == "amd64"], [])
        (new,) = [e for e in data["missing"] if e["arch"] == "amd64"]
        self.assertNotEqual(new["key"], key)
        self.assertIn(new["key"], [e["key"] for e in sandbox_lookup.rebuild(self.control, self.cfg, changed, "lane-amd64", "main", NOW, 4244)])

    def test_a_new_week_starts_from_last_weeks_while_this_weeks_is_built(self):
        broker = Broker()
        key, archive, _manifest = Steps(self, description_text()).built()
        broker.kept[key] = hashlib.sha256(archive).hexdigest()
        later = self.announce(description_text(), broker, now=WHEN + timedelta(days=7))
        data = json.loads(later)
        (found,) = [e for e in data["found"] if e["arch"] == "amd64"]
        self.assertEqual((found["key"], found["week"]), (key, "2026-W50"))
        self.assertTrue([e for e in data["missing"] if e["arch"] == "amd64"], "this week's is built by the finish job")
        env, _lines, _asked = self.start(later, archive)
        self.assertIn("NODE_OPTIONS", env)

    def test_anything_less_starts_as_before(self):
        broker = Broker()
        key, archive, _manifest = Steps(self, description_text()).built()
        broker.kept[key] = hashlib.sha256(archive).hexdigest()
        kept = self.announce(description_text(), broker)
        for text, archive_bytes, machine, said in (("", archive, "x86_64", "no snapshot announced"), ("{}", archive, "x86_64", "not one"),
                                                    (kept, archive + b"x", "x86_64", "not the one announced"),
                                                    (kept, archive, "aarch64", "no snapshot kept for arm64")):
            with self.subTest(said=said):
                where = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, where, True)
                env, lines = sandboxsnap.start_from(text, where, machine=machine,
                                                    fetch=lambda url, path, b=archive_bytes: (open(path, "wb").write(b), hashlib.sha256(b).hexdigest())[1])
                self.assertEqual(env, {})
                self.assertIn(said, " ".join(lines))
                self.assertFalse(os.path.exists(os.path.join(where, "sandbox")))

    def test_no_description_or_no_broker_announces_nothing(self):
        with self.assertRaisesRegex(sandbox_lookup.NotDone, "no sandbox.yml"):
            sandbox_lookup.announce({}, mock.Mock(cache_front="http://f.example:8080", accounts_source="broker"), root=self.root)
        with mock.patch.dict(os.environ, {"SANDBOX_SNAPSHOT": ""}), mock.patch("sys.stdout"):
            self.assertEqual(sandbox_lookup.main(["x", "rebuild"]), 0)


class Wiring(unittest.TestCase):
    def test_the_workflows_carry_it(self):
        with open(os.path.join(ROOT, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            work = handle.read()
        for line in ("run: python3 scripts/sandbox_lookup.py\n", "AGENT_SANDBOX_SNAPSHOT: ${{ needs.prepare.outputs.sandbox_snapshot }}",
                     "sandbox_snapshot: ${{ needs.ledgers.outputs.sandbox_snapshot }}", "run: python3 scripts/sandbox_lookup.py rebuild"):
            self.assertIn(line, work)
        with open(os.path.join(ROOT, ".github", "workflows", "cache.yml"), encoding="utf-8") as handle:
            self.assertIn("inputs.ecosystem != 'pip' && inputs.ecosystem != 'sandbox'", handle.read())
        import importlib.util
        spec = importlib.util.spec_from_file_location("broker_cache", os.path.join(ROOT, "broker", "cache.py"))
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict("sys.modules", {"broker_cache": module}):
            spec.loader.exec_module(module)
        self.assertIn("sandbox", module.ECOSYSTEMS)
        self.assertIn("scripts/agentlib/sandboxsnap.py", sandbox_cache.CONTROL_FILES)


if __name__ == "__main__":
    unittest.main()
