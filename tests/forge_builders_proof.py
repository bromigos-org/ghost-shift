"""A builder's pull request on a real Forgejo with a real runner, in containers
of their own: opened by an account that may set no label, checked where its
branch is, planned for its review, and for its landing once it has the
approvals its files need. The planner and the forge's client are the engine's;
every read goes through the broker's own list (broker/forgereads.py); the
model's verdicts are written here. Run it when the lab's Forgejo or its runner
changes version:

    python3 tests/forge_builders_proof.py [image]

Needs Docker. Everything it makes is in those containers, and goes with them.
FORGE_PROOF_NAME: the name they get.
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "scripts"), os.path.join(HERE, "..", "broker")]

import fake_github as fx  # noqa: E402
import forge_proof as proof  # noqa: E402
import forgereads  # noqa: E402
from agentlib import homes, planner  # noqa: E402
from agentlib.forgechecks import ForgeChecks  # noqa: E402
from forge_checks_proof import RUNNER  # noqa: E402
from test_approvals import cfg, line  # noqa: E402
from test_forge_builders import wrote  # noqa: E402
from test_homes import registry  # noqa: E402

NAME = os.environ.get("FORGE_PROOF_NAME", "agents-forge-builders-proof")
APP, CONTROL = "app", fx.CONTROL
FLOW = """name: Lab checks
on:
  push: {branches: ["builder/**"]}
  pull_request:
jobs:
  t: {runs-on: lab, steps: [{run: "sleep 4"}, {run: "exit %d"}]}
