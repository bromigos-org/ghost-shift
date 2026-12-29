"""Exercise the proposal gate with job and evidence values and no filing service."""

from copy import deepcopy
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agentlib import proposalgate, ticketstyle, trackeritems  # noqa: E402


CONTROL = "agents"
JOB = proposalgate.Job("nightly-review", 4711, True)
PATH = "docs/digests.md"
PAGE = "https://example.org/guides/digests"


def proposal(**overrides):
    return {
        "title": "Show source links in the nightly digest",
        "why": "Readers have to look up the source of each digest finding.",
        "acceptance": "Done when each digest finding links to its source.",
        "kind": "docs",
        "repo": CONTROL,
        "size": 20,
        "paths": [PATH],
        "evidence": [f"{PATH}:4-8", PAGE],
        **overrides,
    }


class ProposalGateIsolationTest(unittest.TestCase):
    def setUp(self):
        # Evidence is the value handed to the gate after archive collection.
        # The gate's real Evidence.knows decides which citations it verifies.
        self.evidence = proposalgate.Evidence(
            sources=frozenset({PAGE}), files={(CONTROL, PATH): 8}
        )

    def decide(self, *candidates, job=JOB):
        return proposalgate.eligible(list(candidates), job, self.evidence, CONTROL)

    def assert_rejected(self, candidate, reason, why, *, job=JOB):
        kept, rejected = self.decide(candidate, job=job)
        self.assertEqual(kept, [])
        self.assertEqual([r["title"] for r in rejected], [candidate["title"]])
        self.assertEqual(rejected[0]["reason"], reason)
        self.assertIn(why, rejected[0]["why"])

    def test_job_identity_must_be_complete_and_successful(self):
        candidate = proposal()
        kept, rejected = self.decide(candidate)
        self.assertEqual(len(kept), 1)
        self.assertEqual(rejected, [])
        for job in (
            None,
            proposalgate.Job("", JOB.run, True),
            proposalgate.Job(JOB.schedule, 0, True),
            proposalgate.Job(JOB.schedule, True, True),
            proposalgate.Job(JOB.schedule, JOB.run, False),
        ):
            with self.subTest(job=job):
                self.assert_rejected(candidate, "job", "identity is incomplete", job=job)

    def test_protected_targets_are_rejected_for_the_proposing_job(self):
        for path in (
            ".github/workflows/nightly.yml",
            "AGENTS.md",
            "scripts/agentlib/controlpaths.py",
            "scripts/agentlib/planner.py",
            "schedules/nightly-review.md",
        ):
            with self.subTest(path=path):
                self.assert_rejected(proposal(paths=[path]), "protected", path)

        candidate = proposal(paths=["schedules/nightly-review.md"])
        kept, rejected = self.decide(candidate, job=proposalgate.Job("weekly-review", JOB.run, True))
        self.assertEqual([r["ticket"]["paths"] for r in kept], [candidate["paths"]])
        self.assertEqual(rejected, [])

    def test_run_evidence_must_be_read_and_match_the_target_repository(self):
        for overrides, unread in (
            ({"evidence": [PAGE, "https://example.org/guides/unread"]}, "https://example.org/guides/unread"),
            ({"evidence": [PAGE, f"{PATH}:8-9"]}, f"{PATH}:8-9"),
            ({"repo": "another-project"}, f"{PATH}:4-8"),
        ):
            with self.subTest(overrides=overrides):
                self.assert_rejected(proposal(**overrides), "unverified", f"the run did not read {unread}")

        # A read page still verifies a citation when the target is another repo.
        kept, rejected = self.decide(proposal(repo="another-project", evidence=[PAGE]))
        self.assertEqual([r["ticket"]["repo"] for r in kept], ["another-project"])
        self.assertEqual(rejected, [])

    def test_missing_target_repository_is_rejected(self):
        candidate = proposal(evidence=[PAGE])
        del candidate["repo"]
        self.assert_rejected(candidate, "shape", "missing: repo")
        self.assert_rejected(dict(candidate, repo=""), "shape", "`repo` is a repository name")

    def test_tracker_metadata_and_key_survive_validation_without_filing(self):
        first = proposal(module="Documentation", labels=["docs"], parent="DOCS-7")
        second = proposal(title="Show the digest date next to each finding")
        blocked = proposal(title="Cite the unread digest guide", evidence=["https://example.org/guides/unread"])
        candidates = [first, blocked, second]
        original = deepcopy(candidates)
        refuse = AssertionError("proposal validation must not reach filing or the network")
        with (
            patch.object(trackeritems, "item", side_effect=refuse) as item,
            patch.object(trackeritems, "block", side_effect=refuse) as block,
            patch.object(socket.socket, "connect", side_effect=refuse) as connect,
        ):
            kept, rejected = self.decide(*candidates)
            self.assertEqual(self.decide(*candidates), (kept, rejected))
            next_run, next_rejected = self.decide(
                *candidates, job=proposalgate.Job(JOB.schedule, JOB.run + 1, True)
            )
        item.assert_not_called()
        block.assert_not_called()
        connect.assert_not_called()
        self.assertEqual(candidates, original)
        self.assertEqual([(r["title"], r["reason"]) for r in rejected], [(blocked["title"], "unverified")])
        self.assertEqual(next_rejected, rejected)
        self.assertEqual([r["ticket"]["title"] for r in kept], [first["title"], second["title"]])
        self.assertEqual([r["key"] for r in kept], ["schedule/nightly-review/4711/1", "schedule/nightly-review/4711/2"])
        self.assertEqual([r["key"] for r in next_run], ["schedule/nightly-review/4712/1", "schedule/nightly-review/4712/2"])
        ticket = kept[0]["ticket"]
        for field in ("repo", "module", "labels", "parent", "paths", "evidence"):
            with self.subTest(field=field):
                self.assertEqual(ticket[field], first[field])

        # The gate returns the data the pure renderer needs for the footer.
        document = ticketstyle.document(ticket, "", kept[0]["key"])
        footer = "For the system: key schedule/nightly-review/4711/1"
        self.assertEqual(document["footer"], footer)
        self.assertEqual(ticketstyle.markdown(document, small=False).splitlines()[-2:], ["---", footer])
