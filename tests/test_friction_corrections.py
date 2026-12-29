"""Exercise the doctor's correction pass with local pull request records."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import doctor as doctor_steps
from agentlib import config, doctor, friction, runtime
from agentlib.github import GitHub, GitHubError

NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


# GitHub REST API 2022-11-28, "List pull requests":
# https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28#list-pull-requests
# Verified 2026-12-17 in GitHub's OpenAPI description (pulls/list,
# pull-request-simple, nullable-simple-user, and author-association), via
# https://registry.npmjs.org/@octokit/openapi/-/openapi-24.0.0.tgz
# These records project the response onto the fields the correction check reads.
def pull(number: int, *, ref: str = "main", author_association: str = "OWNER",
         user_type: str = "User", merged_at: str | None = "2026-12-17T10:00:00Z",
         title: str = "Revert a change"):
    return {
        "number": number,
        "title": title,
        "merged_at": merged_at,
        "base": {"ref": ref},
        "author_association": author_association,
        "user": {"type": user_type},
    }


class CorrectionRecords:
    """Serve the collector's exact list queries from local response records."""

    closed_pulls = GitHub.closed_pulls

    def __init__(self, pulls):
        self.pulls = pulls

    def paginate(self, path, params, *, max_pages):
        if path == "repos/acme/app/pulls":
            if params == {"state": "closed", "sort": "updated", "direction": "desc"} and max_pages == 1:
                return self.pulls[:100]
        elif path == "repos/acme/agents/issues":
            # The label is the business's own name for it, so a copy for another business asks for another.
            state = config.load(need_timezone=False).label("state")
            if params == {"labels": state, "state": "all", "per_page": 100} and max_pages == 3:
                return []
        else:
            raise GitHubError(404, "GET", path, "Not Found")
        raise GitHubError(422, "GET", path, "Validation Failed")


def findings(corrections):
    return doctor.check_friction({
        "control_repo": "agents",
        "taken_at": doctor.iso(NOW),
        "friction": {"corrections": [dict(row, at=doctor.iso(row["at"])) for row in corrections]},
    })


class CorrectionFriction(unittest.TestCase):
    def test_collector_passes_owner_reverts_to_the_friction_check(self):
        github = CorrectionRecords([
            pull(1, ref="trunk"),
            pull(2, ref="trunk"),
            pull(3, ref="trunk"),
            pull(4, ref="trunk", author_association="CONTRIBUTOR"),
        ])
        collector = doctor_steps.Collector(
            github, "acme", [{"name": "app", "default_branch": "trunk"}], NOW, control_repo="agents",
        )
        with patch.object(runtime, "STORE_LEDGERS", None):
            collector.stacked_pulls()
            data = collector.friction()
        self.assertEqual(collector.problems, [])
        result = doctor.check_friction({
            "control_repo": "agents",
            "taken_at": doctor.iso(NOW),
            "friction": data,
        })
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].facts["kind"], "correction")
        self.assertEqual(result[0].evidence, ["- app#1", "- app#2", "- app#3"])

    def test_owner_reverts_produce_one_ticket_with_distinct_pull_references(self):
        result = findings([{"ref": f"app#{n}", "at": NOW} for n in (1, 2, 2, 3)])
        self.assertEqual(len(result), 1)
        finding = result[0]
        self.assertEqual((finding.action, finding.lane, finding.repo), ("ticket", "lead", "agents"))
        self.assertEqual(finding.facts["kind"], "correction")
        self.assertIn("app#1, app#2, app#3", finding.ticket_body)
        self.assertNotIn("Revert a change", finding.ticket_body)

    def test_only_recent_owner_reverts_on_the_default_branch_count(self):
        corrections = friction.owner_reverts("app", "main", [
            pull(1), pull(2), pull(2),
            pull(3, author_association="CONTRIBUTOR"),
            pull(4, user_type="Bot"),
            pull(5, merged_at=None),
            pull(6, merged_at="2026-12-15T11:59:59Z"),
            pull(7, title="Add a feature"),
            pull(8, ref="topic"),
            pull(9, merged_at="2026-12-17T12:00:01Z"),
        ], NOW)
        merged = datetime(2026, 12, 17, 10, tzinfo=timezone.utc)
        self.assertEqual(corrections, [{"ref": "app#1", "at": merged}, {"ref": "app#2", "at": merged}])
        self.assertEqual(findings(corrections), [])
