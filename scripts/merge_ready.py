#!/usr/bin/env python3
"""Report merge readiness for a ghost pull request and its exact head.

    python scripts/merge_ready.py REPO PR SHA

REPO is a repository name in the configured business. GH_TOKEN needs read
access to that repository and to the control repository's runs and ledgers.
"""

from __future__ import annotations

import argparse
import re

from agentlib import config, markers, planner, runtime
from agentlib.github import GitHubError


class NotReady(Exception):
    """The first refusal for the requested head."""


class ReadinessPlanner(planner._Planner):
    """Evaluate the planner's one-PR decision without scheduling follow-up."""

    def act(self, type_, why, **fields):
        if type_ != "merge":
            raise NotReady(why)
        super().act(type_, why, **fields)

    def wait(self, repo, number, kind, why):
        raise NotReady(why)

    def fix_or_stuck(self, repo, pull, issue, item, epoch, since, reason, what, **kwargs):
        raise NotReady(what)

    def review_or_wait(self, repo, pull, issue, sha, unavailable, green, task, epoch="0"):
        raise NotReady(f"head {sha} needs a qualifying review ({green})")


def require_head(pull: dict, sha: str) -> None:
    if pull.get("state") != "open":
        raise NotReady("the pull request is closed")
    current = (pull.get("head") or {}).get("sha")
    if current != sha:
        raise NotReady(f"requested head {sha} is no longer the current head ({current or 'unknown'})")


def approving_run(cfg, gh, name: str, number: int, sha: str) -> int:
    repo = gh.repo(cfg.org, name)
    name = repo["name"]
    pull = gh.pull(cfg.org, name, number)
    require_head(pull, sha)
    branch = (pull.get("base") or {}).get("ref") or ""
    state, failed, pending = planner.commit_state(gh, cfg.org, name, sha, branch, number)
    if state == "failure":
        raise NotReady(f"failing checks: {', '.join(failed)}")
    if state == "pending":
        raise NotReady(f"pending checks: {', '.join(pending)}")
    if state != "success":
        raise NotReady("no checks reported for the requested head")

    decision = ReadinessPlanner(cfg, gh, runtime.now(), 0, ())
    control = repo if name.lower() == cfg.control_repo.lower() else gh.repo(cfg.org, cfg.control_repo)
    decision.control_branch = control["default_branch"]
    decision.load_ledgers()
    issue = markers.issue_from_branch((pull.get("head") or {}).get("ref") or "")
    if issue is not None:
        item = gh.issue(cfg.org, name, issue)
        if item.get("state") == "open":
            decision.open_issues[name] = {issue: item}
    decision.handle_pull(repo, pull)
    if not decision.actions:
        raise NotReady("the planner did not approve a merge")
    (action,) = decision.actions
    if action["sha"] != sha:
        raise NotReady(f"requested head {sha} changed during the readiness check")
    require_head(gh.pull(cfg.org, name, number), sha)
    return action["approved_run"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", metavar="REPO")
    parser.add_argument("pr", metavar="PR")
    parser.add_argument("sha", metavar="SHA")
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", args.repo) or args.repo in (".", ".."):
            raise NotReady("REPO must be a repository name in the configured business")
        if not re.fullmatch(r"[0-9]{1,20}", args.pr) or int(args.pr) == 0:
            raise NotReady("PR must be a positive pull request number")
        if not re.fullmatch(r"[0-9a-fA-F]{40}", args.sha):
            raise NotReady("SHA must be a full 40-character commit ID")
        cfg = config.load()
        gh = runtime.github_from_env("GH_TOKEN")
        run = approving_run(cfg, gh, args.repo, int(args.pr), args.sha.lower())
    except (NotReady, config.ConfigError, planner.LedgerError, OSError) as error:
        print(runtime.one_line(str(error)))
        return 1
    except GitHubError as error:
        print(f"GitHub could not complete the readiness check (HTTP {error.status})")
        return 1
    except runtime.Stop as error:
        return error.code
    print(f"Ready to merge {args.sha.lower()}: approved by run {run}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
