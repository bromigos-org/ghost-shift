"""The shift doctor's `forge_runners` check (the lab's docs/forgejo.md
"Runners" and "Reading the checks"; control#2862): a forge runner pod Pending
for more than 20 minutes, Docker failing to start inside its Kata VM (dind in
CrashLoopBackOff or Error, or restarted more than 3 times), or a check on the
forge waiting 20 minutes with no online runner for its labels, or an hour
with one."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import doctor as steps  # noqa: E402
from agentlib import doctor, schedules  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402


def runners(*rows):
    """`forge_runners` rows: (pod labels, what, value[, reason])."""
    return [({**labels, "what": what, **({"reason": extra[0]} if extra else {})}, value) for labels, what, value, *extra in rows]


def answer(**series):
    return {"results": {name: {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
                        for name, rows in series.items()}}


GITHUB = {"control_repo": "example/agents", "taken_at": "2026-12-12T12:30:00Z"}
NS = "forgejo-bromigos"
SNAP = {"namespace": NS, "pod": "forgejo-runner-snap-0"}


class ForgeRunners(unittest.TestCase):
    def test_a_runner_pending_over_20_minutes_is_a_slow_ticket_for_the_lead(self):
        (found,) = doctor.check_forge_runners(GITHUB, answer(forge_runners=runners((SNAP, "pending_s", 21 * 60),
                                                                                   ({"namespace": NS, "pod": "forgejo-runner-construct-0"}, "pending_s", 19 * 60))))
        self.assertEqual((found.check, found.severity, found.action, found.repo, found.lane),
                         ("forge_runners", "slow", "ticket", "example/agents", "lead"))
        self.assertEqual(found.key, f"forge_runners:{NS}:2026-12-12")
        self.assertEqual(found.summary, "`forgejo-runner-snap-0`: Pending for 21 minutes.")
        self.assertNotIn("construct", " ".join(found.evidence))
        self.assertIn("## Done when", found.ticket_body)
        self.assertIn("spark-memory", found.ticket_body)

    def test_docker_that_will_not_start_in_the_vm(self):
        for rows in (runners((SNAP, "dind_failing", 1, "CrashLoopBackOff")), runners((SNAP, "dind_failing", 1, "Error")),
                     runners((SNAP, "dind_restarts", 4))):
            (found,) = doctor.check_forge_runners(GITHUB, answer(forge_runners=rows))
            self.assertIn("Docker (`dind`)", found.summary)
            self.assertIn("-c dind --previous", " ".join(found.evidence))
        (found,) = doctor.check_forge_runners(GITHUB, answer(forge_runners=runners((SNAP, "dind_failing", 1, "CrashLoopBackOff"),
                                                                                    (SNAP, "dind_restarts", 7))))
        self.assertEqual(found.summary, "`forgejo-runner-snap-0`: Docker (`dind`) CrashLoopBackOff; Docker (`dind`) restarted 7 times.")

    def test_healthy_other_pods_unknown_or_unread_is_nothing(self):
        healthy = answer(forge_runners=runners((SNAP, "pending_s", 20 * 60), (SNAP, "dind_restarts", 3),
                                               (SNAP, "dind_failing", 0, "CrashLoopBackOff"), (SNAP, "something_else", 99),
                                               ({"namespace": NS, "pod": "forgejo-7f9"}, "dind_failing", 1, "Error"),
                                               ({"namespace": "arc-runners", "pod": "forgejo-runner-x"}, "dind_failing", 1, "Error")))
        self.assertEqual(doctor.check_forge_runners(GITHUB, healthy), [])
        self.assertEqual(doctor.check_forge_runners(GITHUB, None), [])
        self.assertEqual(doctor.check_forge_runners(GITHUB, {"results": {"forge_runners": {"status": "error", "reason": "x"}}}), [])

    def test_a_check_with_no_runner_for_its_labels_or_long_behind_one(self):
        amd = {"namespace": NS, "runs_on": "lab-amd64"}
        arm = {"namespace": NS, "runs_on": "lab-arm64"}
        (found,) = doctor.check_forge_runners(GITHUB, answer(forge_runners=runners(
            (amd, "job_wait_s", 25 * 60), (amd, "unmatched_wait_s", 25 * 60), (arm, "job_wait_s", 61 * 60),
            ({"namespace": NS}, "exporter_up", 1))))
        self.assertEqual(found.key, f"forge_runners:{NS}:2026-12-12")
        self.assertEqual(found.evidence[:2], ["Checks on `lab-amd64`: waiting 25 minutes with no online runner carrying those labels.",
                                              "Checks on `lab-arm64`: waiting 61 minutes for a runner."])
        self.assertIn("the set for that label is at 0", found.ticket_body)
        # A runner pod's line comes first, then the checks'.
        (found,) = doctor.check_forge_runners(GITHUB, answer(forge_runners=runners(
            (amd, "job_wait_s", 25 * 60), (amd, "unmatched_wait_s", 25 * 60), (SNAP, "pending_s", 30 * 60))))
        self.assertEqual(found.summary, "`forgejo-runner-snap-0`: Pending for 30 minutes.")
        self.assertEqual(len(found.evidence), 3)

    def test_checks_waiting_their_turn_are_nothing(self):
        amd = {"namespace": NS, "runs_on": "lab-amd64"}
        quiet = answer(forge_runners=runners((amd, "job_wait_s", 50 * 60), (amd, "unmatched_wait_s", 19 * 60),
                                             ({"namespace": NS}, "exporter_up", 0),
                                             ({"namespace": "arc-runners", "runs_on": "lab-amd64"}, "unmatched_wait_s", 99 * 60)))
        self.assertEqual(doctor.check_forge_runners(GITHUB, quiet), [])

    def test_a_check_that_only_fails(self):
        def row(check, passed, n):
            return ({"namespace": NS, "repo": "example-work/agents", "check": check, "ever_passed": passed}, "failing_row", n)
        (found,) = doctor.check_forge_runners(GITHUB, answer(forge_runners=runners(row("lab amd64", "false", 67), row("lab arm64", "true", 10))))
        self.assertEqual(found.evidence[:2], ['Check "lab amd64" of example-work/agents: failed 67 times in a row and has never passed.',
                                              'Check "lab arm64" of example-work/agents: failed 10 times in a row.'])
        self.assertIn("has passed since", found.ticket_body)
        self.assertEqual(doctor.check_forge_runners(GITHUB, answer(forge_runners=runners(
            row("lab amd64", "false", 2), row("lab arm64", "true", 9)))), [])

    def test_a_branch_with_a_workflow_of_its_own_is_named_only_when_it_is_nobodys(self):
        now, one, two = datetime(2026, 12, 12, 12, 30, tzinfo=timezone.utc), "1" * 40, "2" * 40
        def own(branch, commit=one, repo="example-work/app", **more):
            return ({"namespace": NS, "repo": repo, "branch": branch, "commit": commit, **more}, "own", 1)
        lab = answer(forge_branches=runners(own("feat/a"), own("feat/b", two), own("bad`name"), own("feat/c", "short"), own("feat/d", namespace="elsewhere"), ({"namespace": NS, "repo": "example-work/app"}, "unread", 0)))
        # The first run that hears of a branch says nothing: the next one asks whose it is.
        seen = doctor.forge_branches_seen(GITHUB, lab, now)
        self.assertEqual(seen, {f"example-work/app feat/{x}": {"commit": c, "since": "2026-12-12T12:30:00Z", "whose": ""} for x, c in (("a", one), ("b", two))})
        self.assertEqual(doctor.check_forge_branches({**GITHUB, "forge_branches_seen": seen}, lab), [])

        def told(a, b="open", **more):
            words = {"example-work/app feat/a": {**seen["example-work/app feat/a"], "whose": a, **more}, "example-work/app feat/b": {**seen["example-work/app feat/b"], "whose": b}}
            return {**GITHUB, "forge_branches_seen": words}
        for whose in ("open", "ticket", "merged", "item", ""):
            self.assertEqual(doctor.check_forge_branches(told(whose), lab), [], whose)
        (found,) = doctor.check_forge_branches(told("nobody: its pull request #7 was closed"), lab)
        self.assertEqual(found.evidence, ["example-work/app: `feat/a` at 111111111111, its pull request #7 was closed."])
        self.assertEqual((found.key, found.check, found.action, found.repo), ("forge_branches", "forge_branches", "ticket", GITHUB["control_repo"]))
        (both,) = doctor.check_forge_branches(told("nobody: no pull request", "nobody: no pull request"), lab)
        self.assertEqual((both.key, len(both.evidence)), (found.key, 2), "another branch goes on the same ticket")
        self.assertNotEqual(both.fingerprint, found.fingerprint)
        (item,) = doctor.check_forge_branches(told("item", since="2026-12-05T12:30:00Z"), lab)
        self.assertIn("a tracker item's, 7 days here with no pull request", item.evidence[0])

        # What is known is kept while the branch is at that commit, and nothing is lost when the lab doesn't answer.
        known = told("merged")
        kept = doctor.forge_branches_seen(known, answer(forge_branches=runners(own("feat/a"), own("feat/b", one))), now + timedelta(hours=1))
        self.assertEqual([kept[f"example-work/app feat/{x}"]["whose"] for x in "ab"], ["merged", ""])
        self.assertEqual(doctor.forge_branches_seen(known, None, now), known["forge_branches_seen"])
        self.assertEqual(doctor.forge_branches_seen(known, answer(forge_branches=[]), now), {}, "gone from the forge")
        moved = answer(forge_branches=runners(own("feat/a", two)))
        self.assertEqual(doctor.check_forge_branches(told("nobody: no pull request"), moved), [], "said of another commit")

    def test_branches_nobody_looked_at(self):
        def row(repo, what, n):
            return ({"namespace": NS, "repo": f"example-work/{repo}"}, what, n)
        (blind,) = doctor.check_forge_branches(GITHUB, answer(forge_branches=runners(row("app", "unread", 2), row("web", "unnamed", 1), row("web", "other", 4), ({"namespace": NS}, "not_counted", 0))))
        self.assertEqual(blind.key, "forge_branches:unread")
        self.assertEqual([line.partition(":")[0] for line in blind.evidence], ["every working copy", "example-work/app", "example-work/web"])
        self.assertIn("the count failed", blind.evidence[0], "no number is not a zero")
        self.assertEqual(doctor.check_forge_branches(GITHUB, None), [])
        for registered in (dict(doctor.CHECKS), schedules.DOCTOR_CHECKS, doctor.CONTROL_REPO_CHECKS, doctor.LAB_CHECKS, doctor.OPTIONAL_LAB_QUERIES):
            self.assertIn("forge_branches", registered)

    def test_whose_a_branch_is(self):
        class Hub:
            def __init__(self):
                self.asked = []

            def issue(self, _org, repo, number):
                self.asked.append(f"{repo}#{number}")
                return {"state": "open" if number == 5 else "closed"}

            def pull(self, _org, _repo, number):
                if number == 9:
                    raise GitHubError(502, "GET", "x", "Bad gateway")
                return PULLS[number]

            def pulls_for_branch(self, _org, repo, branch):
                self.asked.append(f"{repo} {branch}")
                return [p for p in PULLS.values() if p["head"]["ref"] == branch]
        one, two = "1" * 40, "2" * 40
        def pull(number, ref, state="closed", merged=None):
            return {"number": number, "state": state, "merged_at": merged, "head": {"ref": ref, "sha": one}}
        PULLS = {p["number"]: p for p in (pull(1, "feat/open", "open"), pull(2, "feat/merged", merged="2026-12-01T00:00:00Z"), pull(3, "feat/closed"), pull(4, "feat/closed"),
                                          pull(6, "agent/issue-6", "open"))}
        cases = {("feat/open", two): "open", ("feat/merged", one): "merged", ("feat/merged", two): "nobody: its pull request #2 was merged at another commit",
                 ("feat/closed", one): "nobody: its pull request #4 was closed", ("feat/none", one): "nobody: no pull request",
                 ("agent/issue-5", one): "ticket", ("wip/issue-5/run-7.1", one): "ticket", ("candidate/issue-6", one): "open", ("agent/issue-8", one): "nobody: no pull request",
                 ("candidate/pr-1", two): "open", ("merge-queue/main/pr-2", two): "merged", ("merge-queue/main/pr-3", two): "nobody: its pull request #3 was closed",
                 ("agent/ticket 12", one): "item", ("merge-queue/main/pr-9", one): ""}
        for (branch, commit), whose in cases.items():
            with self.subTest(branch):
                hub, name = Hub(), f"example-work/app {branch}"
                reader = steps.Collector(hub, "example", [], datetime(2026, 12, 12, tzinfo=timezone.utc), control_repo="agents",
                                         forge_branches_seen={name: {"commit": commit, "since": "x", "whose": "open"}, "elsewhere-work/app x": {"commit": one}, "odd": {}})
                self.assertEqual(reader.forge_branches(), {name: {"commit": commit, "since": "x", "whose": whose}})
                self.assertEqual(getattr(reader, "unread_checks", set()), set() if whose else {"forge_branches"}, "no answer closes no ticket")
        hub = Hub()
        reader = steps.Collector(hub, "example", [], datetime(2026, 12, 12, tzinfo=timezone.utc), forge_branches_seen={"example-work/app feat/merged": {"commit": one, "whose": "merged"}})
        self.assertEqual((reader.forge_branches()["example-work/app feat/merged"]["whose"], hub.asked), ("merged", []), "merged is asked once")

    def test_it_is_registered_everywhere_a_check_must_be(self):
        self.assertIn("forge_runners", dict(doctor.CHECKS))
        self.assertIn("forge_runners", schedules.DOCTOR_CHECKS)
        self.assertIn("forge_runners", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("forge_runners", doctor.LAB_CHECKS)
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["forge_runners"], ("namespace", "pod", "runs_on", "repo", "check", "ever_passed", "what", "reason"))
        self.assertFalse([name for name in doctor.OPTIONAL_LAB_QUERIES if name.startswith("forge_runner_")])


if __name__ == "__main__":
    unittest.main()
