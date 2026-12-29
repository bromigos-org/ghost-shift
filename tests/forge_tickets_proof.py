"""Asks a real Forgejo, in a container of its own, what
tests/test_forge_tickets.py `meaning` expects of a ticket, and keeps the
answers for that test. Its webhook tells this script of each edit, as it will
tell the broker. Then, with a real runner and not kept: what a job's own token
can do to a ticket's labels, and what the engine makes of it (`by_a_job`). Run it when the lab's Forgejo changes version:

    python3 tests/forge_tickets_proof.py [image]

Needs Docker. Everything it makes is in that container, and goes with it.
"""
import base64
import http.server
import json
import os
import sys
import threading
import time
import unittest
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forge_proof as proof  # noqa: E402
import test_forge_tickets as checks  # noqa: E402
from agentlib.forgetickets import JOBS, digest  # noqa: E402

NAME = "agents-forge-tickets-proof"
RUNNER = "code.forgejo.org/forgejo/runner:13.3.0"
JOB = "on: [push]\njobs:\n  one: {runs-on: lab, steps: [{env: {T: \"${{ github.token }}\"}, run: \"echo $T > /tmp/word; sleep 90\"}]}\n"
PULL = {"story": 1, "dropped": 2, "done": 3, "long": 4}


def by_a_job(client) -> None:
    """A job's own token opens a ticket with a label already on it, and deletes a label that was on one."""
    do, sh, runner, repo = proof.do, proof.sh, f"{NAME}-runner", "repos/acme/jobs"
    sh("docker", "network", "create", NAME)
    sh("docker", "network", "connect", NAME, NAME)
    proof.port = int(sh("docker", "port", NAME, "3000").stdout.split(":")[-1])          # another one now
    do("POST", "orgs/acme/repos", {"name": "jobs", "default_branch": "main", "auto_init": True})
    do("PATCH", repo, {"has_actions": True})
    secret = proof.secrets.token_hex(20)
    sh("docker", "exec", NAME, "forgejo", "forgejo-cli", "actions", "register", "--secret", secret, "--name", "lab", "--labels", "lab:host", "--scope", "acme")
    sh("docker", "run", "-d", "--name", runner, "--network", NAME, "--entrypoint", "sh", RUNNER, "-c",
       f"cd /tmp && forgejo-runner create-runner-file --instance http://{NAME}:3000 --secret {secret} --name lab --connect && "
       "printf 'runner:\\n  labels: [\"lab:host\"]\\n' > c.yml && forgejo-runner daemon -c c.yml")
    do("POST", f"{repo}/contents/.forgejo/workflows/one.yml", {"content": base64.b64encode(JOB.encode()).decode(), "message": "x", "branch": "main"})
    for _ in range(90):
        word = sh("docker", "exec", runner, "cat", "/tmp/word", check=False).stdout.strip()
        if word:
            break
        time.sleep(1)

    def job(method, path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{proof.port}/api/v1/{path}", data=None if body is None else json.dumps(body).encode(), method=method,
                                         headers={"Content-Type": "application/json", "Authorization": f"token {word}"})
        with urllib.request.urlopen(request, timeout=30) as answer:
            return json.loads(answer.read() or b"null")
    ours = next(label["id"] for label in do("GET", "orgs/acme/labels") if label["name"] == checks.READY)
    hold = do("POST", "orgs/acme/labels", {"name": "hold", "color": "#00aabb"})["id"]
    opened = job("POST", f"{repo}/issues", {"title": "a job's", "body": "x", "labels": [ours]})
    assert opened["user"]["id"] == JOBS and [label["name"] for label in opened["labels"]] == [checks.READY], opened
    mine = job("POST", f"{repo}/labels", {"name": "mine", "color": "#00aabb"})["id"]
    person = do("POST", f"{repo}/issues", {"title": "a person's", "body": "x"}, "owner")["number"]
    do("POST", f"{repo}/issues/{person}/labels", {"labels": [checks.READY, "hold"]})
    job("POST", f"{repo}/issues/{person}/labels", {"labels": [mine]})
    job("DELETE", f"{repo}/labels/{mine}")
    put = do("POST", f"{repo}/issues", {"title": "another's", "body": "x"}, "owner")["number"]
    job("PUT", f"{repo}/issues/{put}/labels", {"labels": [ours]})
    for what, number in (("opened with the label", opened["number"]), ("all labels of a ticket set at once", put), ("a label of its own deleted", person)):
        rows = do("GET", f"{repo}/issues/{number}/timeline")
        found = client.issue("acme", "jobs", number)
        print(f"a job: {what}: the events", [(row["type"], row["user"]["id"], (row.get("label") or {}).get("name")) for row in rows],
              "the engine sees", sorted(label["name"] for label in found["labels"]), found.get("labels_by_jobs"))
    assert hold and not client.issue("acme", "jobs", opened["number"])["labels"], "a job's ticket is not started by the label it brings"
    assert not client.issue("acme", "jobs", put)["labels"], "nor another's by the labels it sets"
    assert {label["name"] for label in client.issue("acme", "jobs", person)["labels"]} == {checks.READY, "hold"}, "and no job makes a ticket unreadable"


