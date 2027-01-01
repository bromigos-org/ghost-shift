"""An in-memory stand-in for agentlib.github.GitHub, plus builders for the
objects the planner reads. The organisation here is made up ("acme"): the
tests are about the rules, not about any one business."""

from __future__ import annotations

import dataclasses
import functools
import json
import os
import re
import shutil
import sys
import threading
import types
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import config, markers, projects  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

ORG = "acme"
CONTROL = "control"
BOT = "acme-agent[bot]"
OWNER = "alice"
NOW = datetime(2026, 11, 27, 20, 0, 0, tzinfo=timezone.utc)  # Friday, 12:00 in Los Angeles
SHA = "a" * 40
SHA2 = "b" * 40
TIP = "c" * 40  # the default branch's tip, unless a test moves it
EPOCH = "20261127T190000Z"  # labeled() below: one hour before NOW
# The files the stand-in change touches, as the reviewer is shown them.
CHANGED = sorted(["src/parser.py", "src/new.py", "tests/test_new.py"])


def unmoved(registry):
    """The same list with every repository still on GitHub."""
    return dataclasses.replace(registry, projects=tuple(dataclasses.replace(p, home=projects.DEFAULT_HOME) for p in registry.projects))


def _nothing_moved(real):
    """`projects.load_homes` for the tests: this repository's own projects.yml is read as if nothing had moved. Their
    repositories are made up, and once one real repository has moved, the engine refuses every name the list doesn't
    have (agentlib/repohome.py `home`), as it should. A test about a move brings its own list, or names the file:
    what a caller gives a path for is read as it is, and so is a list that doesn't load."""
    @functools.wraps(real)
    def load_homes(path=None):
        return real(path) if path is not None or getattr(_SETTINGS, "own", False) else unmoved(real())
    return load_homes


def _own_settings(real):
    """`config.parse` (and so `config.load`): a business file whose control repository is in this repository's own
    projects.yml is held to that list as it is, since what it may say can depend on where that repository lives
    (`ledger_sources.reviews: store`, agentlib/config.py `_runs_on_the_forge`). A made-up one's is on GitHub."""
    @functools.wraps(real)
    def parse(text, *args, **more):
        control = re.search(r"^control_repo:\s*[\"']?([\w.-]+)", text, re.M) if isinstance(text, str) else None
        before = getattr(_SETTINGS, "own", False)
        try:
            _SETTINGS.own = bool(control) and any(p.name.lower() == control[1].lower() for p in _real_homes().projects)
        except projects.ProjectsError:
            _SETTINGS.own = True        # the list doesn't load: whoever asks for it is told so
        try:
            return real(text, *args, **more)
        finally:
            _SETTINGS.own = before
    return parse


def _no_ledger_moved(real):
    """`config.load` for the tests: this repository's own settings, with every ledger still on GitHub. The tests keep
    their ledgers as issues of a made-up control repository; once business.yml has one in the store (`ledger_sources`),
    the readers ask the store for it alone, and find nothing. A test about a ledger that moved brings its own
    settings, or names the file: what a caller gives a path for is read as it is."""
    @functools.wraps(real)
    def load(path=None, *args, **more):
        cfg = real(path, *args, **more)
        return cfg if path is not None else dataclasses.replace(cfg, ledger_sources={})
    return load


_SETTINGS = threading.local()
_real_homes = projects.load_homes
projects.load_homes = _nothing_moved(_real_homes)
config.parse = _own_settings(config.parse)
config.load = _no_ledger_moved(config.load)


def enough_disk(test, machine) -> None:
    """Fails `test` with the reason when the run it just started on `machine`
    (its RUNNER_TEMP) was refused for too little free disk. work.run's shell
    check (`shell_health`, MIN_FREE_DISK_BYTES) never starts the model with less
    than 1 GiB free; on the lab forge's runners (#2862) that showed for a day as
    `1 != 0 : agent: run` in some 20 tests of whole runs, naming no cause. A run
    stopped for anything else is left to the test."""
    try:
        with open(os.path.join(machine, "agent-run.json"), encoding="utf-8") as handle:
            cause = json.load(handle).get("cause")
    except (OSError, ValueError):
        return
    if cause == "disk_full":
        free = shutil.disk_usage(machine).free // (1024 * 1024)
        test.fail(f"not enough free disk on this machine for a whole run: {free} MB free now under {machine}, and the engine starts "
                  "no model with less than 1024 MB (work.MIN_FREE_DISK_BYTES). Give the machine more room; the test says nothing about the change")


def own_business():
    """This repository's business.yml. For what EVERY business's file must
    hold (it loads; the workflows match its `accounts.source`; its owner is
    one of its people), never for its values: those are one business's, and
    a copy for another business runs this suite (tests/make_copy.py). This
    business's own values are asserted in tests/test_this_business.py alone;
    tests/test_workflows.py fails when another test reads the file itself."""
    from agentlib import config as _config
    return _config.load()


def taken_copy() -> bool:
    """Whether this is another company's control repository: one a take wrote
    (scripts/engine.py leaves `.engine.json`; the engine's own repository has
    none). Its organisation may be this one's (the sandbox company's is), so
    `org` alone never says whose files these are."""
    from agentlib import config as _config
    return os.path.isfile(os.path.join(_config.repo_root(), ".engine.json"))


def own_policy():
    """This repository's policy.yml, on the same terms as `own_business`."""
    from agentlib import policy as _policy
    return _policy.load()


def answer(verdict="approve", risk="low", reasons=(), reviewed=None, omitted=(), complete=True, limitations=()) -> str:
    """A reviewer's answer in the shape the parser takes (agentlib/verdict.py):
    by default one that covers every file of CHANGED."""
    return json.dumps({"verdict": verdict, "reasons": list(reasons), "risk": risk, "reviewed_paths": list(CHANGED if reviewed is None else reviewed),
                       "omitted_paths": list(omitted), "complete": complete, "limitations": list(limitations)})

