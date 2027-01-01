"""The engine's images into the lab's store (.forgejo/lab_publish.py and .forgejo/workflows/lab-images-publish.yml): only main's run
publishes, it builds what the store lacks, each image as GitHub builds it, and the tag comes last. Who may write is the store's rule,
tried on a real forge and store in the lab repository (helm/lab-images/tests/identity_proof.py)."""
from __future__ import annotations

import gzip
import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / ".forgejo" / "lab_publish.py"
WORKFLOW = ROOT / ".forgejo" / "workflows" / "lab-images-publish.yml"
if FILE.exists():
    spec = importlib.util.spec_from_file_location("lab_publish", FILE)
    lp = importlib.util.module_from_spec(spec)
    path = list(sys.path)
    spec.loader.exec_module(lp)
    sys.path[:] = path
sha = lambda data: "sha256:" + hashlib.sha256(data).hexdigest()


class FakeStore(http.server.BaseHTTPRequestHandler):
    """Zot, as far as a publisher sees it: `create` and no `update`, so a tag is written once."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def answer(self, code, body=b"", **headers):
        self.send_response(code)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        held, path = self.server, self.path.partition("?")[0]
        if path.endswith("/tags/list"):
            image = path[len("/v2/engine/"):-len("/tags/list")]
            tags = [t for i, t in held.manifests if i == image and not t.startswith("sha256:")]
            return self.answer(200, json.dumps({"tags": tags}).encode()) if any(i == image for i, _ in held.manifests) else self.answer(404)
        image, kind, name = path[len("/v2/engine/"):].rsplit("/", 2)
        body = held.manifests.get((image, name)) if kind == "manifests" else held.blobs.get((image, name))
        self.answer(404) if body is None else self.answer(200, body)

    do_HEAD = do_GET

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Authorization") != "Bearer good":
            return self.answer(401)
        self.answer(202, Location=f"http://elsewhere:1{self.path}7?state=x")

    def do_PUT(self):
        held, body, (path, _, query) = self.server, self.rfile.read(int(self.headers["Content-Length"])), self.path.partition("?")
        held.log.append(path)
        if self.headers.get("Authorization") != "Bearer good":
            return self.answer(401)
        image, name = re.split("/blobs/uploads/|/manifests/", path[len("/v2/engine/"):])[0], path.split("/")[-1]
        if "/uploads/" in path:
            digest = query.rpartition("digest=")[2]
            if sha(body) != digest or "state=x" not in query:
                return self.answer(400)
            held.blobs[image, digest] = body
        else:
            node = json.loads(body)
            if (image, name) in held.manifests and not name.startswith("sha256:"):
                return self.answer(403)
            parts = [(held.manifests, part) for part in node["manifests"]] if "manifests" in node else [(held.blobs, part) for part in [node["config"], *node["layers"]]]
            if any((image, part["digest"]) not in where for where, part in parts) or name.startswith("sha256:") and name != sha(body):
                return self.answer(400)
            held.manifests[image, name] = body
        self.answer(201)


@unittest.skipUnless(FILE.exists(), "a business's copy without the lab forge's workflows")
class Workflow(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text()
        self.code = re.sub(r"(?m)^\s*#.*$", "", self.text)

    def test_only_mains_push_starts_it_and_no_secret_is_in_it(self):
        self.assertEqual(lp.li.block(self.code, "on", 0).split(), ["push:", "branches:", "[main]"])
        for word in ("secrets.", "docker login", "docker push", "password", "permissions:", "uses:", "pull_request", "workflow_dispatch", "ghcr.io"):
            self.assertNotIn(word, self.code)
        self.assertIn("  group: lab-images-publish\n  cancel-in-progress: false\n", self.code)

    def test_what_the_store_and_the_pin_bot_read(self):
        # The store's rule names this file, the bot this title and "Publish (<image>)" (the lab repository's identities, scripts/pins).
        self.assertEqual(WORKFLOW.name, "lab-images-publish.yml")
        self.assertRegex(self.code, r"(?m)^name: Publish lab images$")
        which, publish = (lp.li.block(lp.li.block(self.code, "jobs", 0), key, 2) for key in ("which", "publish"))
        self.assertIn("    name: Which images this changes\n", which)
        self.assertIn("    name: Publish\n    needs: which\n    strategy:\n      fail-fast: false\n      matrix:\n        image: ${{ fromJSON(needs.which.outputs.images) }}\n", publish)
        self.assertIn("    enable-openid-connect: true\n", publish)
        files = lp.li.block(lp.li.block(self.code, "jobs", 0), "files", 2)
        self.assertIn("    name: Keep files\n    needs: which\n    strategy:\n      matrix:\n        for: ${{ fromJSON(needs.which.outputs.files) }}\n    runs-on: lab-candidate-amd64\n", files)
        self.assertNotIn("enable-openid-connect", which, "it only reads")
        self.assertEqual(self.code.count("enable-openid-connect"), 2)
        # A skipped job takes a machine all the same, and a working copy has none of these.
        self.assertNotRegex(self.code, r"(?m)^\s+(- )?if:")
        self.assertIn("    runs-on: ${{ vars.WORKING_COPY && 'lab-amd64' || 'lab-candidate-amd64' }}\n", which)
        for workflow in WORKFLOW.parent.glob("*.yml"):
            for picked in re.findall(r"(?m)^\s*runs-on:(.*)$", workflow.read_text()):
                self.assertNotRegex(picked, r"\b(github|forge|forgejo|gitea)\.", f"{workflow.name}: empty while the forge picks a runner, so the job waits for one that isn't there")
        self.assertIn("    runs-on: lab-candidate-amd64\n", publish)
        for image in re.findall(r"(?m)^ +image: (\S+@.+)$", self.code):
            self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")

    def test_each_image_is_built_as_github_builds_it(self):
        found = {}
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            text = path.read_text()
            build = re.search(r"docker build --pull((?:.*\\\n)*.*)\n", lp.li.block(lp.li.block(text, "jobs", 0), "publish", 2))
            if not build:
                continue
            name = re.search(r'image="ghcr\.io/\$\{OWNER,,\}/([a-z-]+)"', text)[1]
            words = shlex.split(build[1].replace("\\\n", " "))
            dockerfile = words[words.index("-f") + 1] if "-f" in words else words[-1] + "/Dockerfile"
            context = [w for i, w in enumerate(words) if not w.startswith("-") and words[i - 1] not in ("-f", "-t", "--label")]
            found[name] = (path.stem, dockerfile, context[0])
        self.assertEqual(found, lp.IMAGES)
        for file, _, _ in lp.IMAGES.values():
            self.assertTrue(lp.li.paths(file, "push"))

    def test_a_working_copy_publishes_nothing(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch("builtins.print"), \
                mock.patch.dict(os.environ, {"GITHUB_REPOSITORY_OWNER": "acme-work", "GITHUB_OUTPUT": folder + "/out"}):
            self.assertEqual(lp.main(["which"]), 0)
            self.assertEqual(Path(folder, "out").read_text(), "images=[]\nfiles=[]\n")


@unittest.skipUnless(FILE.exists(), "a business's copy without the lab forge's workflows")
class Publish(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeStore)
        self.server.blobs, self.server.manifests, self.server.log = {}, {}, []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.ran = []
        self.commit = "c" * 40
        env = mock.patch.dict(os.environ, {"GITHUB_SHA": self.commit, "LAB_STORE_URL": self.url, "GITHUB_SERVER_URL": "http://forge", "GITHUB_REPOSITORY": "acme/agents", "RUNNER_TEMP": folder.name})
        env.start()
        self.addCleanup(env.stop)

    def archive(self, path, layers=(b"plain layer", gzip.compress(b"packed", mtime=0), b"\x28\xb5\x2f\xfdzstd"), extra=()):
        """As `docker save` writes it: an index, maybe of indexes, and the builder's own record beside the image."""
        blobs, put = {}, lambda data: (blobs.update({sha(data): data}), {"digest": sha(data), "size": len(data)})[1]
        config = put(b'{"config":{}}')
        manifest = put(json.dumps({"schemaVersion": 2, "config": config, "layers": [put(x) for x in layers]}).encode())
        record = put(b'{"record":1}')
        inner = put(json.dumps({"manifests": [{**manifest, "platform": {"os": "linux", "architecture": "amd64"}}, {**record, "platform": {"os": "unknown", "architecture": "unknown"}}, *extra]}).encode())
        with tarfile.open(path, "w") as out:
            for name, data in [("index.json", json.dumps({"manifests": [inner]}).encode()), *((f"blobs/sha256/{d[7:]}", b) for d, b in blobs.items())]:
                member = tarfile.TarInfo(name)
                member.size = len(data)
                out.addfile(member, io.BytesIO(data))

    def run_docker(self, *args, **_):
        self.ran.append([str(a) for a in args])
        if args[1] == "save":
            self.archive(args[args.index("-o") + 1])
        if args[1] == "run" and self.broken:
            raise lp.subprocess.CalledProcessError(1, "docker run")
        return mock.Mock(stdout='["/usr/bin/python3","/app/lead.py"]')

    def publish(self, broken=False, proof="good"):
        self.broken = broken
        with mock.patch.object(lp, "run", self.run_docker), mock.patch.object(lp, "proofs", lambda: lambda: proof), mock.patch("builtins.print") as said:
            lp.publish("agent-lead")
        return " ".join(str(call.args[0]) for call in said.call_args_list)

    def test_it_is_started_and_the_tag_comes_last(self):
        said = self.publish()
        self.assertEqual([c[1] for c in self.ran], ["build", "inspect", "run", "save"])
        self.assertLess({"--pull", "--no-cache"}, set(self.ran[0]))   # nothing a job before it left can be in the image
        self.assertEqual(self.ran[2][-4:], ["agent-lead:build", "-c", lp.START, "/app/lead.py"])
        self.assertIn(f"org.opencontainers.image.revision={self.commit}", self.ran[0])
        self.assertIn("org.opencontainers.image.source=http://forge/acme/agents", self.ran[0])
        body = self.server.manifests["agent-lead", f"sha-{self.commit}"]
        self.assertEqual(self.server.log[-2:], [f"/v2/engine/agent-lead/manifests/{sha(body)}", f"/v2/engine/agent-lead/manifests/sha-{self.commit}"])
        self.assertIn(f"::notice title=lab-pin::engine/agent-lead:sha-{self.commit}@{sha(body)}", said)
        plain, packed, zstd = json.loads(body)["layers"]
        self.assertEqual(gzip.decompress(self.server.blobs["agent-lead", plain["digest"]]), b"plain layer")
        self.assertEqual([x["mediaType"].rpartition("+")[2] for x in (plain, packed, zstd)], ["gzip", "gzip", "zstd"])
        for part in (plain, packed, zstd):
            self.assertEqual(part["size"], len(self.server.blobs["agent-lead", part["digest"]]))

    def test_one_that_does_not_start_leaves_nothing(self):
        with self.assertRaises(lp.subprocess.CalledProcessError):
            self.publish(broken=True)
        self.assertEqual((self.server.log, self.server.manifests), ([], {}))

    def test_a_tag_that_is_there_is_left_alone(self):
        self.publish()
        before, self.ran = dict(self.server.manifests), []
        self.assertIn("is there already", self.publish())
        self.assertEqual((self.ran, self.server.manifests), ([], before))

    def test_a_store_that_refuses_the_proof_is_a_failure(self):
        with self.assertRaisesRegex(lp.Refused, "401"):
            self.publish(proof="a candidate's")
        self.assertEqual((self.server.blobs, self.server.manifests), ({}, {}))

    def test_two_images_in_one_archive_are_refused(self):
        self.archive(self.folder / "x.tar", extra=[{"digest": "sha256:" + "0" * 64, "platform": {"os": "linux", "architecture": "arm64"}}])
        with self.assertRaisesRegex(lp.Refused, "2 images"):
            lp.packed(self.folder / "x.tar", self.folder / "x")

    def test_a_proof_is_asked_again_before_it_ends(self):
        now, asked = [1000], []

        def ask():
            asked.append(now[0])
            return "x." + lp.base64.urlsafe_b64encode(json.dumps({"exp": now[0] + 600}).encode()).decode().rstrip("=") + f".{now[0]}"
        proof = lp.proofs(ask, lambda: now[0])
        first = proof()
        now[0] += 400
        self.assertEqual(proof(), first)
        now[0] += 30
        self.assertNotEqual(proof(), first)
        self.assertEqual(asked, [1000, 1430])

    def test_which_builds_what_changed_since_the_store_has_it(self):
        history = ["3" * 40, "2" * 40, "1" * 40]
        changed = {"1" * 40: "a/x\0", "2" * 40: "other\0", "3" * 40: ""}
        answers = lambda *a: "\n".join(history) if a[0] == "rev-list" else changed[a[4]]
        table = {"a": ["a/**"], "b": ["b/**"]}
        for has, builds in (({}, [True, True]), ({"a": 1, "b": 1}, [True, False]), ({"a": 2, "b": 1}, [False, False]), ({"a": 3, "b": 9}, [False, True])):
            self.server.manifests = {(image, f"sha-{str(n) * 40}"): b"{}" for image, n in has.items()}
            with mock.patch.object(lp.li, "git", answers):
                self.assertEqual(list(lp.needed(lp.Store(self.url), table)[0].values()), builds, has)
        changed["3" * 40] = ".forgejo/lab_publish.py\0"
        self.server.manifests = {("a", "sha-" + "3" * 40): b"{}", ("b", "sha-" + "3" * 40): b"{}"}
        with mock.patch.object(lp.li, "git", answers):
            self.assertEqual(list(lp.needed(lp.Store(self.url), table)[0].values()), [True, True])
        with mock.patch.object(lp.li, "git", lambda *a: None), self.assertRaises(lp.Refused):
            lp.needed(lp.Store(self.url), table)


    def test_a_release_from_github_is_kept_once_and_then_read_from_the_store(self):
        root, files = self.folder, lp.lab_files
        good = b"a release"
        pin = hashlib.sha256(good).hexdigest()
        (root / "desk").mkdir()
        (root / "desk/Dockerfile").write_text(f"ARG V=1\nADD --checksum=sha256:{pin} \\\n    https://github.com/a/b/v${{V}}.zip /tmp/b\nARG GEIST_FROM=https://github.com/a/geist.zip\n")
        (root / "desk/ensure-desk.sh").write_text(f'GEIST_SHA256="{"0" * 64}"\n')
        written, asked = (root / "desk/Dockerfile").read_text(), []

        def fetch(url):
            asked.append(url)
            return io.BytesIO(good)

        store = lp.Store(self.url, lambda: "good")
        with mock.patch("builtins.print"):
            self.assertEqual(files.use(store, root, ["desk/Dockerfile"]), {})
            self.assertEqual((root / "desk/Dockerfile").read_text(), written, "the store has nothing: GitHub's stay")
            for _ in range(2):
                with self.assertRaisesRegex(SystemExit, "is not the pinned"):
                    files.keep(store, "desk/Dockerfile", root, fetch)
            # The first is kept, once; the second is not what its pin says, and goes nowhere.
            self.assertEqual(asked, ["https://github.com/a/b/v1.zip", "https://github.com/a/geist.zip", "https://github.com/a/geist.zip"])
            self.assertEqual([name for image, name in self.server.manifests if image == files.HELD], [f"file-{pin}"], "not sha256-: the store's standby never gets such a tag")
            self.assertEqual(files.use(store, root, ["desk/Dockerfile"]), {})
            address = f"{self.url}/v2/engine/files/blobs/sha256:{pin}"
            self.assertEqual((root / "desk/Dockerfile").read_text(), written.replace("https://github.com/a/b/v${V}.zip", address))
            self.server.blobs[files.HELD, "sha256:" + "0" * 64] = b""
            self.assertEqual(files.use(store, root, ["desk/Dockerfile"]), {"GEIST_FROM": f"{self.url}/v2/engine/files/blobs/sha256:{'0' * 64}"})
            # A store that is away changes nothing.
            self.assertEqual(files.use(lp.Store("http://127.0.0.1:9"), ROOT, ["deskview/Dockerfile"]), {})

    def test_what_the_lab_repositorys_check_needs_is_kept_and_checked_by_its_pin(self):
        """Its tools by their SHA-256, and a repository as one commit, which whoever reads it checks by the commit alone."""
        files, repository = lp.lab_files, self.folder / "theirs"
        git = lambda *a, **more: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x.invalid", *map(str, a)], check=True, capture_output=True, text=True, **more).stdout.strip()
        git("init", "-q", repository)
        for text in ("before", "now"):
            (repository / "file").write_text(text)
            git("-C", repository, "add", ".")
            git("-C", repository, "commit", "-qm", text)
        commit, url = git("-C", repository, "rev-parse", "HEAD"), repository.as_uri()
        good, address = b"a tool", "https://github.com/a/tool.tar.gz"
        pin = hashlib.sha256(good).hexdigest()
        (self.folder / ".forgejo").mkdir()
        (self.folder / ".forgejo/lab_check_files.json").write_text(json.dumps({"files": {address: pin}, "repositories": {url: commit}}))
        store = lp.Store(self.url, lambda: "good")
        self.assertEqual(files.lacks(store, self.folder), [f"files:file-{pin}", f"files:git-{commit}"])
        with mock.patch("builtins.print"):
            with self.assertRaisesRegex(SystemExit, "is not the pinned"):
                files.keep_file(store, pin, address, lambda _: io.BytesIO(b"another"))
            files.keep_file(store, pin, address, lambda _: io.BytesIO(good))
            for _ in range(2):
                files.keep_repository(store, url, commit)
        self.assertEqual(files.lacks(store, self.folder), [])
        layer = json.loads(self.server.manifests[files.HELD, f"git-{commit}"])["layers"][0]["digest"]
        read = self.folder / "read"
        git("init", "-q", "--bare", read)
        subprocess.run(["git", f"--git-dir={read}", "index-pack", "--stdin"], input=self.server.blobs[files.HELD, layer], check=True, capture_output=True)
        self.assertEqual(git(f"--git-dir={read}", "show", f"{commit}:file"), "now")
        with self.assertRaises(subprocess.CalledProcessError):
            git(f"--git-dir={read}", "cat-file", "-e", f"{commit}^")

    def test_a_base_image_is_kept_whole_under_its_own_digest(self):
        """From a registry that asks for a token, and with one wrong byte not at all."""
        files, held = lp.lab_files, {}
        put = lambda body: (held.update({sha(body): body}), {"digest": sha(body), "size": len(body)})[1]
        one = lambda name: put(json.dumps({"mediaType": "application/vnd.oci.image.manifest.v1+json", "config": put(b'{"c":"%s"}' % name), "layers": [put(name + b" layer")]}).encode())
        digest = put(json.dumps({"mediaType": lp.INDEX, "manifests": [one(b"amd64"), one(b"arm64")]}, indent=2).encode())["digest"]
        (self.folder / ".forgejo").mkdir()
        (self.folder / ".forgejo/lab_check_files.json").write_text('{"files": {}, "repositories": {}}')
        (self.folder / "a").mkdir()
        (self.folder / "a/Dockerfile").write_text(f"# FROM quay.io/old/one@{digest}\nFROM python:3@{digest}\nARG X=ghcr.io/x/y:1.2@{digest}\nFROM ${{X}}\nFROM docker.io/library/a@{digest}\n")
        self.assertEqual(files.bases(self.folder), [("ghcr.io", "x/y", digest)])
        asked = []

        def registry(request):
            if isinstance(request, str):
                asked.append(request)
                return io.BytesIO(b'{"token": "t"}')
            self.assertNotIn("Authorization", request.headers, "it would go on to the host a layer sits on")
            if request.unredirected_hdrs.get("Authorization") != "Bearer t":
                raise files.urllib.error.HTTPError(request.full_url, 401, "", {"WWW-Authenticate": 'Bearer realm="https://ghcr.io/token",service=ghcr.io,scope="repository:x/y:pull"'}, None)
            return io.BytesIO(held[request.full_url.rpartition("/")[2]])
        store, tag = lp.Store(self.url, lambda: "good"), f"pin-{digest[7:23]}"
        self.assertEqual(files.lacks(store, self.folder), [f"base/ghcr.io/x/y:{tag}"])
        right, wrong = held[sha(b"arm64 layer")], b"another layer"
        with mock.patch("builtins.print"):
            held[sha(b"arm64 layer")] = wrong
            with self.assertRaisesRegex(SystemExit, "came for"):
                files.keep_base(store, "ghcr.io", "x/y", digest, registry)
            self.assertIsNone(store.digest("base/ghcr.io/x/y", tag), "half an image has no tag")
            held[sha(b"arm64 layer")] = right
            files.keep_base(store, "ghcr.io", "x/y", digest, registry)
        self.assertEqual(asked[0], "https://ghcr.io/token?service=ghcr.io&scope=repository:x/y:pull")
        self.assertEqual(files.lacks(store, self.folder), [])
        self.assertEqual({name for _, name in self.server.manifests} | {name for _, name in self.server.blobs}, set(held) - {digest} | {tag})
        self.assertEqual(store.digest("base/ghcr.io/x/y", tag), digest)

    def test_every_image_from_another_registry_is_known(self):
        """One without a digest, or written in a way `bases` doesn't see, would come from outside at every build."""
        named = set()
        for path in ROOT.glob("*/Dockerfile"):
            for line in re.findall(r"(?m)^(?:FROM|ARG|COPY --from=).*", path.read_text()):
                named |= set(re.findall(r"\b(?:[\w-]+\.)+(?:io|org|com|dev|net)/[\w./-]+?(?=[:@\s])", line)) if "://" not in line else set()
        self.assertEqual(named, {f"{host}/{name}" for host, name, _ in lp.lab_files.bases()})
        self.assertIn("gcr.io/distroless/python3-debian13", named)

    def test_no_image_comes_near_dockers_limit_of_layers(self):
        """overlay2 starts no container from an image with more than 127 layers. Python's base image has 48 of them, and each COPY,
        ADD and RUN of the last stage adds one: the session store had 80 on 2026-12-28, was built, and could not be started."""
        for image, (_, dockerfile, _) in lp.IMAGES.items():
            stages = re.split(r"(?m)^FROM ", (ROOT / dockerfile).read_text(encoding="utf-8"))[1:]
            named = {found[1]: stage for stage in stages if (found := re.match(r"\S+ AS (\S+)", stage))}
            adds, stage = 0, stages[-1]
            while stage:                               # a stage built on one of the file's own has that one's layers too
                adds += len(re.findall(r"(?m)^(?:COPY|ADD|RUN) ", stage))
                stage = named.get(stage.split()[0])
            self.assertLessEqual(adds, 60, f"{image}: gather its files in a stage of their own, as sessions/Dockerfile does")

    def test_the_list_for_the_lab_repositorys_check_names_exact_versions(self):
        tools, repositories = lp.lab_files.for_the_check()
        for url, sha in tools.items():
            self.assertRegex(url, r"^https://((github\.com/[\w.-]+/[\w.-]+/releases/download|nodejs\.org/dist)/v[\d.]+/[\w.-]+"
                                  r"|get\.helm\.sh/helm-v[\d.]+-linux-\w+\.tar\.gz|files\.pythonhosted\.org/packages/[0-9a-f/]+/\w+-[\d.]+-[\w.-]+\.whl)$")
            self.assertRegex(sha, r"^[0-9a-f]{64}$")
        for url, commit in repositories.items():
            self.assertRegex(url, r"^https://github\.com/[\w.-]+/[\w.-]+$")
            self.assertRegex(commit, r"^[0-9a-f]{40}$")

    def test_every_release_the_images_take_from_github_is_known_with_its_pin(self):
        """Another one would work until GitHub is away. The pins are the files' own, so a bump changes one place."""
        files, link = lp.lab_files, re.compile(r"https://github\.com/[^\s\"']+/(?:releases/download|archive)/[^\s\"']+")
        dockerfiles = {dockerfile for _, dockerfile, _ in lp.IMAGES.values()}
        with_links = {name for name in dockerfiles if link.search((ROOT / name).read_text())}
        self.assertEqual(with_links, set(files.DOCKERFILES))
        known = {}
        for name in files.DOCKERFILES:
            text = re.sub(r"(?m)^#.*$", "", (ROOT / name).read_text())
            found = files.releases(name)
            self.assertEqual(sorted(link.findall(text)), sorted(written for _, _, written, _ in found), name)
            known.update({url: pin for _, pin, _, url in found})
        for script, _ in files.SHA.values():
            for url in link.findall((ROOT / script).read_text()):
                self.assertIn(url, known, script)
                self.assertIn(known[url], (ROOT / script).read_text())
        # The jobs that build them take them from the store.
        jobs = lp.li.block((ROOT / ".forgejo/workflows/lab-images.yml").read_text(), "jobs", 0)
        for key, (_, file, _, _) in lp.li.JOBS.items():
            made = {d for d, (f, *_) in ((v[1], v) for v in lp.IMAGES.values()) if f == file}
            self.assertEqual("lab_files.py use" in lp.li.block(jobs, key, 2), bool(made & with_links), key)


if __name__ == "__main__":
    unittest.main()
