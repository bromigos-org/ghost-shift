"""A release's version tag on the lab forge (`POST /v1/forge/tag`; forgetags.py, forgeid.py `version_tag`): for main's
release workflow alone, on a commit of main alone, as the release account, and never one that is there already. A
stand-in forge answers as Forgejo 15.0.13 did (branches, compare, tags), its rule for `v*` included."""

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import copy  # noqa: E402

import broker  # noqa: E402
import forgetags  # noqa: E402
import forgetokens  # noqa: E402
import test_broker  # noqa: E402
import test_forge_identity as identity  # noqa: E402
from test_forge_identity import FORGE, REPO, ForgeCase, configured, run  # noqa: E402

FILE = ".forgejo/workflows/release.yml"
ON_MAIN, NEWEST, BESIDE = "a" * 40, "b" * 40, "c" * 40


def setUpModule():
    identity.setUpModule()


def release(**changes) -> dict:
    return run(**{"workflow": "release.yml", "workflow_ref": f"{REPO}/{FILE}@refs/heads/main", **changes})


class Forge:
    """The repository: main at NEWEST, with ON_MAIN under it, and `v*` tags for forge-release alone."""

    def __init__(self):
        self.tags, self.calls, self.answers, self.away_after, self.allowed = {}, [], {}, False, "forge-release"

    def __call__(self, method, url, headers, body, timeout):
        path, data = url.split("/api/v1/repos/", 1)[1], json.loads(body) if body else None
        self.repo, path = "/".join(path.split("/")[:2]), "/" + path.split("/", 2)[2]
        self.calls.append((method, path, headers.get("Sudo", ""), data))
        if (method, path.split("/")[1]) in self.answers:
            return self.answers[method, path.split("/")[1]]
        if method == "GET" and path == "/branches/main":
            return 200, json.dumps({"name": "main", "commit": {"id": NEWEST}}).encode()
        if method == "GET" and path.startswith("/compare/"):
            base, _, head = path[len("/compare/"):].partition("...")
            missing = {ON_MAIN: 0, NEWEST: 0, BESIDE: 2}.get(head) if base == NEWEST else None
            return (404, b'{"message": "not found"}') if missing is None else (200, json.dumps({"total_commits": missing, "commits": []}).encode())
        if method == "GET" and path.startswith("/tags/"):
            name = path[len("/tags/"):]
            return (200, self.shown(name)) if name in self.tags else (404, b'{"message": "not found"}')
        if method == "POST" and path == "/tags":
            if data["tag_name"] in self.tags:
                return 409, b'{"message": "tag already exists"}'
            if headers.get("Sudo") != self.allowed:
                return 422, b'{"message": "user not allowed to create protected tag"}'
            self.tags[data["tag_name"]] = data["target"]
            if self.away_after:
                raise OSError("the answer was lost")
            return 201, self.shown(data["tag_name"])
        raise AssertionError((method, path))

    def shown(self, name):
        return json.dumps({"name": name, "commit": {"sha": self.tags[name]}}).encode()


class Case(ForgeCase):
    def setUp(self):
        super().setUp()
        self.configure()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        os.makedirs(os.path.join(folder.name, "example"))
        for name, text in (("username", "forge-engine"), ("password", "not-a-real-password")):
            with open(os.path.join(folder.name, "example", name), "w") as f:
                f.write(text)
        self.forge = Forge()
        self.homes, self.refused = {REPO: "forge", "example-forge/beside": "forge"}, []
        # With what the account is used for (forgetokens.py `place`) asked as in the broker itself.
        self.tokens = forgetokens.ForgeTokens({"example": "http://forge"}, folder.name, http=self.forge, owners={"example": REPO.split("/")[0]},
                                              home_of=lambda _business, name: self.homes.get(name), say=lambda **fields: self.refused.append(fields))
        self.broker.egress = SimpleNamespace(forge=self.tokens)
        self.count = 41

    def configure(self, more=(), **entry):
        forge = dict(copy.deepcopy(FORGE), **dict(more))
        forge["repositories"][0]["routes"]["version_tag"] = [FILE]
        forge["repositories"][0].update(entry)
        self.broker.settings = broker.parse_config(json.dumps(configured(forge)))

    def ask(self, tag="v1.2.3", commit=ON_MAIN, claims=None, body=None):
        self.count += 1
        status, raw = self.post(forgetags.TAG_ROUTE, body or {"schema": 1, "tag": tag, "commit": commit}, self.token(claims or release(run_id=str(self.count))))
        self.said = [entry for entry in self.lines if entry.get("event") == "forge_tag"][-1]
        return status, raw

    def made(self):
        return [call for call in self.forge.calls if call[0] != "GET"]