"""


def expect(what, got, want=True):
    print(f"{'ok  ' if got == want else 'WRONG'} {what}" + ("" if got == want else f": {got!r}, expected {want!r}"), flush=True)
    if got != want:
        raise SystemExit(1)


def main() -> int:
    do, sh = proof.do, proof.sh
    runner, users = f"{NAME}-runner", ("builder", "stranger", "ghost-reviewer")
    proof.WORDS.update({user: proof.secrets.token_hex(12) for user in users})

    def clean():
        sh("docker", "rm", "-f", "-v", NAME, runner, check=False)
        sh("docker", "network", "rm", NAME, check=False)
    clean()
    try:
        sh("docker", "network", "create", NAME)
        sh("docker", "run", "-d", "--name", NAME, "--network", NAME, "-p", "127.0.0.1::3000", "-e", "FORGEJO__security__INSTALL_LOCK=true",
           "-e", "FORGEJO__database__DB_TYPE=sqlite3", "-e", f"FORGEJO__server__ROOT_URL=http://{NAME}:3000/", proof.IMAGE)
        proof.port = int(sh("docker", "port", NAME, "3000").stdout.split(":")[-1])
        for _ in range(180):
            try:
                proof.http("GET", "version")
                break
            except OSError:
                time.sleep(1)
        sh("docker", "exec", NAME, "forgejo", "admin", "user", "create", "--admin", "--username", "root1", "--password", proof.WORDS["root1"], "--email", "root1@x.invalid",
           "--must-change-password=false")
        ids = {user: do("POST", "admin/users", {"username": user, "email": f"{user}@x.invalid", "password": proof.WORDS[user], "must_change_password": False})["id"] for user in users}
        for org in ("acme", "acme-work"):
            do("POST", "orgs", {"username": org})
        units = ["repo.code", "repo.pulls", "repo.issues", "repo.actions"]

        def team(org, name, permission, *who):
            made = do("POST", f"orgs/{org}/teams", {"name": name, "permission": permission, "includes_all_repositories": True, "units": units})["id"]
            for user in who:
                do("PUT", f"teams/{made}/members/{user}")
        team("acme", "readers", "read", *users)
        team("acme-work", "writers", "write", "builder", "stranger")
        team("acme-work", "readers", "read", "ghost-reviewer")
        for org in ("acme", "acme-work"):
            secret = proof.secrets.token_hex(20)
            sh("docker", "exec", NAME, "forgejo", "forgejo-cli", "actions", "register", "--secret", secret, "--name", org, "--labels", "lab:host", "--scope", org)
            sh("docker", "run", "-d", "--name", runner if org == "acme" else f"{runner}-work", "--network", NAME, "--entrypoint", "sh", RUNNER, "-c",
               f"cd /tmp && forgejo-runner create-runner-file --instance http://{NAME}:3000 --secret {secret} --name {org} --connect && "
               "printf 'runner:\\n  capacity: 4\\n  labels: [\"lab:host\"]\\n' > c.yml && forgejo-runner daemon -c c.yml")

        def put(repo, files, branch="main", user="root1", **more):
            files = [{"operation": "create", "path": path, "content": base64.b64encode(text.encode()).decode()} for path, text in files.items()]
            return do("POST", f"repos/{repo}/contents", {"branch": branch, "message": "work", "files": files, **more}, user)["commit"]["sha"]
        for repo in (APP, CONTROL):
            do("POST", "orgs/acme/repos", {"name": repo, "default_branch": "main", "auto_init": True, "private": True})
            do("PATCH", f"repos/acme/{repo}", {"has_actions": True})
            put(f"acme/{repo}", {".forgejo/workflows/lab-checks.yml": FLOW % 0})
            do("POST", f"repos/acme/{repo}/forks", {"organization": "acme-work"})
            do("PATCH", f"repos/acme-work/{repo}", {"has_actions": True})
        token = do("POST", "users/ghost-reviewer/tokens", {"name": "read", "scopes": ["read:repository", "read:issue"]}, "ghost-reviewer")["sha1"]

        def ask(path, params):
            read = forgereads.parse({"schema": 1, "path": path, "params": params}, "acme")
            if read is None:
                raise SystemExit(f"WRONG the broker does not let this be read: {path} {params}")
            try:
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{proof.port}/api/v1/{read.target}", headers={"Authorization": f"token {token}"}), timeout=60) as answer:
                    return answer.status, dict(answer.headers.items()), answer.read()
            except urllib.error.HTTPError as error:
                return error.code, dict(error.headers.items()), error.read()

        class There(ForgeChecks):
            def seen_at(self, *_args):
                return True

        def plan(repo, *lines, workflow="review-report.yml"):
            near = fx.FakeGitHub()
            near.add_repo(APP)
            near.state_issue("Reviews", 2, list(lines))
            moved = {APP: "forge", CONTROL: "forge" if repo == CONTROL else "github"}
            there = There(ask, "acme", first=1, people={ids["builder"]: "buildbot"})
            if repo == CONTROL:
                near.org_repos = lambda org: [{"name": CONTROL, "id": 1, "full_name": f"acme/{CONTROL}", "default_branch": "main", "archived": False, "private": True}]
            by = homes.ByHome(near, there, registry(**moved), "acme")
            # Whether a line's run is one of ours is asked of where the engine itself lives, and no review ran on this forge: taken as given there.
            # Its ledgers are the store's.
            kept = {"run_ok": lambda *_a, **_k: True, "store_comments": lambda _self, _name, title, *_a, **_k: list(lines) if title == planner.REVIEWS_TITLE else []}
            # `wrote`: what the store says of the run each line came from.
            with wrote(lines, workflow), mock.patch.multiple(planner._Planner, **(kept if repo == CONTROL else {"run_ok": planner._Planner.run_ok})):
                return planner.build_plan(cfg(), by, fx.NOW, 2, ())

        def said(repo, number, *lines, **more):
            made = plan(repo, *lines, **more)
            if os.environ.get("FORGE_PROOF_WORDS"):
                print("    ", [(a["type"], a.get("why")) for a in made["actions"] if a.get("repo") == repo], made.get("warnings"))
            did = [a["type"] for a in made["actions"] if a.get("repo") == repo and a.get("pr") == number]
            waits = [w["kind"] for w in made["waiting"] if w["repo"] == repo and w["number"] == number]
            return did or waits or list(made.get("warnings") or ())

        def settled(sha, repo):
            for _ in range(120):
                runs = do("GET", f"repos/acme-work/{repo}/actions/runs?head_sha={sha}")["workflow_runs"] or []
                if runs and all(r["status"] not in ("running", "waiting", "blocked") for r in runs):
                    return
                time.sleep(1)
            raise SystemExit("WRONG its push started no run, or that never ended")

        def opened(repo, branch, files, user="builder", title="One"):
            sha = put(f"acme-work/{repo}", files, user=user, new_branch=branch)
            return sha, do("POST", f"repos/acme/{repo}/pulls", {"head": f"acme-work:{branch}", "base": "main", "title": title}, user)["number"]

        sha, one = opened(APP, "builder/one", {"x.txt": "x\n"})
        expect("just opened, its checks are waited for", said(APP, one), ["checks"])
        settled(sha, APP)
        held = do("GET", f"repos/acme/{APP}/actions/runs?head_sha={sha}")["workflow_runs"]
        expect("its pull request's own run waits for somebody's yes", [bool(r["need_approval"]) for r in held if r["trigger_event"] == "pull_request"], [True])
        expect("green where its branch is: its review starts, with no label", said(APP, one), ["review"])
        good = line(repo=APP, sha=sha, number=one, engine="gate", model="big-model", gate="")
        expect("one approval asks for its landing", said(APP, one, good), ["builder_merge"])
        expect("an approval no review on the forge wrote counts for nothing", said(APP, one, good, workflow="review.yml"), ["review"])
        do("PATCH", f"repos/acme/{APP}/pulls/{one}", {"title": "WIP: One"}, "builder")
        expect("a draft waits for its builder", said(APP, one, good), ["builder"])
        do("PATCH", f"repos/acme/{APP}/pulls/{one}", {"title": "One"}, "builder")
        after = put(f"acme-work/{APP}", {"y.txt": "y\n"}, "builder/one", "builder")
        settled(after, APP)
        expect("a push after the approval makes it count for nothing: reviewed again", said(APP, one, good), ["review"])

        sha, bad = opened(APP, "builder/bad", {".forgejo/workflows/bad.yml": FLOW % 1})
        settled(sha, APP)
        expect("red where its branch is: no review", said(APP, bad), ["builder"])
        sha, other = opened(APP, "builder/other", {"z.txt": "z\n"}, "stranger")
        settled(sha, APP)
        expect("another account's is left alone", said(APP, other), [])
        sha, none = opened(APP, "feature/none", {"n.txt": "n\n"})
        time.sleep(6)
        expect("a branch whose push starts nothing has no checks yet, and is no green one", said(APP, none), ["checks"])

        sha, gated = opened(CONTROL, "builder/gated", {"scripts/agentlib/planner.py": "x = 1\n"})
        settled(sha, CONTROL)
        first = line(repo=CONTROL, sha=sha, number=gated, engine="gate", model="big-model", gate="")
        # One review run asks both reviewers, so another would say nothing new (approvals.py `asked_twice`).
        expect("a gated file with one approval is a person's", said(CONTROL, gated, first), ["person-merge"])
        expect("and with two asks for its landing", said(CONTROL, gated, line(repo=CONTROL, sha=sha, number=gated)), ["builder_merge"])
        sha, closed = opened(CONTROL, "builder/closed", {"scripts/agentlib/approvals.py": "x = 1\n"})
        settled(sha, CONTROL)
        expect("a closed one is a person's", said(CONTROL, closed, line(repo=CONTROL, sha=sha, number=closed)), ["person-merge"])
        return 0
    finally:
        sh("docker", "rm", "-f", "-v", f"{runner}-work", check=False)
        clean()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        proof.IMAGE = sys.argv[1]
    sys.exit(main())
