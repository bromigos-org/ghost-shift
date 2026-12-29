"""The shift doctor's correction signal (agentlib/friction.py `owner_reverts`), end to end through the
collector, in a module that passes when it runs alone.

Owner-authored reverts merged into a repository's default branch count as corrections; an ordinary revert (by a
contributor, a member or a bot, into another branch, or never merged) does not. tests/test_friction_corrections.py
checks the same collector, but reads business.yml's `ledger_sources` as they are unless another module imported
fake_github first (its `_no_ledger_moved`). Run alone, its collector reports the Unstick ledger (`dual`) as unreadable.
This module imports fake_github itself, as the repository's other doctor tests do, so it holds in any order."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fake_github import NOW as _FIXTURE_NOW  # noqa: F401  (import path; every ledger on GitHub, as a made-up control repo's)

import doctor as doctor_steps
from agentlib import config, doctor, friction, runtime
from agentlib.github import GitHub, GitHubError

NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
MERGED = "2026-12-17T10:00:00Z"


# GitHub REST API 2022-11-28, "List pull requests":
# https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28#list-pull-requests
# The record keeps the fields the correction check reads, with the shapes tests/test_friction_corrections.py
# checked against GitHub's OpenAPI description on 2026-12-17 (pull-request-simple, nullable-simple-user,
# author-association): `author_association` is one of OWNER, MEMBER, COLLABORATOR, CONTRIBUTOR, FIRST_TIMER,
# FIRST_TIME_CONTRIBUTOR, MANNEQUIN, NONE; `user.type` is "User" or "Bot"; `merged_at` is null when not merged.
def pull(number: int, *, ref: str = "trunk", association: str = "OWNER", user_type: str = "User",
         merged_at: str | None = MERGED, title: str = "Revert \"Add a feature\""):
    return {"number": number, "title": title, "merged_at": merged_at, "base": {"ref": ref},
            "author_association": association, "user": {"type": user_type}}


# The two list calls the collector makes, as GitHub documents them (REST API 2022-11-28, read 2026-12-25):
# - "List pull requests", GET /repos/{owner}/{repo}/pulls:
#   https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28#list-pull-requests
#   state: open|closed|all; head; base; sort: created|updated|popularity|long-running; direction: asc|desc;
#   per_page (max 100); page. Status codes: 200, 304, 422 ("Validation failed").
# - "List repository issues", GET /repos/{owner}/{repo}/issues:
#   https://docs.github.com/en/rest/issues/issues?apiVersion=2022-11-28#list-repository-issues
#   milestone, state: open|closed|all, assignee, type, creator, mentioned, issue_field_values, labels,
#   sort: created|updated|comments, direction: asc|desc, since, per_page (max 100), page.
#   Status codes: 200, 301, 404 ("Resource not found"), 422.
# The real callers: scripts/agentlib/github.py `closed_pulls` (state=closed, sort=updated, direction=desc, one
# page) and scripts/doctor.py `Collector.ledger_issues` (labels=<the state label>, state=all, per_page=100,
# three pages); scripts/agentlib/github.py `paginate` adds per_page=100 when the caller gave none.
DOCUMENTED = {
    "pulls": {"state": {"open", "closed", "all"}, "head": None, "base": None,
              "sort": {"created", "updated", "popularity", "long-running"}, "direction": {"asc", "desc"},
              "per_page": None, "page": None},
    "issues": {"milestone": None, "state": {"open", "closed", "all"}, "assignee": None, "type": None, "creator": None,
               "mentioned": None, "issue_field_values": None, "labels": None, "sort": {"created", "updated", "comments"},
               "direction": {"asc", "desc"}, "since": None, "per_page": None, "page": None},
}


class Records:
    """A stand-in for agentlib.github.GitHub's `paginate` over the two documented list calls above, for the
    repository `acme/app` and the control repository `acme/agents` only. Another path is GitHub's 404; a
    parameter the call does not document, or a value outside its documented choices, is refused with 422
    (GitHub validates the documented enums; it is stricter here only in refusing unknown names). A page holds
    at most per_page (max 100) records. Every query it served is kept in `asked`."""

    closed_pulls = GitHub.closed_pulls

    def __init__(self, pulls, issues=()):
        self.pulls = list(pulls)
        self.issues = list(issues)
        self.asked = []

    def paginate(self, path, params=None, key=None, max_pages=50):
        params = dict(params or {})
        params.setdefault("per_page", 100)          # as agentlib/github.py `paginate`
        if path == "repos/acme/app/pulls":
            kind, records = "pulls", self.pulls
        elif path == "repos/acme/agents/issues":
            kind, records = "issues", self.issues
        else:
            raise GitHubError(404, "GET", path, "Not Found")
        for name, value in params.items():
            if name not in DOCUMENTED[kind]:
                raise GitHubError(422, "GET", path, f"Validation Failed: {name}")
            choices = DOCUMENTED[kind][name]
            if choices is not None and value not in choices:
                raise GitHubError(422, "GET", path, f"Validation Failed: {name}={value}")
        per_page = params["per_page"]
        if type(per_page) is not int or per_page < 1:
            raise GitHubError(422, "GET", path, "Validation Failed: per_page")
        self.asked.append((path, params, max_pages))
        if kind == "issues":
            records = [r for r in records if params.get("labels") in r.get("labels", ())]
        return records[:min(per_page, 100) * max_pages]


def collect(pulls, github=None):
    """The collector's friction data and the doctor's findings from it, with the collector's problems."""
    collector = doctor_steps.Collector(github or Records(pulls), "acme", [{"name": "app", "default_branch": "trunk"}], NOW,
                                       control_repo="agents")
    with patch.object(runtime, "STORE_LEDGERS", None):
        data = collector.friction()
    found = doctor.check_friction({"control_repo": "agents", "taken_at": doctor.iso(NOW), "friction": data})
    return data, found, collector.problems


