"""An approved change's lab pull request, opened and approved by the broker as
the two ghosts (broker/forgetokens.py `propose`, POST /v1/forge/pull;
control#2863). The forge is a fake with Forgejo 15's answers, as a throwaway
15.0.13 gave them on 2026-12-17.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forgetokens  # noqa: E402
import test_forge_tokens  # noqa: E402
from test_broker import sign  # noqa: E402
from test_cache import cache_claims, work_claims  # noqa: E402

ONE, TWO, GONE = "a" * 40, "b" * 40, "c" * 40


def setUpModule():
    test_forge_tokens.setUpModule()


class Forge:
    """The working copy: its commits, its branches, its pull requests and what was said on them."""

    def __init__(self):
        self.commits, self.branches, self.pulls, self.calls, self.down, self.moves = {ONE, TWO}, {"main": "d" * 40, "agent/issue-7": ONE}, [], [], {}, None

    def __call__(self, method, url, headers, body, timeout):
        split = urllib.parse.urlsplit(url)
        path, data = urllib.parse.unquote(split.path).split("/api/v1/repos/", 1)[1], json.loads(body) if body else None
        self.calls.append((method, path, headers.get("Sudo", "")))
        owner, name, *rest = path.split("/", 2)
        rest = rest[0] if rest else ""
        if (method, rest.split("/")[0]) in self.down:
            return self.down[method, rest.split("/")[0]], b"{}"
        if method == "GET" and not rest:
            return 200, b'{"default_branch": "main"}'
        if rest.startswith("branches/"):
            branch = rest[len("branches/"):]
            if method == "DELETE":
                for pull in self.pulls:
                    if pull["head"]["ref"] == branch:
                        pull["state"] = "closed"
                return (204, b"") if self.branches.pop(branch, None) else (404, b"")
            return (200, json.dumps({"commit": {"id": self.branches[branch]}}).encode()) if branch in self.branches else (404, b"{}")
        if rest.startswith("git/commits/"):
            return (200, b"{}") if rest.rsplit("/", 1)[1] in self.commits else (404, b"{}")
        if method == "POST" and rest == "branches":
            self.branches[data["new_branch_name"]] = data["old_ref_name"]
            return 201, b"{}"
        if method == "GET" and rest == "pulls":
            return 200, json.dumps([self.shown(p) for p in self.pulls if p["state"] == "open"]).encode()
        if method == "POST" and rest == "pulls":
            return 201, json.dumps(self.shown(self.open(headers.get("Sudo", "forge-engine"), data["head"], data["base"], data))).encode()
        number, _, what = rest[len("pulls/"):].partition("/")
        pull = self.pulls[int(number) - 1]
        if method == "POST":
            if what.startswith("reviews/") and what.endswith("/dismissals"):
                review = next(r for r in pull["reviews"] if r.get("id") == int(what.split("/")[1]))
                review["dismissed"] = True
                return 200, b"{}"
            pull["reviews"].append({"id": len(pull["reviews"]) + 1, "user": {"login": headers.get("Sudo", "forge-engine")}, "state": data["event"],
                                    "commit_id": data["commit_id"], "stale": False, "dismissed": False, "body": data["body"]})
            if self.moves:
                self.branches[pull["head"]["ref"]] = self.moves
            return 200, json.dumps({"id": len(pull["reviews"])}).encode()
        return 200, json.dumps(pull["reviews"] if what else self.shown(pull)).encode()

    def open(self, user, head, base="main", data=None):
        self.pulls.append({"number": len(self.pulls) + 1, "state": "open", "user": {"login": user}, "head": {"ref": head, "repo_id": 2}, "base": {"ref": base, "repo_id": 2},
                           "reviews": [], "said": data})
        return self.pulls[-1]

    def shown(self, pull):
        return dict(pull, head=dict(pull["head"], sha=self.branches.get(pull["head"]["ref"], "")))


class Pull(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        self.forge = Forge()
        self.tokens.http = self.forge

    def ask(self, head=ONE, issue=7, repo="agents", claims=None, **extra):
        body = {"repo": repo, "issue": issue, "head": head, "title": "A change", "text": "What it does", "review": "Looks right.", **extra}
        return self.broker.handle("POST", "/v1/forge/pull", {"authorization": f"Bearer {sign(claims or work_claims())}"}, "192.0.2.61", json.dumps(body, ensure_ascii=False).encode())

    def wrote(self):
        return [(m, p.split("/", 2)[2], sudo) for m, p, sudo in self.forge.calls if m != "GET"]

    def test_opened_as_the_writer_approved_as_the_reviewer_at_that_commit(self):
        self.assertEqual(self.ask(), (200, {"number": 1, "state": "opened"}))
        self.assertEqual(self.wrote(), [("POST", "pulls", "ghost-builder"), ("POST", "pulls/1/reviews", "ghost-reviewer")])
        (pull,) = self.forge.pulls
        self.assertEqual(pull["said"], {"head": "agent/issue-7", "base": "main", "title": "A change", "body": "What it does"})
        self.assertEqual([(r["state"], r["commit_id"], r["body"]) for r in pull["reviews"]], [("APPROVED", ONE, "Looks right.")])
        # Of the mirror, one read of the repository itself: is its main here now (a moved repository's pull requests are its own)?
        self.assertTrue(all(path.split("/")[0].endswith("-work") or (m == "GET" and path.count("/") == 1) for m, path, _s in self.forge.calls),
                        "the working copy, never the mirror")

    def test_asked_again_it_writes_nothing(self):
        self.ask()
        self.forge.calls.clear()
        self.assertEqual(self.ask(), (200, {"number": 1, "state": "there"}))
        self.assertEqual(self.wrote(), [])

    def test_one_opened_and_not_approved_yet_is_finished(self):
        self.forge.down["POST", "pulls"] = 500
        self.assertEqual(self.ask()[0], 503)
        self.forge.down.clear()
        self.forge.open("ghost-builder", "agent/issue-7")
        self.assertEqual(self.ask(), (200, {"number": 1, "state": "approved"}))

    def test_an_approval_of_another_commit_or_taken_back_is_not_this_one(self):
        for spoilt in ({"commit_id": TWO}, {"stale": True}, {"user": {"login": "ghost-builder"}}):
            self.forge.pulls.clear()
            self.forge.open("ghost-builder", "agent/issue-7")["reviews"].append(
                {"user": {"login": "ghost-reviewer"}, "state": "APPROVED", "commit_id": ONE, "stale": False, "dismissed": False, **spoilt})
            self.assertEqual(self.ask()[1]["state"], "approved", spoilt)
        # Taken back at this very head, by the reviewer's ghost or a person dismissing it: a repeated ask never approves it again.
        for back in ({"dismissed": True}, {"state": "REQUEST_CHANGES"}):
            self.forge.pulls.clear()
            self.forge.open("ghost-builder", "agent/issue-7")["reviews"].append(
                {"user": {"login": "ghost-reviewer"}, "state": "APPROVED", "commit_id": ONE, "stale": False, "dismissed": False, **back})
            self.assertEqual(self.ask()[1]["state"], "taken_back", back)
            self.assertEqual(len(self.forge.pulls[0]["reviews"]), 1)

    def test_the_approved_commit_replaces_an_earlier_attempts_branch(self):
        self.ask()
        self.assertEqual(self.ask(head=TWO), (200, {"number": 2, "state": "opened"}))
        self.assertEqual((self.forge.branches["agent/issue-7"], [p["state"] for p in self.forge.pulls]), (TWO, ["closed", "open"]))

    def test_a_commit_the_forge_does_not_hold_writes_nothing(self):
        self.assertEqual(self.ask(head=GONE), (200, {"number": 0, "state": "absent"}))
        self.assertEqual((self.wrote(), self.forge.branches["agent/issue-7"]), ([], ONE))

    def test_a_branch_that_moves_under_the_approval_is_said(self):
        self.forge.moves = TWO
        self.assertEqual(self.ask()[1]["state"], "moved")

    def test_someone_elses_pull_request_is_left_alone(self):
        self.forge.open("ghost-reviewer", "agent/issue-7")
        self.assertEqual(self.ask(), (200, {"number": 1, "state": "not_ours"}))
        self.assertEqual(self.wrote(), [])

    def test_another_branchs_or_bases_pull_request_is_not_it(self):
        self.forge.branches["agent/issue-8"] = TWO
        self.forge.open("ghost-builder", "agent/issue-8")
        self.forge.open("ghost-builder", "agent/issue-7", base="other")
        self.assertEqual(self.ask()[1], {"number": 3, "state": "opened"})

    def test_a_forge_that_fails_anywhere_is_unavailable(self):
        for call in (("GET", ""), ("GET", "branches"), ("GET", "pulls"), ("POST", "pulls")):
            self.forge.down = {call: 500}
            self.assertEqual(self.ask()[0], 503, call)
            self.assertEqual(self.forge.pulls, [], call)

    def test_work_yml_in_agents_alone_once_per_token_and_held_to_its_shape(self):
        self.assertEqual(self.ask(claims=cache_claims())[0], 403, "cache.yml has nothing to ask here")
        for changes in ({"environment": "agent-account-1"}, {"environment": None}, {"event_name": "pull_request"}, {"runner_environment": "github-hosted"}):
            self.assertEqual(self.ask(claims=work_claims(**changes))[0], 403, changes)
        for bad in ({"head": "main"}, {"issue": 0}, {"issue": True}, {"repo": "other/agents"}, {"title": " "}, {"title": "two\nlines"}, {"title": "x" * 256}, {"text": None},
                    {"text": "x" * (forgetokens.MAX_PULL_TEXT + 1)}, {"review": ""}, {"base": "main"}, {"user": "ghost-builder"}):
            self.assertEqual(self.ask(**bad)[0], 400, bad)
        self.assertEqual(self.forge.calls, [])
        token = sign(work_claims())
        body = json.dumps({"repo": "agents", "issue": 7, "head": ONE, "title": "t", "text": "", "review": "ok"}).encode()
        sent = [self.broker.handle("POST", "/v1/forge/pull", {"authorization": f"Bearer {token}"}, "192.0.2.61", body)[0] for _ in range(2)]
        self.assertEqual(sent, [200, 403], "a token is used once")
        self.assertEqual(self.broker.handle("GET", "/v1/forge/pull", {}, "192.0.2.61", b"")[0], 405)

    def test_the_longest_text_fits_the_body_the_server_reads(self):
        self.assertEqual(self.broker.body_limit("POST", "/v1/forge/pull"), forgetokens.MAX_PULL_BODY)
        self.assertEqual(self.ask(text="ü" * 40000, review="…" * 4000)[0], 200)

    def test_off_without_the_forge_or_for_a_repository_it_leaves_out(self):
        self.tokens.repos = {"example": frozenset({"example/other"})}
        self.assertEqual(self.ask()[0], 403)
        self.broker.egress.forge = None
        self.assertEqual(self.ask()[0], 404)
        self.assertEqual(self.forge.calls, [])


if __name__ == "__main__":
    unittest.main()
