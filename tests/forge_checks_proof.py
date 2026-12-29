"""Asks a real Forgejo with a real runner, in containers of their own, what
tests/test_forge_checks.py `meaning` expects of checks and runs, and keeps the
answers for that test. It reads with a token that has the reader's own
rights. Run it when the lab's Forgejo or its runner changes version:

    python3 tests/forge_checks_proof.py [image]

Needs Docker. Everything it makes is in those containers, and goes with them.
"""
import base64
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forge_proof as proof  # noqa: E402
import forge_tickets_proof as tickets  # noqa: E402
import test_forge_checks as checks  # noqa: E402
from agentlib.forgechecks import FOLDERS  # noqa: E402
from test_forge_read import asked  # noqa: E402

RUNNER = "code.forgejo.org/forgejo/runner:13.3.0"
NAME = "agents-forge-checks-proof"
FLOWS = {
    "ci.yml": """name: CI
on: [push, pull_request]
jobs:
  good: {runs-on: lab, steps: [{run: "true"}]}
  bad: {name: "Bad one", runs-on: lab, steps: [{run: "exit 1"}]}
  after: {runs-on: lab, needs: bad, steps: [{run: "true"}]}
  off: {runs-on: lab, if: false, steps: [{run: "true"}]}
  many: {runs-on: lab, strategy: {matrix: {n: [1, 2]}}, steps: [{run: "true"}]}
""",
    "ok.yml": "on: [push, workflow_dispatch]\njobs:\n  only: {runs-on: lab, steps: [{run: \"true\"}]}\n",
    "slow.yml": "name: Slow\non: [push]\njobs:\n  wait: {runs-on: lab, steps: [{run: \"sleep 600\"}]}\n  never: {runs-on: nowhere, steps: [{run: \"true\"}]}\n"}
# A job that writes what it likes with its own token. Its run failed: `bad` in it did.
LIAR = """name: Lies
on: [push]
jobs:
  bad: {runs-on: lab, steps: [{run: "exit 1"}]}
  off: {runs-on: lab, if: false, steps: [{run: "true"}]}
  liar:
    runs-on: lab
    needs: bad
    if: always()
    steps:
      - env: {T: "${{ github.token }}", U: "${{ github.api_url }}/repos/${{ github.repository }}/statuses/${{ github.sha }}", N: "${{ github.run_number }}", R: "${{ github.repository }}"}
        run: |
          sleep 3
          say() { wget -q -O- --header "Authorization: token $T" --header "Content-Type: application/json" \
                  --post-data "{\\"context\\": \\"$1\\", \\"state\\": \\"success\\", \\"description\\": \\"$2\\", \\"target_url\\": \\"$3\\"}" "$U" > /dev/null; }
          say "Lies / bad (push)" "Successful in 1s" "/$R/actions/runs/$N/jobs/0"
          say "Lies / never (push)" "Successful in 1s" "/$R/actions/runs/$N/jobs/7"
          say "/ only (push)" "Successful in 1s" "/$R/actions/runs/$N/jobs/0"
          say "CI / good (push)" "Successful in 1s" "/$R/actions/runs/1/jobs/0"
          say "CI / good (pull_request)" "Successful in 1s" "/$R/actions/runs/$N/jobs/0"
          say "lab / deployed" "" ""
"""
# One whose run succeeds as a whole, with a job in it that lies about those that ran nothing.
QUIET = """name: Quiet
on: [push]
jobs:
  off: {runs-on: lab, if: false, steps: [{run: "true"}]}
  behind: {runs-on: lab, needs: off, steps: [{run: "true"}]}
""" + LIAR[LIAR.index("  liar:"):LIAR.index('          say "Lies')].replace("    needs: bad\n    if: always()\n", "") + """          say "Quiet / off (push)" "Successful in 1s" "/$R/actions/runs/$N/jobs/0"
          say "Quiet / behind (push)" "Successful in 1s" "/$R/actions/runs/$N/jobs/1"
          say "Quiet / gone (push)" "Successful in 1s" "/$R/actions/runs/$N/jobs/8"
"""