ORDINARY = [
    pull(11, association="CONTRIBUTOR"),
    pull(12, association="MEMBER"),
    pull(13, association="COLLABORATOR"),
    pull(14, user_type="Bot"),
    pull(15, ref="topic"),
    pull(16, merged_at=None),
]


class RevertSignal(unittest.TestCase):
    def test_owner_reverts_count_as_a_correction(self):
        data, found, problems = collect([pull(1), pull(2), pull(3)])
        self.assertEqual(problems, [])
        self.assertEqual([c["ref"] for c in data["corrections"]], ["app#1", "app#2", "app#3"])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].facts["kind"], "correction")
        self.assertEqual(found[0].evidence, ["- app#1", "- app#2", "- app#3"])

    def test_ordinary_reverts_are_no_correction(self):
        data, found, problems = collect(ORDINARY)
        self.assertEqual(problems, [])
        self.assertEqual(data["corrections"], [])
        self.assertEqual(found, [])

    def test_ordinary_reverts_do_not_make_up_the_threshold(self):
        self.assertGreater(len(ORDINARY) + 2, friction.FRICTION_TICKETS)
        data, found, problems = collect([pull(1), pull(2), *ORDINARY])
        self.assertEqual(problems, [])
        self.assertEqual([c["ref"] for c in data["corrections"]], ["app#1", "app#2"])
        self.assertEqual(found, [])


class StandIn(unittest.TestCase):
    def test_the_collector_asks_exactly_the_documented_queries(self):
        github = Records([pull(1)])
        collect([], github)
        state = config.load(need_timezone=False).label("state")
        self.assertEqual(sorted(github.asked), sorted([
            ("repos/acme/app/pulls", {"state": "closed", "sort": "updated", "direction": "desc", "per_page": 100}, 1),
            ("repos/acme/agents/issues", {"labels": state, "state": "all", "per_page": 100}, 3),
        ]))

    def test_it_refuses_what_github_refuses(self):
        github = Records([])
        for path, params, status in [
            ("repos/acme/app/pulls", {"state": "merged"}, 422),
            ("repos/acme/app/pulls", {"sort": "comments"}, 422),
            ("repos/acme/agents/issues", {"direction": "newest"}, 422),
            ("repos/acme/app/pulls", {"per_page": "all"}, 422),
            ("repos/acme/other/pulls", {}, 404),
            ("repos/acme/app/pulls/1/files", {}, 404),
        ]:
            with self.subTest(path=path, params=params), self.assertRaises(GitHubError) as caught:
                github.paginate(path, params, max_pages=1)
            self.assertEqual(caught.exception.status, status)
        self.assertEqual(github.asked, [])


if __name__ == "__main__":
    unittest.main()
