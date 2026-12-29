"""The lead's basis for answering a ghost's question (POST /v1/lead/basis;
docs/lead.md, "Answering a ghost"): named files of a repository in the
business's scope at its default branch, read with the business's egress App
(the ghost's own shell's token), each file once per question, at most 8
files and 200 KB, never a path shaped like a secret's; every GitHub call
counted.

    python3 -m unittest discover -s broker/tests -v
"""

import base64
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import forgetokens  # noqa: E402
import secretpaths  # noqa: E402
import test_broker  # noqa: E402
from test_broker import LEAD_TOKEN, LeadCase  # noqa: E402

COMMIT = "c" * 40
REQ = "req_" + "a" * 26


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Feeds:
    def __init__(self, repos=("app",), control="example-org/control"):
        self.repos, self.control = list(repos), control

    def document(self, business=None):
        feed = {"business": business, "control_repo": self.control, "repos": self.repos}
        return json.dumps({"schema": 1, "feeds": [{"business": business, "received_at": "x", "feed": feed}]}).encode()


class Egress:
    def __init__(self):
        self.minted, self.home = [], "github"

    def home_of(self, business, repository, now):
        return self.home

    def token_for(self, grant, now):
        self.minted.append((grant.business, grant.repository))
        return "ghs_" + "t" * 36, "minted"


class Basis(LeadCase):
    def setUp(self):
        super().setUp()
        self.files = {"src/video.py": b"TRACK = 'house'\n", "README.md": b"# app\n", "big.bin": b"x" * (broker.MAX_BASIS_BYTES + 10)}
        self.asked = []
        self.egress = Egress()
        self.port.feeds, self.port.egress, self.port.get = Feeds(), self.egress, self.get

    def get(self, url, token, accept, limit):
        self.asked.append(url)
        if url.endswith("/repos/example-org/app"):
            return 200, json.dumps({"default_branch": "main"}).encode()
        if "/commits/main" in url:
            return 200, COMMIT.encode()
        path = url.split("/contents/", 1)[1].split("?", 1)[0]
        self.assertIn(f"?ref={COMMIT}", url, "every file at the one commit")
        if path in self.files:
            return 200, self.files[path][:limit + 1]
        return 404, b""

    def basis(self, files, repository="app", request=REQ, token=LEAD_TOKEN):
        body = json.dumps({"schema": 1, "request_id": request, "repository": repository, "files": files}).encode()
        return self.lead("POST", "/v1/lead/basis", body, token)

    def test_named_files_at_the_default_branch_with_the_ghosts_own_token(self):
        status, answer = self.basis(["src/video.py", "README.md"])
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["repository"], answer["commit"]), ("example-org/app", COMMIT))
        self.assertEqual([(f["path"], f["text"]) for f in answer["files"]], [("src/video.py", "TRACK = 'house'\n"), ("README.md", "# app\n")])
        self.assertEqual(self.egress.minted, [("example", "example-org/app")], "the business's egress App, for that repository only")
        self.assertEqual(answer["calls"], 4, "the repository, its commit and two files: each call counted")
        self.assertEqual(self.port.basis_calls["example"], 4)
        self.assertEqual(self.lines[-1]["calls"], 4)
        self.assertNotIn("TRACK", json.dumps(self.lines), "never a file's text in the log")

    def test_a_repository_that_does_not_live_on_github_is_not_read_there(self):
        self.egress.home = None
        status, answer = self.basis(["src/video.py"])
        self.assertEqual((status, answer["reason"], self.egress.minted, self.asked), (503, "no_token:home_not_known", [], []))

    def test_each_file_once_per_question(self):
        self.basis(["src/video.py"])
        status, answer = self.basis(["src/video.py", "README.md"])
        self.assertEqual([(f["path"], f["why"]) for f in answer["files"]], [("src/video.py", "read_already"), ("README.md", "")])
        self.assertEqual(self.basis(["src/video.py"], request="req_" + "b" * 26)[1]["files"][0]["why"], "", "another question reads it again")

    def test_never_a_secrets_shape_never_outside_the_repository_and_never_past_the_cap(self):
        status, answer = self.basis([".env", "deploy/id_rsa", "infra/prod.tfvars", "../../etc/passwd", "/abs", "big.bin", "missing.py"])
        self.assertEqual(status, 200)
        self.assertEqual([f["why"] for f in answer["files"]], ["secret_shaped", "secret_shaped", "secret_shaped", "not_a_path", "not_a_path",
                                                             "over_the_cap", "not_found"])
        self.assertFalse(any("/contents/.env" in url or "id_rsa" in url for url in self.asked), "never asked GitHub for them")

    def test_only_a_repository_in_the_businesss_scope_and_only_the_leads_token(self):
        self.assertEqual(self.basis(["a.py"], repository="control")[0], 404)
        self.assertEqual(self.basis(["a.py"], repository="other-org-app")[0], 404)
        self.assertEqual(self.basis(["a.py"], token="lead-token-" + "z" * 40)[0], 403)
        for files in ([], [f"f{n}.py" for n in range(broker.MAX_BASIS_FILES + 1)], ["a.py", "a.py"]):
            self.assertEqual(self.basis(files)[0], 400, files)
        self.assertEqual(self.basis(["a.py"], request="Q-12")[0], 400)
        self.assertEqual(self.egress.minted, [], "nothing minted for a refused request")


class NoApp(Basis):
    def test_a_company_with_no_egress_app_is_told_why_and_nothing_is_read(self):
        # 2 Dec 2026: no company has its egress App yet; the lead records the reason.
        self.egress.token_for = lambda grant, now: ("", "no_app")
        status, answer = self.basis(["src/video.py"])
        self.assertEqual((status, answer), (503, {"error": "unavailable", "reason": "no_token:no_app"}))
        self.assertEqual(self.asked, [], "no GitHub read without a token")