def main() -> int:
    do, sh = proof.do, proof.sh
    users = ("owner", "author", "writer")
    proof.WORDS.update({user: proof.secrets.token_hex(12) for user in users})
    kept, wrong = {}, []

    class Hook(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            event = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            comment, action = event.get("comment"), event.get("action")
            text = comment or event.get("issue") or {}
            was = (event.get("changes") or {}).get("body")
            if action in ("opened", "created") or (action == "edited" and was):
                kept.setdefault(str((event.get("issue") or {}).get("number")), []).append(
                    {"comment": comment["id"] if comment else None, "at": text["updated_at"], "editor": {"login": event["sender"]["login"], "id": event["sender"]["id"]},
                     "before": digest(was["from"]) if action == "edited" else None, "after": digest(text["body"])})
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass
    sh("docker", "rm", "-f", "-v", NAME, f"{NAME}-runner", check=False)
    sh("docker", "network", "rm", NAME, check=False)
    gateway = sh("docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}").stdout.strip()
    hooks = http.server.HTTPServer((gateway, 0), Hook)
    threading.Thread(target=hooks.serve_forever, daemon=True).start()
    try:
        sh("docker", "run", "-d", "--name", NAME, "-p", "127.0.0.1::3000", "-e", "FORGEJO__security__INSTALL_LOCK=true", "-e", "FORGEJO__database__DB_TYPE=sqlite3",
           "-e", f"FORGEJO__webhook__ALLOWED_HOST_LIST={gateway}", proof.IMAGE)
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
        do("POST", "orgs", {"username": "acme"})
        do("POST", "orgs/acme/repos", {"name": "app", "default_branch": "main", "auto_init": True})
        for user, may in (("owner", "admin"), ("author", "read"), ("writer", "write")):
            do("PUT", f"repos/acme/app/collaborators/{user}", {"permission": may})
        do("POST", "repos/acme/app/hooks", {"type": "forgejo", "active": True, "events": ["issues", "issue_comment"],
                                            "config": {"url": f"http://{gateway}:{hooks.server_port}/", "content_type": "json"}})
        for label in (checks.READY, "not planned"):
            do("POST", "orgs/acme/labels", {"name": label, "color": "#00aabb"})
        for label in ("hold", "nice"):          # of the repository, as a job can make one: the first is a look-alike, the second decides nothing
            do("POST", "repos/acme/app/labels", {"name": label, "color": "#00aabb"})
        do("POST", "repos/acme/app/milestones", {"title": "Soon"})
        issues = "repos/acme/app/issues"
        for title, body in (("One", "first"), ("Two", "x"), ("Three", "x"), ("Four", "x")):
            do("POST", issues, {"title": title, "body": body}, "author")
        first = 0
        for method, path, body, user in (
                ("POST", "1/labels", {"labels": [checks.READY]}, "owner"), ("DELETE", f"1/labels/{checks.READY}", None, "writer"), ("POST", "1/labels", {"labels": [checks.READY]}, "owner"),
                ("POST", "1/comments", {"body": "ready: yes"}, "author"),
                ("POST", "1/comments", {"body": f"from the broker{checks.KEY}"}, "owner"),
                ("PATCH", "comments/{first}", {"body": "changed by another"}, "writer"), ("PATCH", "1", {"title": "One, renamed"}, "writer"),
                ("PATCH", "1", {"body": "second\r\n  \ttab \u00e9"}, "writer"),
                ("POST", "2/labels", {"labels": ["not planned"]}, "owner"), ("PATCH", "2", {"state": "closed"}, "owner"),
                ("PATCH", "3", {"state": "closed"}, "owner"), ("PATCH", "3", {"state": "open"}, "owner")):
            made = do(method, f"{issues}/{path.format(first=first)}", body, user)
            if path == "1/comments" and not first:
                first = made["id"]          # not 1: the forge numbers a label's event among the comments
            time.sleep(1.1)
        for n in range(60):
            do("POST", f"{issues}/4/comments", {"body": f"c{n}"}, "author")
        do("POST", f"{issues}/4/labels", {"labels": ["hold", "nice", checks.READY]}, "owner")
        for branch in ("agent/issue-3", "agent/issue-4"):
            do("POST", f"repos/acme/app/contents/{branch[-1]}.txt", {"content": "eA==", "message": "x", "new_branch": branch}, "writer")
        merged = do("POST", "repos/acme/app/pulls", {"head": "agent/issue-3", "base": "main", "title": "Three", "body": "Closes acme/app#3"}, "writer")["number"]
        still = do("POST", "repos/acme/app/pulls", {"head": "agent/issue-4", "base": "main", "title": "Four", "body": "Part of #4"}, "writer")["number"]
        # The number of its comments counts the reviews there were when the last comment came: here two, one with a line's comment and one taken back.
        # The approval after it isn't in the number yet, and one only asked for or only begun never is.
        reviews = f"repos/acme/app/pulls/{merged}/reviews"
        do("POST", f"repos/acme/app/pulls/{merged}/requested_reviewers", {"reviewers": ["author"]}, "writer")
        do("POST", reviews, {"event": "COMMENT", "body": "a look", "comments": [{"path": "3.txt", "body": "why x?", "new_position": 1}]}, "author")
        back = do("POST", reviews, {"event": "REQUEST_CHANGES", "body": "not yet"}, "owner")["id"]
        do("POST", f"{issues}/{merged}/comments", {"body": "on a pull request"}, "owner")
        do("POST", f"{reviews}/{back}/dismissals", {"message": "it is now"}, "owner")
        do("POST", reviews, {"event": "APPROVED", "body": "good"}, "owner")
        do("POST", reviews, {"event": "PENDING", "body": "half a thought"}, "author")
        # A review of many comments is one entry of the timeline and many of its pages.
        do("POST", f"repos/acme/app/pulls/{still}/reviews", {"body": "see", "event": "COMMENT", "comments": [{"path": "4.txt", "body": f"r{n}", "new_position": 1} for n in range(20)]}, "owner")
        for n in range(45):
            do("POST", f"{issues}/{still}/comments", {"body": f"p{n}"}, "author")
        do("POST", f"{issues}/{still}/labels", {"labels": ["hold", "nice", checks.READY]}, "owner")
        time.sleep(7)
        do("POST", f"repos/acme/app/pulls/{merged}/merge", {"Do": "squash"}, "owner")
        for n in range(60):
            do("POST", issues, {"title": f"more {n}", "body": "x"}, "author")
        time.sleep(4)
        numbers = {**PULL, "pull": merged, "open pull": still, "open": 63}
        asks: dict = {}

        def ask(path, params):
            status, headers, raw = proof.http("GET", path + ("?" + urllib.parse.urlencode(params) if params else ""))
            total = next((v for k, v in headers.items() if k.lower() == "x-total-count"), None)
            asks.setdefault(checks.asked(path, params), [[status, total, keep(json.loads(raw)) if status == 200 else {}]])
            return status, headers, raw
        client = checks.client(ask, lambda repo, number: kept.get(str(number), []))
        checks.meaning(checks.Meaning(), client, numbers)
        out = checks.FIXTURE
        with open(out, "w", encoding="utf-8") as handle:
            json.dump({"image": proof.IMAGE, "numbers": numbers, "edits": {k: v for k, v in kept.items() if k in ("1", "3")}, "asks": asks}, handle, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
        print(f"the same meaning; {len(asks)} answers kept, {os.path.getsize(out)} bytes", flush=True)
        by_a_job(checks.client(lambda path, params: proof.http("GET", path + ("?" + urllib.parse.urlencode(params) if params else "")), lambda *_: []))
        return 0
    finally:
        hooks.shutdown()
        sh("docker", "rm", "-f", "-v", NAME, f"{NAME}-runner", check=False)
        sh("docker", "network", "rm", NAME, check=False)


def keep(value):
    """An answer without what nothing reads."""
    if isinstance(value, dict):
        if "login" in value:
            return {"login": value["login"], "id": value["id"]}
        gone = ("verification", "permissions", "internal_tracker", "stats", "last_login", "created", "assets", "original_author", "original_author_id", "pin_order", "ref_issue")
        small = {k: ({"full_name": v.get("full_name")} if k == "repository" and isinstance(v, dict) else keep(v)) for k, v in value.items() if k not in gone}
        return {k: v for k, v in small.items() if not k.endswith("url") or k in ("issue_url", "pull_request_url", "html_url") or "exclusive" in value}      # a label's says whose it is
    return [keep(v) for v in value] if isinstance(value, list) else value


if __name__ == "__main__":
    sys.exit(main())