class Tag(Case):
    def test_the_release_workflow_gets_its_tag_as_the_release_account(self):
        self.assertEqual(self.ask(), (200, {"schema": 1, "repository": REPO, "tag": "v1.2.3", "commit": ON_MAIN, "did": "made"}))
        self.assertEqual(self.made(), [("POST", "/tags", "forge-release", {"tag_name": "v1.2.3", "target": ON_MAIN, "message": f"{REPO.split('/')[1]} 1.2.3"})])
        self.assertEqual({call[2] for call in self.forge.calls if call[0] == "GET"}, {""}, "only the tag is made as that account")
        self.assertEqual((self.said["decision"], self.said["tag"], self.said["commit"], self.said["repository"]), ("made", "v1.2.3", ON_MAIN, REPO))
        self.assertNotIn("not-a-real-password", json.dumps(self.lines))
        self.assertEqual(self.ask("v1.2.4-rc1", NEWEST)[1]["did"], "made", "main's newest commit, and a candidate")
        self.assertEqual(self.ask("v1.2.5", claims=release(run_id="90", event_name="push"))[1]["did"], "made", "the engine's own push to main")

    def test_one_that_is_there_is_never_moved(self):
        self.forge.tags["v1.2.3"] = ON_MAIN
        self.assertEqual(self.ask()[1]["did"], "there")
        self.assertEqual(self.ask(commit=NEWEST), (409, {"error": "refused", "reason": "another_commit"}))
        self.assertEqual((self.made(), self.forge.tags), ([], {"v1.2.3": ON_MAIN}))

    def test_only_a_commit_of_main(self):
        for commit in (BESIDE, "d" * 40):
            self.assertEqual(self.ask(commit=commit), (409, {"error": "refused", "reason": "not_on_main"}))
        self.assertEqual(self.made(), [])

    def test_only_a_version_s_name(self):
        for tag in ("v1.2", "1.2.3", "v1.2.3 ", "v1.2.3\n", "v01.2.3", "v1.2.3-rc0", "v1.2.3-beta", "vector", "v1.2.3/../x", "", None, 1, "v\u0661.2.3"):
            self.assertEqual(self.ask(tag=tag)[0], 400, tag)
        good = {"schema": 1, "tag": "v1.2.3", "commit": ON_MAIN}
        for body in ({**good, "repository": None}, {**good, "more": 1}, {**good, "schema": 2}, {**good, "schema": True}, {**good, "commit": ON_MAIN[:12]}, {**good, "commit": "main"},
                     {"tag": "v1.2.3", "commit": ON_MAIN}):
            self.assertEqual(self.ask(body=body)[0], 400, body)
        self.assertEqual(self.forge.calls, [])

    def test_a_repository_released_with_it_and_no_other(self):
        beside, body = "example-forge/beside", {"schema": 1, "tag": "v1.2.3", "commit": ON_MAIN}
        for name in (beside, "example-forge/other", REPO.upper(), beside.upper(), "x", f"{REPO}/tags"):
            self.assertEqual((self.ask(body={**body, "repository": name})[0], self.said["reason"]), (403, "not_its_repository"), name)
        self.assertEqual(self.forge.calls, [])
        self.configure(also_tags=[beside])
        self.assertEqual(self.ask(body={**body, "repository": beside})[1]["repository"], beside)
        self.assertEqual((self.forge.repo, self.said["tagged"], self.said["repository"]), (beside, beside, REPO))
        self.assertEqual(self.ask(body={**body, "repository": "example-forge/other"})[0], 403)
        for wrong in ({"also_tags": beside}, {"also_tags": ["beside"]}, {"also_tags": [REPO]}, {"also_tags": [beside, beside.upper()]}, {"also_tags": [beside], "routes": {"ledger_write": [FILE]}},
                      {"only": {"kinds": ["work"], "repositories": ["app"]}}):        # a limited repository makes no tag, its own included
            with self.assertRaises(broker.ConfigError, msg=wrong):
                self.configure(**wrong)
        with self.assertRaises(broker.ConfigError):
            self.configure({"model_repositories": [beside]}, also_tags=[beside])

    def test_the_forge_s_own_rule_has_the_last_word(self):
        self.forge.answers = {("POST", "tags"): (404, b'{"message": "not found"}')}
        self.assertEqual(self.ask(), (409, {"error": "refused", "reason": "not_allowed"}), "the release account can't see the repository")
        self.forge.answers, self.forge.allowed = {}, "somebody"
        self.assertEqual(self.ask(), (409, {"error": "refused", "reason": "not_allowed"}))
        self.assertEqual(self.forge.tags, {})

    def test_an_answer_that_was_lost_is_looked_up(self):
        self.forge.away_after = True
        self.assertEqual(self.ask()[1]["did"], "made")

    def test_a_forge_in_trouble_makes_nothing(self):
        for answers in ({("GET", "tags"): (500, b"")}, {("GET", "tags"): (404, b"<html>")}, {("GET", "branches"): (502, b"")}, {("GET", "branches"): (200, b"{}")},
                        {("GET", "branches"): (200, json.dumps({"name": "other", "commit": {"id": NEWEST}}).encode())},
                        {("GET", "compare"): (500, b"")}, {("GET", "compare"): (200, b"{}")}, {("GET", "compare"): (200, b'{"total_commits": false}')}):
            self.forge.answers = answers
            self.assertEqual(self.ask()[0], 503, answers)
            self.assertEqual(self.made(), [])
        self.forge.answers = {("POST", "tags"): (500, b"")}
        self.assertEqual(self.ask()[0], 503)
        self.broker.egress.forge.forge_dir = "/nowhere"
        self.assertEqual((self.ask()[0], self.said["reason"]), (503, "no_account"))
        self.broker.egress = None
        self.assertEqual(self.post(forgetags.TAG_ROUTE, {"schema": 1, "tag": "v1.2.3", "commit": ON_MAIN}, self.token(release()))[0], 404)