class NeverRead(unittest.TestCase):
    def test_the_shapes_of_a_secrets_file(self):
        for path in (".env", "app/.env.production", ".envrc", "certs/server.pem", "tls.key", "store.p12", "id_ed25519", "home/.ssh/config",
                     ".aws/credentials", ".npmrc", ".netrc", "secrets.yaml", "config/secret.json", "terraform.tfstate", "prod.tfvars",
                     "kubeconfig", "kubeconfig-lab.yaml", ".kube/config", "credentials.json"):
            self.assertTrue(secretpaths.secret_shaped(path), path)
        for path in ("src/env.py", "docs/keys.md", "secrets.sops.yaml", "deploy/values.sops.json", "README.md", "src/config.json", "tests/test_pem.py"):
            self.assertFalse(secretpaths.secret_shaped(path), path)


class OnTheForge(Basis):
    """A repository whose home is the lab's forge: every test above holds there too, and GitHub hears nothing."""

    URL = "http://forgejo-http.forgejo-example.svc.cluster.local:3000"
    GONE = json.dumps({"message": "The target couldn't be found.", "url": f"{URL}/api/swagger", "errors": []}).encode()

    def setUp(self):
        super().setUp()
        self.held, self.down, self.changed, self.tip = "", False, {}, {"id": COMMIT}
        self.egress.home, self.egress.held = "forge", lambda business, repository: self.held
        self.egress.forge = forgetokens.ForgeTokens({"example": self.URL}, "/nowhere")
        found = mock.patch.object(forgetokens.forgewake, "account", return_value=("forge-engine", "password"))
        found.start()
        self.addCleanup(found.stop)
        self.port.forge_get = self.forge_get
        self.port.get = lambda *asked: self.fail("GitHub was asked")

    def forge_get(self, url, headers):
        self.assertEqual(headers["Sudo"], "ghost-reviewer", "never as the engine's own account")
        rest = url.removeprefix(f"{self.URL}/api/v1/")
        self.asked.append(rest)
        if self.down:
            raise OSError("away")
        if rest == "user":
            return 200, "", json.dumps({"login": "ghost-reviewer"}).encode()
        if rest == "repos/example-org/app":
            return 200, "", json.dumps({"full_name": "example-org/app", "default_branch": "main"}).encode()
        if rest == "repos/example-org/app/branches/main":
            return 200, "", json.dumps({"name": "main", "commit": self.tip}).encode()
        before, after = "repos/example-org/app/contents/", f"?ref={COMMIT}"
        self.assertTrue(rest.startswith(before) and rest.endswith(after), f"every file at the one commit: {rest}")
        path = rest[len(before):-len(after)]
        if path not in self.files:
            return 404, "", self.GONE
        return 200, "", json.dumps({"path": path, "type": "file", "size": len(self.files[path]), "encoding": "base64",
                                    "content": base64.b64encode(self.files[path]).decode(), **self.changed}).encode()

    def test_named_files_at_the_default_branch_with_the_ghosts_own_token(self):
        status, answer = self.basis(["src/video.py", "README.md"])
        self.assertEqual((status, answer["repository"], answer["commit"]), (200, "example-org/app", COMMIT), answer)
        self.assertEqual([(f["path"], f["text"]) for f in answer["files"]], [("src/video.py", "TRACK = 'house'\n"), ("README.md", "# app\n")])
        self.assertEqual((answer["calls"], self.port.basis_calls.get("example", 0), self.egress.minted), (0, 0, []), "no call of GitHub's, no token of its App")
        self.assertEqual((self.lines[-1]["home"], self.lines[-1]["decision"]), ("forge", "served"))
        self.assertNotIn("TRACK", json.dumps(self.lines), "never a file's text in the log")

    def test_what_is_not_a_plain_file_is_said(self):
        for changed, why in (({"type": "symlink"}, "not_a_file"), ({"type": "submodule"}, "not_a_file"), ({"encoding": None, "content": None}, "forge_answer"),
                             ({"content": "!"}, "forge_answer"), ({"size": 3}, "forge_answer")):
            self.changed = changed
            self.port.basis_reads.clear()
            self.assertEqual(self.basis(["README.md"])[1]["files"], [{"path": "README.md", "text": None, "why": why}], changed)

    def test_a_branch_without_a_commit_is_no_answer(self):
        for self.tip in ("bad", None, {}, {"id": "main"}, [COMMIT]):
            self.assertEqual(self.basis(["README.md"]), (503, {"error": "unavailable", "reason": "forge_200"}), self.tip)

    def test_a_forge_that_is_away_is_asked_once(self):
        self.down = True
        self.assertEqual(self.basis(["README.md"]), (503, {"error": "unavailable", "reason": "forge_away"}))
        self.assertEqual(len(self.asked), 1)
        self.down, real = False, self.port.forge_get

        def later(url, headers):
            self.down = "/contents/" in url
            return real(url, headers)
        self.port.forge_get, self.asked[:] = later, []
        self.assertEqual([f["why"] for f in self.basis(["README.md", "src/video.py"])[1]["files"]], ["forge_away", "forge_away"])
        self.assertEqual(len(self.asked), 3)

    def test_held_back_there_as_at_github(self):
        self.held = "control_repository"
        self.assertEqual((self.basis(["README.md"])[1]["reason"], self.asked), ("control_repository", []))
        self.held, self.egress.forge = "", None
        self.assertEqual(self.basis(["README.md"])[1]["reason"], "forge_off")


if __name__ == "__main__":
    unittest.main()
