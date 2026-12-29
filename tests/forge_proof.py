"""The forge client (agentlib/forgeread.py) against a real Forgejo: run it
before the lab's Forgejo moves to another version.

    python3 tests/forge_proof.py [image]

In Docker, on this machine alone: one repository, the engine's fork of it and
a stranger's, with a pull request of every kind the planner reads. It runs
the checks of tests/test_forge_read.py (`meaning`) on the live forge, and
writes every answer to tests/fixtures/ for that test's stand-in. Then, not
recorded: a list and a comparison longer than a page, how long an old
`mergeable` lasts, and that the forge refuses to merge a conflict or a head
that moved. Exits 1 at the first surprise and removes the container.
Needs Docker; not part of CI."""

from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_forge_read as checks  # noqa: E402
from agentlib.forgeread import SETTLE_SECONDS  # noqa: E402
from test_forge_read import Forge  # noqa: E402

IMAGE = sys.argv[1] if len(sys.argv) > 1 else "codeberg.org/forgejo/forgejo:15.0.13-rootless"
NAME = "agents-forge-proof"
WORDS = {user: secrets.token_hex(12) for user in ("root1", "ghost-builder", "outsider")}
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", f"forge-{IMAGE.rsplit(':', 1)[1].split('-')[0]}.json")
port = 0


def sh(*command, check=True, **more):
    return subprocess.run(command, capture_output=True, text=True, check=check, **more)


def http(method, path, body=None, user="root1"):
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/{path.lstrip('/')}", data=None if body is None else json.dumps(body).encode(), method=method)
    request.add_header("Content-Type", "application/json")
    request.add_header("Authorization", "Basic " + base64.b64encode(f"{user}:{WORDS[user]}".encode()).decode())
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            return answer.status, dict(answer.headers), answer.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, dict(error.headers), error.read()


def do(method, path, body=None, user="root1", want=(200, 201, 202, 204)):
    status, _, raw = http(method, path, body, user)
    if status not in want:
        raise SystemExit(f"{method} {path}: {status} {raw[:200]!r}")
    return json.loads(raw) if raw else None


def less(value):
    """An answer without its addresses and pictures, which nothing reads."""
    if isinstance(value, dict):
        if "login" in value:
            return {"login": value["login"]}
        return {k: less(v) for k, v in value.items() if (not k.endswith("url") or (k == "url" and "/contents/" in str(v))) and k not in ("verification", "permissions", "internal_tracker", "stats", "last_login", "created")}
    return [less(v) for v in value] if isinstance(value, list) else value