BUSINESS = """
business: Acme
org: acme
control_repo: control
bot_login: "acme-agent[bot]"
allowed_actors:
  - alice
runners:
  lane: acme-lab
  public: ubuntu-latest
exclude_repos:
  - paused
  - "*-archive"
skip_archived: true
skip_forks: true
scope:
  include_public: true
labels:
  ready: agent-ready
  filed: agent-filed
  pr: agent
  working: agent-working
  stuck: agent-stuck
  blocked: agent-blocked
  digest: digest
  state: agent-state
limits:
  max_parallel_work: 2
  max_new_work_per_tick: 4
  max_fix_attempts: 2
  no_checks_grace_minutes: 10
  timeout_minutes: 90
review:
  gateway_url: http://gateway.example:4000
  prefilter_model: hive
  gate_model: big-model
  second_reviewer: claude
  # The fixtures' gate names say no family: named here, as a business names
  # its gateway's (a gate of unknown family never gates anything).
  model_families:
    big-model: gpt
    spare-model: gpt
merge_method: squash
timezone: America/Los_Angeles
"""


def cfg(**limits) -> config.Config:
    text = BUSINESS
    for key, value in limits.items():
        if f"  {key}:" in text:
            lines = [f"  {key}: {value}" if line.startswith(f"  {key}:") else line for line in text.splitlines()]
            text = "\n".join(lines) + "\n"
        else:
            text = text.replace("limits:\n", f"limits:\n  {key}: {value}\n")
    return config.parse(text)


