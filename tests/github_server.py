"""GitHub's own addresses, answered on this machine from a fake organisation
(tests/fake_github.py), for a test that needs the real client in between: what
it refuses, and what it sends (tests/test_split_tick.py). Every request is
kept in `asked`; one it has no answer for is in `unknown` too, and gets a 404."""

import http.server
import json
import re
import threading
import urllib.parse

import fake_github as fx
from fake_github import ACTIONS_BOT, RUN_INFOS, graphql_actor

ERRORS = {"errors": [{"message": "not here"}]}


def graphql_comment(row: dict) -> dict:
    login = (row.get("user") or {}).get("login") or ""
    return {"databaseId": row["id"], "body": row["body"], "createdAt": row["created_at"], "updatedAt": row.get("updated_at") or row["created_at"], "url": "", "author": graphql_actor({"login": login})}


class GitHubServer:
    def __init__(self, world, org: str, control: str):
        self.world, self.org, self.control = world, org, control
        self.asked, self.unknown, self.made = [], [], []
        ours = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _any(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw) if raw else {}
                at = urllib.parse.urlsplit(self.path)
                asked = (self.command, urllib.parse.unquote(at.path), dict(urllib.parse.parse_qsl(at.query)), body)
                ours.asked.append(asked)
                said = ours.graphql(body) if at.path == "/graphql" else ours.rest(*asked)
                if said is None:
                    ours.unknown.append(asked)
                out = json.dumps({"message": "Not Found"} if said is None else said).encode()
                self.send_response(404 if said is None else 200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _any

            def log_message(self, *_args):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def about(self, repo: str) -> list:
        """What was asked of this repository: (method, the rest of its address or the query's first words)."""
        out = []
        for method, path, query, body in self.asked:
            if path == "/graphql" and repo in json.dumps(body.get("variables")).replace('"', " ").split():
                out.append((method, "graphql", query, body))
            elif path == f"/repos/{self.org}/{repo}" or path.startswith(f"/repos/{self.org}/{repo}/"):
                out.append((method, path.removeprefix(f"/repos/{self.org}/{repo}").lstrip("/"), query, body))
        return out

    # ------------------------------------------------------------ what it says

    def items(self, repo: str) -> list:
        return (self.world.control_issues if repo == self.control else []) + self.world.items.get(repo, [])

    def graphql(self, body: dict):
        text, given = body.get("query") or "", body.get("variables") or {}
        repo, number = given.get("name"), given.get("number")
        if "labels:[$label]" in text:
            rows = [row for row in self.items(repo) if "pull_request" not in row and given["label"] in {label["name"] for label in row["labels"]}]
            nodes = [{"number": row["number"], "title": row["title"], "state": row["state"].upper(), "author": graphql_actor(row["user"])} for row in rows]
            return {"data": {"repository": {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}
        if "states:CLOSED" in text:
            names = re.findall(r"(r[0-9]+):repository", text)
            none = {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}
            return {"data": {name: {"issues": none} for name in names or ["repository"]}}
        if "issueOrPullRequest(number:" in text:
            out = {}
            for alias, name, asked in re.findall(r"(r[0-9]+):repository\(owner:\$owner,name:\$(n[0-9]+)\)\{((?:i[0-9]+:issueOrPullRequest\(.*?\}\}\}\} )+)\}", text):
                out[alias] = {}
                for which in re.findall(r"(?:^| )i([0-9]+):", asked):
                    rows = [graphql_comment(row) for row in self.world.comment_map.get((given[name], int(which)), [])]
                    out[alias][f"i{which}"] = {"comments": {"totalCount": len(rows), "pageInfo": {"hasNextPage": False}, "nodes": rows}}
            return {"data": out} if out else ERRORS
        if "nodes(ids:" in text and "lastEditedAt" in text:      # github.py `edited_comments`: GitHub's own record of edits
            edited = set(getattr(self.world, "edited_nodes", ()) or ())
            return {"data": {"nodes": [{"__typename": "IssueComment", "id": i, "lastEditedAt": "2026-11-27T19:00:01Z" if i in edited else None}
                                       for i in given.get("ids") or []]}}
        if "userContentEdits" in text:
            row = next((row for row in self.items(repo) if row["number"] == number), None)
            none = {"totalCount": 0, "nodes": []}
            return {"data": {"repository": {"issue": {"author": {"login": row["user"]["login"]}, "userContentEdits": none, "comments": {"pageInfo": {"hasNextPage": False}, "nodes": []}}}}} if row else ERRORS
        return ERRORS                   # a batch the caller reads one by one instead

    def rest(self, method: str, path: str, query: dict, body: dict):
        world = self.world
        if path == f"/orgs/{self.org}/repos" or path == "/installation/repositories":
            return world.repos if path.startswith("/orgs") else {"repositories": world.repos}
        if path == "/search/issues":
            return {"total_count": 0, "items": []}
        if path == "/rate_limit":
            return {"resources": {}}
        found = re.fullmatch(rf"/repos/{re.escape(self.org)}/([^/]+)(?:/(.*))?", path)
        if found is None:
            return None
        repo, rest = found.group(1), found.group(2) or ""
        if method != "GET":
            self.made.append((method, repo, rest, body))
            if rest == "issues":
                row = {"number": 900 + len(self.made), "title": body["title"], "state": "open", "body": body["body"], "labels": [{"name": name} for name in body["labels"]], "user": {"login": ACTIONS_BOT}, "created_at": "2026-12-22T00:00:00Z"}
                if repo == self.control:
                    world.control_issues.append(row)
                return row
            return {"id": 5_000_000_000 + len(self.made), "number": 1}
        if not rest:
            return next((row for row in world.repos if row["name"] == repo), {"name": repo, "full_name": f"{self.org}/{repo}", "default_branch": "main", "private": True, "archived": False, "fork": False})
        if rest == "issues":
            wanted = set(query["labels"].split(",")) if query.get("labels") else set()
            return [row for row in self.items(repo) if wanted <= {label["name"] for label in row["labels"]} and query.get("state", "open") in ("all", row["state"])]
        one = re.fullmatch(r"issues/([0-9]+)(?:/(comments|timeline|events))?", rest)
        if one:
            number = int(one.group(1))
            if not one.group(2):
                return next((row for row in self.items(repo) if row["number"] == number), None)
            if one.group(2) == "comments":     # with the node id GitHub gives every comment
                return [{**c, "node_id": c.get("node_id") or f"IC_{c.get('id')}"} for c in world.comment_map.get((repo, number), [])]
            return world.events.get((repo, number), [])
        if rest == "issues/comments":
            return world.repo_comments(self.org, repo, query.get("since", ""))
        one = re.fullmatch(r"pulls/([0-9]+)(?:/(files|commits))?", rest)
        if one:
            return [] if one.group(2) else world.pulls.get((repo, int(one.group(1))))
        if rest == "pulls":
            return world._branch_pulls(repo, query["head"].split(":", 1)[1], query.get("state", "open")) if query.get("head") else []
        one = re.fullmatch(r"commits/([^/]+)(?:/(check-runs|status|statuses))?", rest)
        if one:
            sha = one.group(1)
            return {"check-runs": {"check_runs": world.checks.get((repo, sha), [])}, "status": {"statuses": world.status_map.get((repo, sha), [])},
                    "statuses": world.status_map.get((repo, sha), []), None: world.commits.get((repo, sha), {"sha": fx.SHA})}[one.group(2)]
        one = re.fullmatch(r"actions/runs/([0-9]+)", rest)
        if one:
            return world.bad_runs.get(int(one.group(1)), RUN_INFOS.get(int(one.group(1))))
        one = re.fullmatch(r"actions/(?:workflows/([^/]+)/)?runs", rest)
        if one:
            rows = world.workflow_runs(self.org, repo, one.group(1)) if one.group(1) else world.runs
            return {"total_count": len(rows), "workflow_runs": rows}
        if rest.startswith("compare/"):
            base, head = rest.removeprefix("compare/").split("...")
            return {"status": world.compare_status(self.org, repo, base, head), "merge_base_commit": {"sha": base}, "commits": [], "files": []}
        if rest.startswith("git/trees/"):
            return {"tree": [{"path": name, "type": "blob"} for name in world.tree_paths(self.org, repo, rest.rsplit("/", 1)[1])], "truncated": False}
        if rest == "labels" or rest == "milestones" or rest.startswith(("releases", "deployments")):
            return []
        return None