class Place(Case):
    """The engine's account is an admin's: what it is used for is asked on the way every request takes (forgetokens.py
    `_send`, `place`), and a new tag in the release account's name is the one write added there."""

    def test_the_one_write_and_only_in_the_release_account_s_name(self):
        body = {"tag_name": "v1.2.3", "target": ON_MAIN, "message": "x"}
        send = lambda method, path, sudo="": self.tokens._send("example", method, path, body if method != "GET" else None, sudo)[0]  # noqa: E731
        name = REPO.split("/")[1]
        self.homes |= {"someone/app": "forge", f"{REPO.split('/')[0]}-work/{name}": "forge", "example-forge/away": "github"}
        for method, path, sudo in (
                ("POST", f"/repos/{REPO}/tags", ""), ("POST", f"/repos/{REPO}/tags", "ghost-builder"), ("POST", f"/repos/{REPO}/tags", "Forge-Release"),
                ("POST", f"/repos/{REPO}/tags/", forgetags.RELEASE), ("POST", f"/repos/{REPO}/tags/v1.2.3", forgetags.RELEASE), ("DELETE", f"/repos/{REPO}/tags/v1.2.3", forgetags.RELEASE),
                ("PUT", f"/repos/{REPO}/tags", forgetags.RELEASE), ("POST", f"/repos/{REPO}/tag_protections", forgetags.RELEASE), ("POST", f"/repos/{REPO}/releases", forgetags.RELEASE),
                ("PATCH", f"/repos/{REPO}", forgetags.RELEASE), ("POST", f"/repos/{REPO}/pulls/1/merge", forgetags.RELEASE),
                ("POST", "/repos/someone/app/tags", forgetags.RELEASE), ("POST", f"/repos/{REPO.split('/')[0]}-work/{name}/tags", forgetags.RELEASE),
                ("POST", "/repos/example-forge/away/tags", forgetags.RELEASE), ("POST", "/repos/example-forge/unknown/tags", forgetags.RELEASE)):
            with self.subTest(method=method, path=path, sudo=sudo):
                self.assertEqual(send(method, path, sudo), -2)
        self.assertEqual(self.forge.calls, [])
        self.assertEqual({entry["decision"] for entry in self.refused}, {"refused"})
        self.assertEqual(send("POST", f"/repos/{REPO}/tags", forgetags.RELEASE), 201)
        self.assertEqual([call[:3] for call in self.forge.calls], [("POST", "/tags", forgetags.RELEASE)])

    def test_a_repository_that_does_not_live_on_the_forge(self):
        for home in ("github", None):
            self.homes[REPO] = home
            self.assertEqual(self.ask(), (409, {"error": "refused", "reason": "not_at_home"}))
        self.assertEqual(self.forge.calls, [])