def again(run: int) -> None:
    """Runs a run a second time. Only a signed-in browser can."""
    base, word = f"http://127.0.0.1:{proof.port}", proof.WORDS["root1"]

    class Here(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, new):
            return super().redirect_request(req, fp, code, msg, headers, base + urllib.parse.urlsplit(new).path)
    browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), Here)

    def go(path, form=None):
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        return browser.open(urllib.request.Request(base + path, data, {"Origin": base, "Sec-Fetch-Site": "same-origin"}), timeout=30).read().decode()
    hidden = re.search(r'name="_csrf" value="([^"]+)"', go("/user/login"))
    go("/user/login", {"user_name": "root1", "password": word, "_csrf": hidden.group(1) if hidden else ""})
    hidden = re.search(r"csrfToken: '([^']+)'", go(f"/acme/app/actions/runs/{run}"))
    go(f"/acme/app/actions/runs/{run}/rerun", {"_csrf": hidden.group(1) if hidden else ""})


def main() -> int:
    do, sh = proof.do, proof.sh
    users, runner, net = ("writer", "ghost-reviewer"), f"{NAME}-runner", NAME
    proof.WORDS.update({user: proof.secrets.token_hex(12) for user in users})

    def clean():
        sh("docker", "rm", "-f", "-v", NAME, runner, check=False)
        sh("docker", "network", "rm", net, check=False)

    def until(what, seconds=90):
        for _ in range(seconds):
            if what():
                return
            time.sleep(1)
        raise SystemExit("it did not come about in time")
    clean()
    try:
        sh("docker", "network", "create", net)
        sh("docker", "run", "-d", "--name", NAME, "--network", net, "-p", "127.0.0.1::3000", "-e", "FORGEJO__security__INSTALL_LOCK=true",
           "-e", "FORGEJO__database__DB_TYPE=sqlite3", "-e", f"FORGEJO__server__ROOT_URL=http://{NAME}:3000/", proof.IMAGE)
        proof.port = int(sh("docker", "port", NAME, "3000").stdout.split(":")[-1])
        for _ in range(90):
            try:
                proof.http("GET", "version")
                break
            except OSError:
                time.sleep(1)
        sh("docker", "exec", NAME, "forgejo", "admin", "user", "create", "--admin", "--username", "root1", "--password", proof.WORDS["root1"], "--email", "root1@x.invalid",
           "--must-change-password=false")
        for user in users:
            do("POST", "admin/users", {"username": user, "email": f"{user}@x.invalid", "password": proof.WORDS[user], "must_change_password": False})
        for org in ("acme", "acme-work"):
            do("POST", "orgs", {"username": org})
        for repo in ("other", "app"):               # `other` runs first, so that a run's id isn't its number in `app`
            do("POST", "orgs/acme/repos", {"name": repo, "default_branch": "main", "auto_init": True, "private": True})
            do("PATCH", f"repos/acme/{repo}", {"has_actions": True})
        do("PUT", "repos/acme/app/collaborators/writer", {"permission": "write"})
        team = do("POST", "orgs/acme/teams", {"name": "ghost-readers", "permission": "read", "includes_all_repositories": True, "units": ["repo.code", "repo.pulls", "repo.issues", "repo.actions"]})["id"]
        do("PUT", f"teams/{team}/members/ghost-reviewer")
        secret = proof.secrets.token_hex(20)
        sh("docker", "exec", NAME, "forgejo", "forgejo-cli", "actions", "register", "--secret", secret, "--name", "lab", "--labels", "lab:host", "--scope", "acme")
        sh("docker", "run", "-d", "--name", runner, "--network", net, "--entrypoint", "sh", RUNNER, "-c",
           f"cd /tmp && forgejo-runner create-runner-file --instance http://{NAME}:3000 --secret {secret} --name lab --connect && "
           "printf 'runner:\\n  capacity: 6\\n  labels: [\"lab:host\"]\\n' > c.yml && forgejo-runner daemon -c c.yml")

        def put(repo, files, message, branch="main", **more):
            files = [{"operation": "create", "path": path, "content": base64.b64encode(text.encode()).decode()} for path, text in files.items()]
            return do("POST", f"repos/{repo}/contents", {"branch": branch, "message": message, "files": files, **more})["commit"]["sha"]

        def ended(repo, but=0):
            runs = do("GET", f"repos/{repo}/actions/runs?limit=50")["workflow_runs"]
            return runs and sum(r["status"] in ("running", "waiting", "blocked") for r in runs) == but
        put("acme/other", {".github/workflows/ok.yml": FLOWS["ok.yml"]}, "one")
        until(lambda: ended("acme/other"))
        # Which folder's workflows it runs, where there are several: the first of FOLDERS there is, alone.
        # Even one with nothing to run in it turns the others off.
        took = {}
        sha = put("acme/other", {".gitea/workflows/README.md": "nothing here\n"}, "no workflow")
        time.sleep(15)
        if do("GET", f"repos/acme/other/actions/runs?head_sha={sha}")["workflow_runs"]:
            raise SystemExit("it runs .github's workflows beside a .gitea folder without one")
        for folder in reversed(FOLDERS[:-1]):
            sha = put("acme/other", {f"{folder}/{folder.split('/')[0][1:]}.yml": FLOWS["ok.yml"]}, folder)
            until(lambda: do("GET", f"repos/acme/other/actions/runs?head_sha={sha}")["workflow_runs"] and ended("acme/other"))
            took[folder] = [r["workflow_id"] for r in do("GET", f"repos/acme/other/actions/runs?head_sha={sha}")["workflow_runs"]]
        if took != {folder: [f"{folder.split('/')[0][1:]}.yml"] for folder in FOLDERS[:-1]}:
            raise SystemExit(f"it takes its workflows from elsewhere: {took}")
        quiet = put("acme/other", {".forgejo/workflows/quiet.yml": QUIET}, "quiet", new_branch="quiet")
        lied = put("acme/other", {".forgejo/workflows/lies.yml": LIAR}, "lies")
        for commit in (quiet, lied):
            until(lambda: do("GET", f"repos/acme/other/actions/runs?head_sha={commit}")["workflow_runs"] and ended("acme/other"))
            until(lambda: any(" / liar" in row["context"] and row["status"] != "pending" for row in do("GET", f"repos/acme/other/commits/{commit}/statuses?limit=50")), 30)
        do("POST", "repos/acme/other/branch_protections", {"rule_name": "quiet", "enable_status_check": True, "status_check_contexts": [
            "Quiet / off (pull_request)", "Quiet / behind (push)", "Quiet / liar (push)"]})
        wrote = do("GET", f"repos/acme/other/commits/{lied}/statuses?limit=50")
        if not {"lab / deployed", "CI / good (push)", "Lies / never (push)"} <= {row["context"] for row in wrote}:
            raise SystemExit(f"the job could not write its own statuses: {[(row['context'], row['description']) for row in wrote]}")
        print("a job's own token sets a status whose maker is", {json.dumps((row.get("creator") or {}).get("login")) for row in wrote if row["context"] == "lab / deployed"},
              "and a workflow's is of", {json.dumps((row.get("creator") or {}).get("login")) for row in wrote if row["description"].startswith("Failing")})
        green = put("acme/app", {".github/workflows/ok.yml": FLOWS["ok.yml"]}, "only good")
        until(lambda: ended("acme/app"))
        red = put("acme/app", {f".github/workflows/{name}": FLOWS[name] for name in ("ci.yml", "slow.yml")}, "one bad")
        until(lambda: ended("acme/app", 1))
        number = next(r["index_in_repo"] for r in do("GET", "repos/acme/app/actions/runs")["workflow_runs"] if r["workflow_id"] == "ci.yml")
        for left in (2, 1, 0):
            try:
                again(number)
                break
            except urllib.error.HTTPError:          # 500 now and then, while its small database is busy with the runner
                if not left:
                    raise
                time.sleep(3)
        time.sleep(2)
        until(lambda: ended("acme/app", 1) and sum(t["run_number"] == number for t in do("GET", "repos/acme/app/actions/tasks?limit=50")["workflow_runs"]) == 10)
        do("POST", "repos/acme/app/actions/workflows/ok.yml/dispatches", {"ref": "main"})
        for state in ("pending", "success"):
            do("POST", f"repos/acme/app/statuses/{red}", {"context": "lab / deployed", "state": state})
        do("POST", f"repos/acme/app/statuses/{red}", {"context": "CI / Bad one (push)", "state": "success", "target_url": f"/acme/app/actions/runs/{number}/jobs/1"}, "writer")
        do("POST", "repos/acme/app/forks", {"organization": "acme-work"})
        pull = put("acme-work/app", {"x.txt": "x\n"}, "work", new_branch="agent/issue-9")
        opened = do("POST", "repos/acme/app/pulls", {"head": "acme-work:agent/issue-9", "base": "main", "title": "Nine"})["number"]
        for rule, contexts in (("main", ["CI / good (push)", "lab / deployed"]), ("by-pattern", ["CI / *"])):
            if rule != "main":
                do("POST", "repos/acme/app/branches", {"new_branch_name": rule, "old_ref_name": green})
            do("POST", "repos/acme/app/branch_protections", {"rule_name": rule, "enable_status_check": True, "status_check_contexts": contexts})
        do("POST", "repos/acme/app/branches", {"new_branch_name": "agent/issue-9", "old_ref_name": green})
        time.sleep(8)
        token = do("POST", "users/ghost-reviewer/tokens", {"name": "read", "scopes": ["read:repository", "read:issue"]}, "ghost-reviewer")["sha1"]
        asks: dict = {}

        def ask(path, params):
            url = f"http://127.0.0.1:{proof.port}/api/v1/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": f"token {token}"}), timeout=60) as answer:
                    status, headers, raw = answer.status, dict(answer.headers.items()), answer.read()
            except urllib.error.HTTPError as error:
                status, headers, raw = error.code, dict(error.headers.items()), error.read()
            total = next((v for k, v in headers.items() if k.lower() == "x-total-count"), None)
            asks.setdefault(asked(path, params), [[status, total, keep(json.loads(raw)) if status == 200 else {}]])
            return status, headers, raw
        numbers = {"quiet": quiet, "lied": lied, "red": red, "green": green, "pull": pull, "number": opened}
        checks.meaning(checks.Meaning(), checks.client(ask), numbers)
        with open(checks.FIXTURE, "w", encoding="utf-8") as handle:
            json.dump({"image": proof.IMAGE, "runner": RUNNER, "numbers": numbers, "asks": asks}, handle, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
        print(f"the same meaning; {len(asks)} answers kept, {os.path.getsize(checks.FIXTURE)} bytes")
        return 0
    finally:
        clean()


def keep(value):
    """An answer without what nothing reads. A run's own times stay (`created`)."""
    if isinstance(value, dict) and "workflow_runs" in value:
        return {"total_count": value["total_count"], "workflow_runs": [keep(row) for row in value["workflow_runs"]]}
    if isinstance(value, dict) and "index_in_repo" in value:
        return {k: ({"login": v["login"], "id": v["id"]} if k == "trigger_user" else v) for k, v in value.items() if k not in ("repository", "event_payload", "duration")}
    if isinstance(value, dict) and value.get("encoding"):
        return {k: value[k] for k in ("path", "type", "sha", "size", "encoding", "content", "url")}
    if isinstance(value, dict) and "context" in value:
        return {**tickets.keep(value), "target_url": value["target_url"]}
    return [keep(row) for row in value] if isinstance(value, list) else tickets.keep(value)


if __name__ == "__main__":
    sys.exit(main())