def gated_cfg() -> config.Config:
    """The business with `scope.control_repo: gated` (docs/security.md, "What
    ghosts never change")."""
    return config.parse(BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n"))


def ago(**kwargs) -> str:
    return markers.iso(NOW - timedelta(**kwargs))


def repo(name, public=False, archived=False, fork=False, default_branch="main"):
    return {
        "name": name, "visibility": "public" if public else "private", "private": not public,
        "archived": archived, "fork": fork, "default_branch": default_branch, "owner": {"login": ORG},
    }


def issue(number, labels=(), user=OWNER, title="Do the thing"):
    return {"number": number, "title": title, "labels": [{"name": l} for l in labels], "user": {"login": user}, "state": "open"}


def pr_item(number, labels=("agent",), user=BOT):
    item = issue(number, labels, user, title="A pull request")
    item["pull_request"] = {"url": "x"}
    return item


def pull(number, issue_number, repo_name="app", sha=SHA, mergeable=True, draft=False, created=None, base="main", head_repo=None, ref=None, user=BOT):
    return {
        "number": number, "state": "open", "draft": draft, "mergeable": mergeable, "user": {"login": user},
        "created_at": created or ago(hours=2),
        "head": {"ref": ref or f"agent/issue-{issue_number}", "sha": sha, "repo": {"full_name": head_repo or f"{ORG}/{repo_name}"}},
        "base": {"ref": base, "repo": {"full_name": f"{ORG}/{repo_name}"}},
        "labels": [{"name": "agent"}],
    }


def labeled(label, actor=OWNER, at=None):
    return {"event": "labeled", "label": {"name": label}, "actor": {"login": actor}, "created_at": at or ago(hours=1)}


def comment(body, user=BOT, at=None, id=1):
    return {"id": id, "body": body, "user": {"login": user}, "created_at": at or ago(minutes=30)}


def check(name="tests", status="completed", conclusion="success", id=1, app="github-actions"):
    return {"id": id, "name": name, "status": status, "conclusion": conclusion, "app": {"slug": app}, "output": {}}


def run(name, status="in_progress", created=None):
    return {"display_title": name, "status": status, "created_at": created or ago(minutes=5)}


# Workflow runs of the control repository that ledger lines name. A line
# counts only if its run exists, is one of our workflows on the default
# branch, and (for runs with inputs) is about the same thing as the line.
RUN_INFOS: dict[int, dict] = {}
TICK_RUN = 1001
MONTH = "2026-11"  # NOW's month: where the test ledgers live


def register(run, workflow, title="", branch="main", event="workflow_dispatch", created=None, updated=None, status="completed"):
    RUN_INFOS[run] = {"id": run, "path": f".github/workflows/{workflow}", "head_branch": branch, "event": event, "display_title": title,
                      "status": status, "created_at": markers.iso(NOW - timedelta(days=3)) if created is None else created,
                      "updated_at": markers.iso(NOW) if updated is None else updated}
    return run


register(TICK_RUN, "tick.yml", "tick", event="schedule")


def work_run(repo_name, issue_number):
    return register(2_000_000 + (hash((repo_name, issue_number)) % 900_000), "work.yml", f"work {repo_name}#{issue_number} new a1")


def review_run(repo_name, pr_number, sha):
    return register(3_000_000 + (hash((repo_name, pr_number, sha)) % 900_000), "review.yml", f"review {repo_name}#{pr_number} {sha}")


def schedule_run(schedule_id):
    return register(4_000_000 + (hash(schedule_id) % 900_000), "schedule.yml", f"schedule {schedule_id}")


def ledger(repo_name, issue_number, sha, verdict, risk, error="", reasons=("Looks right.",), user=ACTIONS_BOT, at=None, base=TIP, run=None, engine=""):
    """A `Reviews` line. With `engine`, its second row ends the way
    agentlib/verdict.py writes it: `(engine gate)`."""
    run = work_run(repo_name, issue_number) if run is None else run
    body = markers.review_marker(verdict, risk, sha, repo=repo_name, issue=issue_number, error=error, base=base, run=run)
    body += f"\n{repo_name} issue {issue_number}" + (f": Approved (engine {engine})" if engine else "") + "\n" + "\n".join(f"- {r}" for r in reasons)
    return comment(body, user=user, at=at)


def started(repo_name, issue_number, epoch=EPOCH, mode="new", account=1, task="", kind="start", user=ACTIONS_BOT, at=None, run=None):
    if run is None:
        run = work_run(repo_name, issue_number) if kind == "handover" else TICK_RUN
    plain = kind in ("stale", "cancel")
    return comment(markers.run_marker(kind, repo_name, issue_number, epoch, "" if plain else mode, 0 if plain else account, task, run=run) + "\nnote", user=user, at=at)


def opt_comment(body, author=OWNER, id=501, created=None, editors=()):
    """An issue comment as `issue_trust` returns it."""
    return {"id": id, "author": author, "created_at": created or ago(hours=2), "body": body, "editors": list(editors)}


def review_started(repo_name, pr_number, sha, cancel=False, user=ACTIONS_BOT, at=None, run=TICK_RUN):
    """A review-start (or cancel) line of the run ledger."""
    return comment(markers.review_start_marker(repo_name, pr_number, sha, run, cancel=cancel) + "\nnote", user=user, at=at)


def contract(repo_name, issue_number, task, text, kind="original", user=ACTIONS_BOT, at=None, run=None):
    run = work_run(repo_name, issue_number) if run is None else run
    return comment(markers.contract_marker(kind, repo_name, issue_number, task, run) + "\n" + text, user=user, at=at)


def limit(account, source, when=None, user=ACTIONS_BOT, run=None):
    """An `Accounts` line: `source` is `work app#7`, `schedule morning` or `review app#12`."""
    kind, key = source.split(" ", 1)
    if run is None:
        if kind == "work":
            repo_name, issue_number = key.split("#")
            run = work_run(repo_name, int(issue_number))
        elif kind == "schedule":
            run = schedule_run(key)
        else:
            run = register(5_000_000 + (hash(key) % 900_000), "review.yml", f"review {key} {SHA}")
    return comment(markers.account_line(account, when or (NOW - timedelta(hours=1)), source, run), user=user)


def usage(account, utilization, window="seven_day", resets=None, run=None, when=None, user=ACTIONS_BOT, until=None):
    """An `Accounts` usage line, by default from a work run on that account."""
    if run is None:
        run = register(6_000_000 + account * 1000 + int(utilization * 100), "work.yml", f"work app#9{account} new a{account}")
    found = {"window": window, "utilization": utilization, "resets_at": resets or (NOW + timedelta(days=2))}
    return comment(markers.usage_line(account, found, run), user=user, at=when)


def decisions(repo_name, issue_number, pr_number, decided, at=None, run=None, user=ACTIONS_BOT):
    """A `Reviews` line with the decisions an agent recorded in its receipt."""
    run = work_run(repo_name, issue_number) if run is None else run
    return comment(markers.decisions_comment(repo_name, issue_number, pr_number, run, decided), user=user, at=at)


def graphql_actor(actor):
    """A REST actor as GitHub's GraphQL gives it: an app's login without
    `[bot]`, with its type."""
    login = (actor or {}).get("login") if isinstance(actor, dict) else None
    if not login:
        return None
    return {"__typename": "Bot", "login": login.removesuffix("[bot]")} if login.endswith("[bot]") else {"__typename": "User", "login": login}


def graphql_timeline(events) -> dict:
    """REST issue events as GraphQL's timeline of label and title events
    gives them (other kinds are not asked for). One GitHub always dates;
    an event here without a time cannot be said in GraphQL, so the
    timeline says it is not whole and the reader asks REST."""
    nodes, whole = [], True
    kinds = {"labeled": "LabeledEvent", "unlabeled": "UnlabeledEvent", "renamed": "RenamedTitleEvent"}
    for event in events:
        kind = kinds.get(event.get("event"))
        if kind is None:
            continue
        if not event.get("created_at") or (kind != "RenamedTitleEvent" and not (event.get("label") or {}).get("name")):
            whole = False
            continue
        node = {"__typename": kind, "createdAt": event["created_at"], "actor": graphql_actor(event.get("actor"))}
        if kind == "RenamedTitleEvent":
            node.update(previousTitle=(event.get("rename") or {}).get("from"), currentTitle=(event.get("rename") or {}).get("to"))
        else:
            node["label"] = {"name": event["label"]["name"]}
        nodes.append(node)
    return {"pageInfo": {"hasNextPage": not whole}, "nodes": nodes}


def graphql_pull(pull: dict, owner: str, branch: str) -> dict:
    """A REST pull request as `pullRequests(headRefName:)` gives it. A
    fixture that leaves its head out is one GitHub found by `branch` in
    `owner`'s repository (REST's `head=<owner>:<branch>`)."""
    head = pull.get("head") or {}
    full = (head.get("repo") or {}).get("full_name") if "repo" in head else None
    state = "OPEN" if pull.get("state") == "open" else "MERGED" if pull.get("merged_at") else "CLOSED"
    return {"number": pull["number"], "state": state, "createdAt": pull.get("created_at"), "closedAt": pull.get("closed_at"),
            "mergedAt": pull.get("merged_at"), "headRefName": head.get("ref", branch), "headRefOid": head.get("sha"),
            "headRepositoryOwner": {"login": str(full or owner).split("/")[0]},
            "headRepository": {"nameWithOwner": full} if full else None, "author": graphql_actor(pull.get("user")),
            "labels": {"nodes": [{"name": label["name"]} for label in pull.get("labels") or [] if isinstance(label, dict)]}}


class FakeGitHub:
    def __init__(self):
        self.repos: list[dict] = []
        self.items: dict[str, list] = {}
        self.pulls: dict[tuple, dict] = {}
        # (repo, number) -> the pull request's commits, as GitHub lists them.
        self.pull_commit_map: dict[tuple, list] = {}
        self.branch_pulls: dict[tuple, list] = {}
        self.events: dict[tuple, list] = {}
        self.comment_map: dict[tuple, list] = {}
        self.checks: dict[tuple, list] = {}
        self.status_map: dict[tuple, list] = {}
        self.commits: dict[tuple, dict] = {}
        self.diffs: dict[tuple, str] = {}
        self.closed: dict[str, list] = {}
        self.sha_runs: dict[tuple, list] = {}
        self.edits: dict[tuple, list] = {}
        self.files: dict[tuple, list] = {}
        self.opt_comments: dict[tuple, list] = {}
        self.trust_calls = 0
        self.file_pages: list = []
        self.bad_runs: dict[int, dict | None] = {}
        self.missing: set[tuple] = set()
        self.tips: dict[str, str] = {}
        self.branch_run_map: dict[str, list] = {}
        self.runs: list[dict] = []
        self.schedule_runs: list[dict] = []
        self.jobs: dict[int, list] = {}
        self.closed_pull_map: dict[str, list] = {}
        self.closed_issue_map: dict[str, list] = {}       # closed_issues: what GitHub's GraphQL says closed each
        self.control_issues: list[dict] = []
        # Runs of the control repository's workflows, for the start check:
        # {workflow file: [run, ...]}; and whether a listing is the whole list.
        self.runs_of: dict[str, list] = {}
        self.runs_whole = True
        self.asked_runs: list[tuple] = []
        self.log: list[tuple] = []
        self.fail: dict[str, GitHubError] = {}
        self.calls = 0
        # The allowance GitHub's answers state (agentlib/github.py `rate`):
        # none unless a test sets it.
        self.rate: dict[str, dict] = {}
        self.silent = ""                                  # github.GitHub's: the question it gave no answer to
        # The contents API and branches (a drafted job, act.py
        # draft_schedule): {(repo, ref, path): text}, {(repo, branch): sha},
        # and the open pull requests open_pulls lists.
        self.contents: dict[tuple, str] = {}
        self.branches: dict[tuple, str] = {}
        self.open_pull_list: list[dict] = []
        # Runs' artifacts: {(run id, name): (GitHub's record of it, its zip)}.
        self.artifacts: dict[tuple, tuple] = {}

    # -- setup helpers ----------------------------------------------------
    def moved_tickets(self, _repo):
        """As the lab forge's client answers for a repository none of whose tickets has another number (forgetickets.py)."""
        return {}

    def add_repo(self, name="app", **kwargs):
        self.repos.append(repo(name, **kwargs))
        self.items.setdefault(name, [])
        return name

    def add_issue(self, repo_name, number, labels=("agent-ready",), actor=OWNER, labeled_at=None, user=OWNER):
        self.items.setdefault(repo_name, []).append(issue(number, labels, user))
        self.events[(repo_name, number)] = [labeled(l, actor, labeled_at) for l in labels]

    def add_pull(self, repo_name, number, issue_number, labels=("agent",), user=BOT, **kwargs):
        self.items.setdefault(repo_name, []).append(pr_item(number, labels, user))
        self.pulls[(repo_name, number)] = pull(number, issue_number, repo_name, user=user, **kwargs)
        return self.pulls[(repo_name, number)]

    def state_issue(self, title, number, comments=(), user=ACTIONS_BOT, month=MONTH, state="open"):
        """A ledger issue of the control repository (`Runs 2026-11`, ...)."""
        self.control_issues.append({"number": number, "title": f"{title} {month}" if month else title, "state": state, "labels": [{"name": "agent-state"}], "user": {"login": user}, "created_at": ago(days=3)})
        self.comment_map[(CONTROL, number)] = list(comments)

    def run_ledger(self, *entries):
        self.state_issue("Runs", 3, entries)

    def workflow_run(self, owner, name, run_id):
        self.calls += 1
        if run_id in self.bad_runs:
            return self.bad_runs[run_id]
        return RUN_INFOS.get(run_id)

    def issue_edits(self, owner, name, number):
        self._maybe_fail("issue_edits")
        return list(self.edits.get((name, number), []))

    def issue_trust(self, owner, name, number):
        """Who wrote the issue, who edited its body, and its comments."""
        self._maybe_fail("issue_trust")
        self.trust_calls += 1
        item = next((i for i in self.items.get(name, []) if i["number"] == number), {})
        return {
            "author": (item.get("user") or {}).get("login", ""),
            "editors": [e.get("editor") or "" for e in self.edits.get((name, number), [])],
            "comments": [dict(c) for c in self.opt_comments.get((name, number), [])],
        }

    def close_pull(self, owner, name, number):
        self._maybe_fail("close_pull")
        self.log.append(("close_pull", name, number))

    def digest(self, number, schedule_id, body="", created=None, user=ACTIONS_BOT, labels=None):
        names = labels if labels is not None else ["digest", f"schedule:{schedule_id}"]
        self.control_issues.append({"number": number, "title": "Digest", "state": "open", "labels": [{"name": n} for n in names], "user": {"login": user}, "body": body, "created_at": created or ago(hours=1)})

    # -- reads ------------------------------------------------------------
    def _maybe_fail(self, name):
        self.calls += 1
        if name in self.fail:
            raise self.fail[name]

    def org_repos(self, org):
        self._maybe_fail("org_repos")
        return list(self.repos)

    def repo(self, owner, name):
        found = next((r for r in self.repos if r["name"] == name), None)
        if found is None:
            raise GitHubError(404, "GET", "repo", "Not Found")
        return found

    def open_items(self, owner, name):
        self._maybe_fail(f"open_items:{name}")
        return list(self.items.get(name, []))

    def labelled_issues_graphql(self, owner, name, label, *, strict=False):
        self._maybe_fail("labelled_issues_graphql")
        rows = self.control_issues if name == CONTROL else self.items.get(name, [])
        return [dict(row) for row in rows if "pull_request" not in row and label in {item["name"] for item in row["labels"]}]

    def issues(self, owner, name, labels=None, state="open", since=None):
        self._maybe_fail("issues")
        if name != CONTROL:
            wanted = set(labels.split(",")) if labels else set()
            return [i for i in self.items.get(name, []) if "pull_request" not in i and wanted <= {l["name"] for l in i["labels"]}]
        wanted = set(labels.split(",")) if labels else set()
        return [i for i in self.control_issues if wanted <= {l["name"] for l in i["labels"]} and (state == "all" or i["state"] == state)]

    def issue(self, owner, name, number):
        for item in self.items.get(name, []):
            if item["number"] == number:
                return dict(item, body=item.get("body", "Body text."))
        if (name, number) in self.missing:
            raise GitHubError(404, "GET", "issue", "Not Found")
        # A pull request's issue that a test did not bother to set up.
        return {"number": number, "title": "An issue", "body": "", "state": "open", "labels": []}

    def rate_allowance(self, ask=True):
        return {name: dict(row) for name, row in self.rate.items()}

    def issue_events(self, owner, name, number):
        self._maybe_fail("issue_events")
        return list(self.events.get((name, number), []))

    def issue_history(self, owner, name, number):
        self._maybe_fail("issue_history")
        return list(self.events.get((name, number), []))

    def comments(self, owner, name, number, since=None):
        """As GitHub lists them: with `since`, only those updated at or
        after it (a comment without `updated_at` was never edited)."""
        self._maybe_fail("comments")
        found = list(self.comment_map.get((name, number), []))
        if since:
            found = [c for c in found if str(c.get("updated_at") or c.get("created_at") or "") >= since]
        for c in found:
            c.setdefault("node_id", f"IC_{c.get('id')}")
        return found

    edited_nodes = ()

    def edited_comments(self, node_ids):
        self._maybe_fail("edited_comments")
        return set(node_ids) & set(self.edited_nodes)

    def repo_comments(self, owner, name, since):
        """A repository's issue comments since `since`, the oldest 300, as the
        client's three pages of GitHub's list give them (each with its `issue_url`)."""
        self._maybe_fail(f"repo_comments:{name}")
        out = []
        for (repo, number), comments in self.comment_map.items():
            if repo != name:
                continue
            for comment in comments:
                if str(comment.get("updated_at") or comment.get("created_at") or "") >= since:
                    out.append(dict(comment, issue_url=f"https://api.github.com/repos/{owner}/{name}/issues/{number}"))
        return sorted(out, key=lambda c: str(c.get("updated_at") or c.get("created_at") or ""))[:300]

    def get(self, path, **query):
        """GitHub's search (the card keeper's evidence, "Also settles"): nothing
        found unless a test sets `searches[path]`."""
        self._maybe_fail("get")
        return dict(getattr(self, "searches", {}).get(path) or {"items": []})

    def paginate(self, path, params=None, key=None, max_pages=50):
        """GitHub's paged search (the lead's grooming, `groom_pulls`):
        `searches[path]`'s items, a merged pull request only for an
        `is:merged` query and an open one only for `is:open`."""
        self._maybe_fail("paginate")
        items = list((getattr(self, "searches", {}).get(path) or {}).get("items") or [])
        query = str((params or {}).get("q") or "")
        if "is:merged" in query:
            items = [i for i in items if (i.get("pull_request") or {}).get("merged_at")]
        elif "is:open" in query:
            items = [i for i in items if not (i.get("pull_request") or {}).get("merged_at") and i.get("state", "open") == "open"]
        return items

    def closing_pulls(self, owner, name, number):
        """`closers[(name, number)]`: the pull requests GitHub links as closing
        the issue (agentlib/github.py `closing_pulls`); none by default."""
        self._maybe_fail("closing_pulls")
        return [dict(p) for p in getattr(self, "closers", {}).get((name, number), [])]

    def pull(self, owner, name, number):
        self._maybe_fail("pull")
        return dict(self.pulls[(name, number)])

    def issue_reads(self, owner, name, numbers, branches):
        """The batched read (agentlib/github.py `issue_reads`): this fake's
        events and branch pull requests as GitHub's GraphQL answers them,
        through the real client's parser, so what the planner gets is what
        the client would make of GitHub's answer. One call."""
        from agentlib import github as github_mod
        self._maybe_fail("issue_reads")
        data = {"repository": {}}
        # A read a test makes fail is one this answer leaves out, so that it
        # fails the same way when the planner asks for it.
        for number in numbers:
            events = self.events.get((name, number), [])
            data["repository"][f"e{number}"] = {"timelineItems": graphql_timeline(events) if "issue_events" not in self.fail
                                                else {"pageInfo": {"hasNextPage": True}, "nodes": []}}
        for i, branch in enumerate(branches):
            if "pulls_for_branch" in self.fail:
                data["repository"][f"b{i}"] = {"pageInfo": {"hasNextPage": True}, "nodes": []}
                continue
            pulls = self._branch_pulls(name, branch)
            data["repository"][f"b{i}"] = {"pageInfo": {"hasNextPage": False}, "nodes": [graphql_pull(p, owner, branch) for p in pulls]}
        return github_mod.parse_issue_reads({"data": data}, owner, list(numbers), list(branches))

    def who_wrote_many(self, owner, name, tickets):
        """The batch of who wrote and edited tickets (agentlib/github.py), as GitHub's GraphQL answers it, through the real
        client's parser. A read a test makes fail is left out of it, to fail the same way when it is asked alone."""
        from agentlib import github as github_mod
        self._maybe_fail("who_wrote_many")
        self.who_batches = getattr(self, "who_batches", []) + [(name, dict(tickets))]
        repository = {}
        for number, comments in tickets.items():
            item = next((i for i in self.items.get(name, []) + (self.control_issues if name == CONTROL else []) if i["number"] == number), None)
            if item is None or self.fail.keys() & {"issue_trust", "issue_edits"}:
                repository[f"i{number}"] = None
                continue
            edits = [{"editedAt": e.get("at"), "deletedAt": e.get("deleted_at"), "editor": {"login": e["editor"]} if e.get("editor") else None}
                     for e in self.edits.get((name, number), [])]
            repository[f"i{number}"] = {
                "number": number, "title": item.get("title"), "body": item.get("body") or "", "updatedAt": item.get("updated_at") or "9999-12-31T00:00:00Z",
                "lastEditedAt": edits[0]["editedAt"] if edits else None, "author": {"login": (item.get("user") or {}).get("login", "")},
                "userContentEdits": {"totalCount": len(edits), "nodes": edits},
                **({"comments": {"pageInfo": {"hasNextPage": False}, "nodes": [
                    {"databaseId": c["id"], "author": {"login": c["author"]}, "createdAt": c["created_at"], "body": c["body"],
                     "userContentEdits": {"totalCount": len(c["editors"]), "nodes": [{"editor": {"login": e}} for e in c["editors"]]}}
                    for c in self.opt_comments.get((name, number), [])]}} if comments else {})}
        return github_mod.parse_who_wrote({"data": {"repository": repository}}, list(tickets))

    def _branch_pulls(self, name, branch, state="all"):
        made = [dict(p) for p in self.open_pull_list if p["head"]["ref"] == branch and (state == "all" or p["state"] == state)
                and (name, p["number"]) in self.pulls and name == CONTROL]
        return list(self.branch_pulls.get((name, branch), [])) + made

    def pulls_for_branch(self, owner, name, branch, state="all"):
        self._maybe_fail("pulls_for_branch")
        # As GitHub: also the control repository's pull requests a run of
        # this fake opened from that branch, in the state asked for.
        return self._branch_pulls(name, branch, state)

    def check_runs(self, owner, name, sha):
        return list(self.checks.get((name, sha), []))

    def workflow_paths(self, owner, name, ref):
        """Every workflow file a run of this fake used, but those a test
        retired (`retired_workflows`)."""
        self._maybe_fail("workflow_paths")
        seen = {(run.get("path") or "").split("@", 1)[0] for (repo, _sha), runs in self.sha_runs.items() if repo == name for run in runs}
        return sorted(p for p in seen if p and p not in getattr(self, "retired_workflows", set()))

    def required_checks(self, owner, name, branch):
        self._maybe_fail("required_checks")
        return set(getattr(self, "required", {}).get(name, ()))

    def skipped_required(self, owner, name, branch, checks):
        return []           # GitHub's answer

    def statuses(self, owner, name, sha):
        return list(self.status_map.get((name, sha), []))

    def commit_statuses(self, owner, name, sha):
        """`status_lists[(name, sha)]`: every status, newest first, with its creator."""
        self._maybe_fail("commit_statuses")
        return list(getattr(self, "status_lists", {}).get((name, sha), []))

    def commits_touching(self, owner, name, path, most=1):
        """`touching[(name, path)]`: commits, newest first."""
        self._maybe_fail("commits_touching")
        return list(getattr(self, "touching", {}).get((name, path), []))[:most]

    def commits_since(self, owner, name, since, most=10):
        """`lab_commits[name]`: commits, newest first, each with `commit.committer.date`; those at or after `since`."""
        self._maybe_fail("commits_since")
        rows = getattr(self, "lab_commits", {}).get(name, [])
        return [r for r in rows if str(((r.get("commit") or {}).get("committer") or {}).get("date") or "") >= since][:most]

    def path_changed_since(self, owner, name, path, since):
        self._maybe_fail("path_changed_since")
        return path in getattr(self, "changed_paths", {}).get(name, ())

    def commit(self, owner, name, sha):
        if len(sha) != 40:  # a branch name: the default branch's tip
            return {"sha": self.tips.get(name, TIP)}
        if (name, sha) not in self.commits:
            raise GitHubError(404, "GET", "commit", "Not Found")
        return self.commits[(name, sha)]

    def compare_status(self, owner, name, base, head):
        """`compares[(name, base, head)]`, else diverged (unrelated)."""
        self._maybe_fail("compare_status")
        return getattr(self, "compares", {}).get((name, base, head), "identical" if base == head else "diverged")

    def runs_for_sha(self, owner, name, sha):
        return list(self.sha_runs.get((name, sha), []))

    def workflow_runs(self, owner, name, workflow=None, created=None):
        self._maybe_fail("workflow_runs")
        # GitHub's one page: the newest 100.
        return list(self.schedule_runs if workflow else self.runs)[:100]

    def runs_list(self, owner, name, *, workflow=None, max_pages=1, **query):
        """The newest runs of a branch: none here, unless a test puts them into `runs_of_branch`."""
        self._maybe_fail("runs_list")
        return list(getattr(self, "runs_of_branch", {}).get((name, query.get("branch")), []))[:max_pages * query.get("per_page", 100)], True

    def unfinished_runs(self, owner, name, workflow):
        self._maybe_fail("unfinished_runs")
        return [dict(r) for r in self.runs if r.get("status") != "completed"]

    def workflow_runs_since(self, owner, name, workflow, since, max_pages=10):
        self._maybe_fail("workflow_runs_since")
        self.asked_runs.append((workflow, since))
        # The schedule runs a test set (`schedule_runs`) when it named none by workflow.
        runs = self.runs_of.get(workflow, self.schedule_runs if workflow == "schedule.yml" else [])
        return [dict(r) for r in runs if r.get("created_at", "") >= since], self.runs_whole

    def compare_diff(self, owner, name, base, head, max_bytes):
        text = self.diffs.get((name, head), "diff --git a/x b/x\n+hello\n")
        return text[:max_bytes], len(text) > max_bytes

    def closed_items(self, owner, name, since, pulls=True, issue_bodies=0):
        return [i for i in self.closed.get(name, []) if pulls or "pull_request" not in i]

    def closed_issues(self, owner, name, since):
        self._maybe_fail(f"closed_issues:{name}")
        return [dict(i) for i in self.closed_issue_map.get(name, []) if (i.get("closed_at") or "") >= since]

    def closed_pulls(self, owner, name):
        self._maybe_fail(f"closed_pulls:{name}")
        return list(self.closed_pull_map.get(name, []))

    def pull_files(self, owner, name, number, max_pages=40):
        self._maybe_fail("pull_files")
        self.file_pages.append(max_pages)
        return list(self.files.get((name, number), [{"filename": "src/app.py"}, {"filename": "tests/test_app.py"}]))

    def pull_commits(self, owner, name, number, max_pages=3):
        return [dict(c) for c in self.pull_commit_map.get((name, number), [])]

    def branch_runs(self, owner, name, branch):
        return list(self.branch_run_map.get(name, []))

    def run_jobs(self, owner, name, run_id):
        self._maybe_fail("run_jobs")
        if run_id in self.jobs:
            return list(self.jobs[run_id])
        return [{"id": run_id * 10, "name": "test", "conclusion": "failure", "html_url": "https://example/job", "steps": [{"name": "Run tests", "conclusion": "failure"}]}]

    def cancel_run(self, owner, name, run_id):
        self._maybe_fail("cancel_run")
        self.log.append(("cancel_run", name, run_id))

    def releases(self, owner, name):
        return []

    def job_log_tail(self, owner, name, job_id, tail_bytes):
        return f"log of job {job_id}\nAssertionError: expected 1 got 2\n"

    # -- writes -----------------------------------------------------------
    def add_labels(self, owner, name, number, labels):
        self._maybe_fail("add_labels")
        self.log.append(("add_labels", name, number, tuple(labels)))

    def remove_label(self, owner, name, number, label):
        self._maybe_fail("remove_label")
        self.log.append(("remove_label", name, number, label))
        return True

    def ensure_label(self, owner, name, label, color, description):
        self.log.append(("ensure_label", name, label))

    def comment(self, owner, name, number, body):
        self._maybe_fail("comment")
        self.log.append(("comment", name, number, body))
        return {"id": 99}

    def update_comment(self, owner, name, comment_id, body):
        self.log.append(("update_comment", name, comment_id, body))

    def create_issue(self, owner, name, title, body, labels, assignees=None, milestone=None, key=None):
        self._maybe_fail("create_issue")
        if key is not None:
            self.issue_keys = [*getattr(self, "issue_keys", []), (name, key)]
        number = 500 + len([e for e in self.log if e[0] == "create_issue"])
        self.log.append(("create_issue", name, title, body, tuple(labels), tuple(assignees or ())))
        if milestone:
            self.log.append(("milestone", name, number, milestone))
        if name == CONTROL:
            # Written with a workflow's own token, so later reads find it.
            self.control_issues.append({"number": number, "title": title, "state": "open", "labels": [{"name": l} for l in labels], "user": {"login": ACTIONS_BOT}, "body": body, "created_at": markers.iso(NOW)})
        return {"number": number, "html_url": f"https://github.com/{owner}/{name}/issues/{number}"}

    def repo_labels(self, owner, name):
        self._maybe_fail("repo_labels")
        return [{"name": n, "description": ""} for n in getattr(self, "labels_of", {}).get(name, [])]

    def open_milestones(self, owner, name):
        self._maybe_fail("open_milestones")
        return list(getattr(self, "milestones_of", {}).get(name, []))

    def assign(self, owner, name, number, logins):
        self._maybe_fail("assign")
        self.log.append(("assign", name, number, tuple(logins)))
        return {}

    def close_issue(self, owner, name, number, reason="completed"):
        self._maybe_fail("close_issue")
        self.log.append(("close_issue", name, number, reason))
        for item in self.items.get(name, []):
            if item["number"] == number:
                item["state"] = "closed"
        return {}

    def is_record(self, number):
        return any(item["number"] == number for item in self.control_issues)

    def update_issue(self, owner, name, number, body):
        self._maybe_fail("update_issue")
        self.log.append(("update_issue", name, number, body))
        for item in self.control_issues if name == CONTROL else self.items.get(name, []):
            if item["number"] == number:
                item["body"] = body

    def create_pull(self, owner, name, title, body, head, base):
        self._maybe_fail("create_pull")
        self.log.append(("create_pull", name, title, body, head, base))
        created = {"number": 31, "state": "open", "labels": []}
        if name == CONTROL:
            # Written with the workflow's own token: later reads find it.
            created = {"number": 40 + len(self.open_pull_list), "state": "open", "labels": [], "user": {"login": ACTIONS_BOT}, "merged": False,
                       "head": {"ref": head, "sha": self.branches.get((name, head), "f" * 40), "repo": {"full_name": f"{ORG}/{name}"}},
                       "base": {"ref": base, "repo": {"full_name": f"{ORG}/{name}"}}, "title": title, "body": body}
            self.open_pull_list.append(created)
            self.pulls[(name, created["number"])] = created
        return created

    def open_pulls(self, owner, name):
        self._maybe_fail("open_pulls")
        return [dict(p) for p in self.open_pull_list if p["state"] == "open"]

    def tree_paths(self, owner, name, ref):
        self._maybe_fail("tree_paths")
        return list(getattr(self, "trees", {}).get(name, []))

    def file_text(self, owner, name, path, ref):
        self._maybe_fail("file_text")
        sha = self.branches.get((name, ref), ref)
        text = self.contents.get((name, sha, path))
        return (text, f"blob-{abs(hash(text)) % 10**8}") if text is not None else (None, None)

    def file_bytes(self, owner, name, path, ref, most):
        self._maybe_fail("file_bytes")
        sha = self.branches.get((name, ref), ref)
        data = getattr(self, "binaries", {}).get((name, sha, path))
        return data if data is not None and len(data) <= most else None

    def branch_sha(self, owner, name, branch):
        return self.branches.get((name, branch))

    def create_branch(self, owner, name, branch, sha):
        self._maybe_fail("create_branch")
        self.log.append(("create_branch", name, branch, sha))
        self.branches[(name, branch)] = sha

    def put_file(self, owner, name, path, branch, text, message, sha=None):
        self._maybe_fail("put_file")
        self.log.append(("put_file", name, path, branch, text, message, sha))
        old = self.branches.get((name, branch))
        new = f"{len(self.log):040x}"
        for (repo_, ref, file_), value in list(self.contents.items()):
            if repo_ == name and ref == old and file_ != path:
                self.contents[(name, new, file_)] = value
        self.contents[(name, new, path)] = text
        self.branches[(name, branch)] = new
        for pull_ in self.open_pull_list:
            if pull_["head"]["ref"] == branch:
                pull_["head"]["sha"] = new
        return {"commit": {"sha": new}}

    def delete_file(self, owner, name, path, branch, message, sha):
        """As GitHub: 404 for a branch or a file that is not there, 409 for a
        blob sha that is not the file's on that branch."""
        self._maybe_fail("delete_file")
        old = self.branches.get((name, branch))
        if old is None or (name, old, path) not in self.contents:
            raise GitHubError(404, "DELETE", path, "Not Found")
        if self.file_text(owner, name, path, branch)[1] != sha:
            raise GitHubError(409, "DELETE", path, "does not match")
        self.log.append(("delete_file", name, path, branch, message, sha))
        new = f"{len(self.log):040x}"
        for (repo_, ref, file_), value in list(self.contents.items()):
            if repo_ == name and ref == old and file_ != path:
                self.contents[(name, new, file_)] = value
        self.branches[(name, branch)] = new
        for pull_ in self.open_pull_list:
            if pull_["head"]["ref"] == branch:
                pull_["head"]["sha"] = new
        return {"commit": {"sha": new}}

    def run_artifacts(self, owner, name, run_id):
        self._maybe_fail("run_artifacts")
        return [dict(record) for (run, _name), (record, _raw) in self.artifacts.items() if run == run_id]

    def run_artifact(self, owner, name, run_id, artifact_name):
        self._maybe_fail("run_artifact")
        found = self.artifacts.get((run_id, artifact_name))
        return dict(found[0]) if found else None

    def artifact_zip(self, owner, name, artifact_id, max_bytes):
        self._maybe_fail("artifact_zip")
        for record, raw in self.artifacts.values():
            if record["id"] == artifact_id:
                if len(raw) > max_bytes:
                    raise GitHubError(0, "GET", "artifact", "artifact too large")
                return raw
        raise GitHubError(404, "GET", "artifact", "Not Found")

    def delete_run_artifacts(self, owner, name, run_id, keep=()):
        self.log.append(("delete_run_artifacts", name, run_id) + ((tuple(sorted(keep)),) if keep else ()))
        return 2

    def merge(self, owner, name, number, sha, method, title="", message=""):
        self._maybe_fail("merge")
        self.log.append(("merge", name, number, sha, method, title, message))

    def delete_branch(self, owner, name, branch):
        self.log.append(("delete_branch", name, branch))

    def dispatch(self, owner, name, workflow, ref, inputs, details=False):
        self._maybe_fail("dispatch")
        self.log.append(("dispatch", workflow, ref, {k: str(v) for k, v in inputs.items()}))
        # GitHub's `return_run_details`: the new run's id when a test names one (`dispatched_run`), else none.
        return getattr(self, "dispatched_run", 0) if details else None

    def did(self, kind):
        return [entry for entry in self.log if entry[0] == kind]


# AGENTS_BATCHED_READS=1: every plan a test builds goes through the batched
# reads the tick uses (agentlib/batchreads.py), answered from this fake's
# fixtures as GitHub's GraphQL would answer them. tests/test_batched_reads.py
# runs the planner's tests that way: the same tests, the same plans.
#
# A test module whose other tests are long may name the only ones that run
# again, `BATCHED_READS_ONLY = ("Class", "Class.test_name", ...)`: the re-run
# of every planner module was most of what made that test long on small
# runners (2026-12-11: test_rounds' 53 s for its 2 tests that build a plan).
# So that none is ever left out, a test of such a module that builds a plan
# from this fake without being named fails, here, in the plain run.
from agentlib import batchreads as _batchreads, planner as _planner  # noqa: E402

_build_plan = _planner.build_plan


def _running_test():
    """The test running now: in this thread's stack, else in the main
    thread's (a test that builds its plan in a thread of its own)."""
    frames = [sys._getframe(1), sys._current_frames().get(threading.main_thread().ident)]
    for frame in frames:
        while frame is not None:
            found = frame.f_locals.get("self")
            if isinstance(found, unittest.TestCase):
                return found
            frame = frame.f_back
    return None


def left_out(test) -> bool:
    """Whether the batched re-run leaves this test out: its module names the
    only ones it runs again, and not this one."""
    only = getattr(sys.modules.get(type(test).__module__), "BATCHED_READS_ONLY", None)
    name = type(test).__name__
    return only is not None and name not in only and f"{name}.{test._testMethodName}" not in only


class AskedBefore(dict):
    """The incremental Plan's memory of a round that asked of every ticket who wrote and edited it (agentlib/batchreads.py `_ask_who`)."""

    def get(self, key, default=None):
        return {"reads": {"issue_trust": "", "issue_edits": ""}}


class _Dated(_batchreads.Batched):
    """GitHub dates every ticket; most of this fake's have no `updated_at`, and one without is never taken from the batch."""

    def _ask_who(self, owner, repo):
        self._open[repo] = [{"updated_at": "2026-11-01T00:00:00Z", **item} for item in self._open.get(repo) or []]
        super()._ask_who(owner, repo)


def batched_reads(gh, cfg):
    """`gh` as the tick wraps it (scripts/plan.py), after a round that asked who wrote and edited every ticket."""
    made = _Dated(gh, cfg.org, {"ready": cfg.label("ready"), "working": cfg.label("working")})
    made.memory = types.SimpleNamespace(old=AskedBefore(), events_floor=lambda *_a: None)
    return made


def _checked_build_plan(cfg, gh, *args, **kwargs):
    if isinstance(gh, FakeGitHub):
        if os.environ.get("AGENTS_BATCHED_READS") == "1":
            gh = batched_reads(gh, cfg)
        else:
            test = _running_test()
            if test is not None and left_out(test) and not getattr(test, "_plan_left_out", False):
                test._plan_left_out = True
                test.addCleanup(test.fail, f"{test.id()} builds a plan, but its module's BATCHED_READS_ONLY does not name it: "
                                           "add it, so tests/test_batched_reads.py runs it again with batched reads")
    return _build_plan(cfg, gh, *args, **kwargs)


_planner.build_plan = _checked_build_plan