class Git:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="forge-proof-")
        self.minute = 0
        self.env = {"PATH": os.environ["PATH"], "HOME": self.dir, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
        self("init", "-q", "-b", "main")

    def __call__(self, *command, who="ghost-builder"):
        env = dict(self.env, **{f"GIT_{side}_{part}": value for side in ("AUTHOR", "COMMITTER")
                                for part, value in (("NAME", who), ("EMAIL", f"{who}@x.invalid"), ("DATE", f"2026-12-01T09:{self.minute:02d}:00-08:00"))})
        return sh("git", *command, cwd=self.dir, env=env).stdout.strip()

    def write(self, path, data):
        full = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as handle:
            handle.write(data if isinstance(data, bytes) else data.encode())

    def commit(self, words, who="ghost-builder", *more):
        self("add", "-A")
        self("commit", "-q", *more, "-m", words, who=who)
        return self("rev-parse", "HEAD")


def build(git):
    """The repository, its forks and its pull requests: (the commits by name, the numbers by name)."""
    for user in ("ghost-builder", "outsider"):
        do("POST", "admin/users", {"username": user, "email": f"{user}@x.invalid", "password": WORDS[user], "must_change_password": False})
    for org in ("acme", "acme-work"):
        do("POST", "orgs", {"username": org})
    do("POST", "orgs/acme/repos", {"name": "app", "default_branch": "main"})
    at = f"http://root1:{WORDS['root1']}@127.0.0.1:{port}"
    git("remote", "add", "home", f"{at}/acme/app.git")
    git("remote", "add", "work", f"{at}/acme-work/app.git")
    git("remote", "add", "outside", f"{at}/outsider/app.git")
    for path, data in {"README.md": "one\ntwo\nthree\n", "src/a b.py": "x = 1\n" * 30, "src/old.py": "keep = 1\n" * 30, "pic.bin": bytes(range(256)), "gone.txt": "bye\n",
                       "run.sh": "#!/bin/sh\n"}.items():
        git.write(path, data)
    s = {"first": git.commit("first")}

    def branch(number, name, words, *files):
        git("checkout", "-q", "-B", f"agent/issue-{number}", "main")
        for path, data in files:
            git.write(path, data)
        s[name] = git.commit(words)
    branch(1, "clean", "clean", ("new.txt", "clean\n"))
    branch(2, "conflict", "conflict", ("README.md", "ONE\ntwo\nthree\n"))
    branch(3, "merged", "to merge", ("m.txt", "merged\n"))
    branch(5, "closed", "to close", ("closed.txt", "c\n"))
    branch(6, "two-1", "first of two", ("two.txt", "1\n"))
    git.minute = 1
    git.write("two.txt", "2\n")
    s["two-2"] = git.commit("second of two")
    git.minute = 0
    branch(7, "draft", "draft", ("draft.txt", "w\n"))
    branch(8, "eight", "no pull request", ("eight.txt", "8\n"))
    git("checkout", "-q", "-B", "agent/issue-4", "main")
    git("mv", "src/old.py", "src/renamed.py")
    os.remove(os.path.join(git.dir, "gone.txt"))
    git.write("pic.bin", bytes(range(255, -1, -1)))
    git.write("src/a b.py", "x = 2\n" + "x = 1\n" * 29)
    os.chmod(os.path.join(git.dir, "run.sh"), 0o755)
    s["big"] = git.commit("a rename, a file gone, a picture, a mode")
    git("checkout", "-q", "main")
    git("push", "-q", "home", "main")
    do("POST", "repos/acme/app/forks", {"organization": "acme-work"})
    for repo in ("acme/app", "acme-work/app"):
        do("PUT", f"repos/{repo}/collaborators/ghost-builder", {"permission": "write"})
    do("POST", "repos/acme/app/forks", {}, user="outsider")
    time.sleep(3)
    git("push", "-q", "work", "--all")
    git("push", "-q", "outside", "agent/issue-1")
    n = {}
    for number, name in ((1, "clean"), (2, "conflict"), (3, "merged"), (4, "big"), (5, "closed"), (6, "two"), (7, "draft")):
        n[name] = do("POST", "repos/acme/app/pulls", {"head": f"acme-work:agent/issue-{number}", "base": "main", "title": ("WIP: " if name == "draft" else "") + f"Ticket {name}",
                                                      "body": f"body {name}"}, user="ghost-builder")["number"]
    n["foreign"] = do("POST", "repos/acme/app/pulls", {"head": "outsider:agent/issue-1", "base": "main", "title": "From outside"}, user="outsider")["number"]
    label = do("POST", "repos/acme/app/labels", {"name": "agent", "color": "#00aabb"})
    do("POST", f"repos/acme/app/issues/{n['clean']}/labels", {"labels": [label["id"]]})
    time.sleep(3)
    do("POST", f"repos/acme/app/pulls/{n['merged']}/merge", {"Do": "merge"})
    do("PATCH", f"repos/acme/app/pulls/{n['closed']}", {"state": "closed"})
    do("DELETE", "repos/acme-work/app/branches/agent%2Fissue-3")
    git("fetch", "-q", "home")
    git("checkout", "-q", "-B", "main", "home/main")
    git.minute = 2
    git.write("stranger.txt", "s\n")
    s["stranger"] = git.commit("by nobody here", "nobody")
    git.minute = 3
    git.write("README.md", "uno\ntwo\nthree\n")
    s["main"] = git.commit("main moves under the conflict")
    git("push", "-q", "home", "main")
    # A branch that changed a file, took main in, changed another and undid the first.
    git("checkout", "-q", "-B", "agent/issue-9", s["first"])
    git.write("back.txt", "b\n")
    git.commit("a change")
    git("merge", "-q", "--no-ff", "-m", "takes main in", "main")
    os.remove(os.path.join(git.dir, "back.txt"))
    git.write("nine.txt", "9\n")
    s["tookin"] = git.commit("undoes it")
    git("push", "-q", "work", "agent/issue-9")
    time.sleep(6)
    return s, n


def main() -> int:
    global port
    sh("docker", "rm", "-f", NAME, check=False)
    git = None
    try:
        sh("docker", "run", "-d", "--name", NAME, "-p", "127.0.0.1::3000", "-e", "FORGEJO__security__INSTALL_LOCK=true", "-e", "FORGEJO__database__DB_TYPE=sqlite3", IMAGE)
        port = int(sh("docker", "port", NAME, "3000").stdout.split(":")[-1])
        for _ in range(90):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/version", timeout=2)
                break
            except OSError:
                time.sleep(1)
        sh("docker", "exec", NAME, "forgejo", "admin", "user", "create", "--admin", "--username", "root1", "--password", WORDS["root1"], "--email", "root1@x.invalid", "--must-change-password=false")
        git = Git()
        s, n = build(git)
        asks: dict = {}
        refusals: set = set()

        def ask(path, params):
            status, headers, raw = http("GET", path + ("?" + urllib.parse.urlencode(params) if params else ""))
            total = next((v for k, v in headers.items() if k.lower() == "x-total-count"), None)
            if status != 200:       # broker/forgereads.py takes "not there" only in the forge's own words
                said = json.loads(raw)
                assert isinstance(said.get("message"), str) and str(said.get("url")).endswith("/api/swagger"), (status, path, raw[:200])
                refusals.add((status, path.split("/", 4)[3].split("/")[0] if path.count("/") > 2 else "", said["message"]))
            rows = asks.setdefault(checks.asked(path, params), [])
            row = [status, total, less(json.loads(raw)) if status == 200 else {}]
            if not rows or rows[-1] != row or "/pulls/" in path:
                rows.append(row)
            return status, headers, raw

        def act(what):
            if what == "main takes new.txt":
                git("checkout", "-q", "main")
                git.write("new.txt", "other\n")
                git.commit(what)
                git("push", "-q", "home", "main")
            else:
                git("checkout", "-q", "agent/issue-1")
                git.write("newer.txt", "clean\n")
                os.remove(os.path.join(git.dir, "new.txt"))
                git.commit(what)
                git("push", "-q", "work", "agent/issue-1")

        case = checks.Meaning()
        checks.meaning(case, Forge(ask, "acme"), s, n, time.sleep, act)
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, "w", encoding="utf-8") as handle:
            json.dump({"image": IMAGE, "shas": s, "numbers": n, "asks": asks}, handle, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
        print("what it says of what isn't there:", *sorted(refusals), sep="\n  ")
        print(f"the same meaning; {sum(map(len, asks.values()))} answers kept, {os.path.getsize(OUT)} bytes")
        beyond(case, git, Forge(lambda path, params: http("GET", path + ("?" + urllib.parse.urlencode(params) if params else "")), "acme"), n)
        print("ok")
        return 0
    finally:
        sh("docker", "rm", "-f", NAME, check=False)
        if git is not None:
            shutil.rmtree(git.dir, ignore_errors=True)


def beyond(t: unittest.TestCase, git, forge, n) -> None:
    """More than a page of commits, files and tree entries; an old `mergeable`; what the forge refuses to merge."""
    git("checkout", "-q", "-B", "agent/issue-10", "main")
    for i in range(120):
        git.write(f"many/{i:03d}.txt", f"{i}\n")
        git.commit(f"commit {i}")
    for i in range(1100):
        git.write(f"wide/{i:04d}.txt", "w\n")
    git.commit("a wide one")
    git("push", "-q", "work", "agent/issue-10")
    many = do("POST", "repos/acme/app/pulls", {"head": "acme-work:agent/issue-10", "base": "main", "title": "Many"}, user="ghost-builder")["number"]
    found = forge.compare("acme", "app", "main", "agent/issue-10")
    t.assertEqual((found["status"], found["ahead_by"], len(found["files"])), ("ahead", 121, 1220))
    t.assertEqual(len(forge.pull_files("acme", "app", checks.key(many))), 1220)
    commits = forge.pull_commits("acme", "app", checks.key(many))
    t.assertEqual((len(commits), commits[0]["commit"]["message"], commits[-1]["commit"]["message"]), (121, "commit 0", "a wide one"))
    print("more than a page: 121 commits, 1220 files, whole")
    path = f"repos/acme/app/pulls/{n['clean']}"
    longest = 0.0
    for turn in range(6):
        git("checkout", "-q", "main")
        if turn % 2 == 0:
            git.write("newer.txt", f"other {turn}\n")
        else:
            os.remove(os.path.join(git.dir, "newer.txt"))
        git.commit(f"turn {turn}")
        git("push", "-q", "home", "main")
        started, last, said = time.monotonic(), 0.0, []
        while time.monotonic() - started < 8:
            said.append((time.monotonic() - started, json.loads(http("GET", path)[2])["mergeable"]))
        for (_, before), (when, after) in zip(said, said[1:]):
            if before != after:
                last = when
        t.assertIs(said[-1][1], turn % 2 == 1)
        longest = max(longest, last)
    print(f"mergeable settled at the latest {longest:.1f} s after a push")
    status, _, raw = http("POST", f"repos/acme/app/pulls/{n['conflict']}/merge", {"Do": "merge"})
    t.assertEqual(status, 405)
    print("a conflict:", status, raw[:90])
    # The very moment the forge still says an old yes: it must refuse all the same, by its own look at the two sides.
    old_yes = 0
    for turn in range(8):
        git("checkout", "-q", "main")
        git.write("newer.txt", f"again {turn}\n")
        git.commit("a conflict again")
        git("push", "-q", "home", "main")
        said = json.loads(http("GET", path)[2])
        status, _, raw = http("POST", f"{path}/merge", {"Do": "merge", "head_commit_id": said["head"]["sha"]})
        t.assertIn(status, (405, 409))
        t.assertFalse(json.loads(http("GET", path)[2])["merged"])
        if said["mergeable"] is True and status == 409 and b"CONFLICT" in raw:
            old_yes += 1
        os.remove(os.path.join(git.dir, "newer.txt"))
        git.commit("out of it")
        git("push", "-q", "home", "main")
        time.sleep(SETTLE_SECONDS)
        t.assertIs(json.loads(http("GET", path)[2])["mergeable"], True)
    t.assertGreater(old_yes, 0)
    print(f"a conflict just made: every merge refused, {old_yes} of 8 while it still said yes, by finding the conflict itself (409)")
    time.sleep(SETTLE_SECONDS)          # while it works a push out it refuses every merge with 405
    status, _, raw = http("POST", f"repos/acme/app/pulls/{n['two']}/merge", {"Do": "merge", "head_commit_id": "0" * 40})
    t.assertEqual((status, b"head out of date" in raw), (409, True))
    print("a head that moved:", status, raw[:90])


if __name__ == "__main__":
    sys.exit(main())