class Who(Case):
    def test_nobody_but_main_s_release_run_started_by_the_engine(self):
        for label, claims, why in (
                ("started with a job's own token", release(actor="forgejo-actions"), "started_by_a_job"),
                ("a push a job's token made", release(event_name="push", actor="forgejo-actions"), "started_by_a_job"),
                ("started by somebody else", release(actor="someone"), "wrong_actor"),
                ("by the release account, whose tag would start it again", release(actor="forge-release"), "wrong_actor"),
                ("another workflow of main's", run(), "wrong_workflow"),
                ("the file's copy on a branch", release(ref="refs/heads/evil", sub=f"repo:{REPO}:ref:refs/heads/evil", workflow_ref=f"{REPO}/{FILE}@refs/heads/evil"), "wrong_ref"),
                ("a tag's run", release(event_name="push", ref="refs/tags/v1.2.3", ref_type="tag", sub=f"repo:{REPO}:ref:refs/tags/v1.2.3",
                                        workflow_ref=f"{REPO}/{FILE}@refs/tags/v1.2.3"), "wrong_ref"),
                ("a pull request", release(event_name="pull_request", base_ref="main", head_ref="evil"), "wrong_event"),
                ("a run that names a pull request's branches", release(base_ref="main", head_ref="release/v1.2.3"), "wrong_event"),
                ("a schedule", release(event_name="schedule", actor="forgejo-actions"), "wrong_event"),
                ("another repository", release(repository="example-forge/app"), "unknown_repository")):
            with self.subTest(label):
                self.assertEqual((self.ask(claims=claims)[0], self.said["reason"]), (403, why))
        self.assertEqual(self.forge.calls, [])

    def test_a_token_counts_once_and_github_s_never(self):
        token, body = self.token(release()), {"schema": 1, "tag": "v1.2.3", "commit": ON_MAIN}
        self.assertEqual([self.post(forgetags.TAG_ROUTE, body, token)[0] for _ in range(2)], [200, 403])
        self.assertEqual(self.post(forgetags.TAG_ROUTE, body, test_broker.sign(identity.writer()))[0], 403)
        self.assertEqual(len(self.made()), 1)

    def test_off_until_the_configuration_lists_the_workflow(self):
        self.broker.settings = broker.parse_config(json.dumps(configured()))
        self.assertEqual((self.ask()[0], self.said["reason"]), (403, "wrong_workflow"))


if __name__ == "__main__":
    unittest.main()
