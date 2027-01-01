#!/usr/bin/env python3
"""Has the merge queue already tested exactly this content?

The merge queue tests a change on a commit of its own (merge-queue/** branches)
and lands it on the default branch as a new commit with the same files. The
default branch's run would test the same content again. So its first job asks
this: is there one successful run of this very workflow, started by the merge
queue's App (`merge_queue.app` in business.yml) pushing its own branch in this
repository within the last day, with this commit's tree? A tree is every file's content, this workflow and its tests included, so
"the same" is exact, and no pull request's or ghost's run counts, whatever its
branch is called. Then `same=yes`, and the jobs that ran there are skipped;
what publishes runs. No such run, more than one, or an answer that cannot be
read to its end is `same=no`, and everything runs.

Tip-first (docs/merge-queue.md, "The last commit first"): the commits ahead of
a group's last were never pushed by themselves, so no run has their trees.
Then one more look: the newest CANDIDATES such runs, each with up to CHAIN
commits of its commit's first-parent line (GitHub's commits list). A queue
commit there (`merge queue: #N ...`) with this very tree, held by a commit whose
run of this workflow ended well, is `same=yes` too, and the log names both. A
commit no green queue commit holds is never so.

A re-run (GITHUB_RUN_ATTEMPT over 1) always tests everything: someone, or the
queue (mergequeue/merge_queue.py `on_main`), wants to know what the default
branch does now.

Usage: tested_tree.py WORKFLOW_FILE (e.g. ci.yml), in a checkout with
business.yml and scripts/agentlib/miniyaml.py. Standard library only.
Environment: GH_TOKEN (actions: read), GITHUB_REPOSITORY, GITHUB_API_URL,
GITHUB_OUTPUT, GITHUB_RUN_ATTEMPT; TREE, the push's head_commit.tree_id.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agentlib import miniyaml  # noqa: E402

QUEUE = "merge-queue/"
BUSINESS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "business.yml")
PAGES = 10                                     # GitHub lists 1,000 runs of a search at most
CHAIN = 12                                     # commits of a queue commit's first-parent line looked at
CANDIDATES = 10                                # the newest green queue runs whose line is looked at


def queue_app(path: str = BUSINESS) -> str:
    """The merge queue App's login, `name[bot]`; "" without one, and then no run counts."""
    with open(path, encoding="utf-8") as handle:
        app = str(((miniyaml.loads(handle.read()) or {}).get("merge_queue") or {}).get("app") or "")
    return app if app.endswith("[bot]") else ""


def call(path: str):
    request = urllib.request.Request(
        f"{os.environ.get('GITHUB_API_URL') or 'https://api.github.com'}/repos/{os.environ['GITHUB_REPOSITORY']}{path}",
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                 "Authorization": f"Bearer {os.environ['GH_TOKEN']}"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.loads(answer.read())


def last_day(workflow: str, api) -> list:
    """Every successful push run of this workflow in the last day; ValueError when the list is not whole."""
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs: dict = {}
    for page in range(1, PAGES + 1):
        answer = api(f"/actions/workflows/{urllib.parse.quote(workflow)}/runs?event=push&status=success&created=%3E{since}&per_page=100&page={page}")
        runs.update({run["id"]: run for run in answer["workflow_runs"]})
        if len(runs) >= answer["total_count"]:
            return list(runs.values())
        if not answer["workflow_runs"]:
            break
    raise ValueError("the list of runs is not whole")


def queue_run(run: dict, workflow: str, repository: str, app: str) -> bool:
    """A successful run of this workflow, started by the merge queue's App pushing its own branch here."""
    return ((run.get("event"), run.get("status"), run.get("conclusion")) == ("push", "completed", "success")
            and str(run.get("head_branch") or "").startswith(QUEUE) and str(run.get("path") or "").split("@")[0] == f".github/workflows/{workflow}"
            and (run.get("head_repository") or {}).get("full_name") == repository
            and all((run.get(who) or {}).get("login") == app for who in ("actor", "triggering_actor")))


def tested(tree: str, runs: list, workflow: str, repository: str, app: str) -> dict | None:
    """The merge queue's one successful run of this workflow on this very tree, or None."""
    if not app or not re.fullmatch(r"[0-9a-f]{40}", tree or ""):
        return None
    found = [run for run in runs if (run.get("head_commit") or {}).get("tree_id") == tree and queue_run(run, workflow, repository, app)]
    return found[0] if len(found) == 1 else None


def held(tree: str, runs: list, workflow: str, repository: str, app: str, api) -> tuple | None:
    """(the newest successful queue run of this workflow whose commit holds a queue commit with this very tree in its
    first-parent line, CHAIN back; that queue commit's sha), or None. Of the newest CANDIDATES runs, one GitHub
    commits list each; an answer that is not one raises."""
    if not app or not re.fullmatch(r"[0-9a-f]{40}", tree or ""):
        return None
    heads: list = []
    for run in sorted((r for r in runs if queue_run(r, workflow, repository, app)), key=lambda r: str(r.get("created_at") or ""), reverse=True):
        if re.fullmatch(r"[0-9a-f]{40}", str(run.get("head_sha") or "")) and run["head_sha"] not in [h for h, _ in heads]:
            heads.append((run["head_sha"], run))
    for head, run in heads[:CANDIDATES]:
        line = {c["sha"]: c for c in api(f"/commits?sha={head}&per_page={CHAIN}")}
        sha = head
        for _ in range(CHAIN):
            commit = line.get(sha)
            if commit is None:
                break
            # Not the run's own commit: a tree tested by itself is tested() alone's to judge (one run, or none).
            if sha != head and commit["commit"]["tree"]["sha"] == tree and str(commit["commit"]["message"]).startswith("merge queue: #"):
                return run, sha
            sha = ((commit.get("parents") or [{}])[0]).get("sha")
    return None


def main(workflow: str, api=call, business: str = BUSINESS) -> int:
    found = inside = None
    if os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
        print("A re-run: everything runs.")
    else:
        try:
            tree, runs, app = os.environ.get("TREE", ""), last_day(workflow, api), queue_app(business)
            found = tested(tree, runs, workflow, os.environ["GITHUB_REPOSITORY"], app)
            inside = None if found else held(tree, runs, workflow, os.environ["GITHUB_REPOSITORY"], app, api)
            if inside:
                found = inside[0]
                print(f"::notice::the merge queue tested this content inside {found['head_branch']}'s commit {found['head_sha'][:12]}, which holds its "
                      f"queue commit {inside[1][:12]} with this very tree: {found.get('html_url')}")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            found = None
            print(f"::warning::could not ask whether the merge queue tested this ({type(error).__name__}): everything runs")
        if found and not inside:
            print(f"::notice::the merge queue tested exactly this content on {found['head_branch']}: {found.get('html_url')}")
        elif not found:
            print("Not one merge-queue run of exactly this content: everything runs.")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        handle.write(f"same={'yes' if found else 'no'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
