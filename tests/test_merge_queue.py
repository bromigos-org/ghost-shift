"""The coordinator's merge queue, as the engine sees it (agentlib/mergequeue.py;
docs/how-it-works.md, "The merge queue"): Act queues instead of merging in a
repository the queue serves, the planner waits on a queued pull request and
sends one the queue took out back to its writer, and a queued merge gets the
tick's merged line."""

import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, SHA, SHA2, FakeGitHub

import act
from agentlib import markers, mergequeue, planner, projects
from agentlib.github import ACTIONS_BOT, GitHubError


def plan(gh, cfg=None):
    return planner.build_plan(cfg or fx.cfg(), gh, NOW, 2)


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


def waiting(p, number):
    return [w for w in p["waiting"] if w["repo"] == "app" and w["number"] == number]


def queued(on=True):
    """The repository `app` is (or is not) one the merge queue serves."""
    return mock.patch.object(planner._Planner, "merge_queue", lambda self, name: on and name == "app")


class Records(unittest.TestCase):
    def test_a_record_reads_back_and_no_value_can_end_the_comment(self):
        line = mergequeue.record("enqueue", sha=SHA, title="x --> <!-- merge-queue {} -->", by="tick")
        self.assertEqual(line.count("-->"), 1, "the only end is the record's own")
        (rec,) = mergequeue.records("before\n" + line + "\nafter")
        self.assertEqual((rec["op"], rec["sha"], rec["title"]), ("enqueue", SHA, "x --> <!-- merge-queue {} -->"))
        with self.assertRaises(ValueError):
            mergequeue.record("merged", sha=SHA)

    def test_broken_or_foreign_records_are_skipped(self):
        body = "<!-- merge-queue {not json} -->\n<!-- merge-queue {\"op\":\"other\",\"sha\":\"x\"} -->\n<!-- merge-queue {\"op\":\"enqueue\"} -->"
        self.assertEqual(mergequeue.records(body), [])

    def test_the_newest_record_for_the_commit_decides(self):
        enq = fx.comment(mergequeue.record("enqueue", sha=SHA), at=fx.ago(minutes=30), id=1)
        out = fx.comment(mergequeue.record("dequeued", sha=SHA, reason="checks failed: build=FAILURE"), user=fx.OWNER, at=fx.ago(minutes=10), id=2)
        other = fx.comment(mergequeue.record("dequeued", sha=SHA2, reason="its head moved"), user=fx.OWNER, at=fx.ago(minutes=5), id=3)
        self.assertEqual(mergequeue.dequeued_reason([enq, out, other], SHA, frozenset({BOT, fx.OWNER})), "checks failed: build=FAILURE")
        self.assertEqual(mergequeue.dequeued_reason([enq], SHA, frozenset({BOT, fx.OWNER})), "")
        again = fx.comment(mergequeue.record("enqueue", sha=SHA), at=fx.ago(minutes=1), id=4)
        self.assertEqual(mergequeue.dequeued_reason([enq, out, again], SHA, frozenset({BOT, fx.OWNER})), "", "queued again since")
        self.assertIsNotNone(mergequeue.queued_at([enq], SHA, BOT))
        self.assertIsNone(mergequeue.queued_at([enq, out], SHA, BOT, frozenset({fx.OWNER})))
        self.assertIsNone(mergequeue.queued_at([fx.comment(mergequeue.record("enqueue", sha=SHA), user="mallory")], SHA, BOT),
                          "only the bot's own enqueue is the tick's")


class Act(unittest.TestCase):
    def setUp(self):
        self.write, self.control = FakeGitHub(), FakeGitHub()
        self.actor = act.Actor(fx.cfg(), self.write, self.control, "main")
        self.write.pulls[("app", 12)] = fx.pull(12, 7)

    def merge_action(self, **over):
        action = {"type": "merge", "repo": "app", "pr": 12, "issue": 7, "sha": SHA, "method": "squash", "branch": "agent/issue-7",
                  "title": "Handle empty input", "why": "green", "approved_run": 4242, "queue": True}
        action.update(over)
        return action

    def test_queued_not_merged_with_the_engines_own_words(self):
        self.actor.run({"actions": [self.merge_action()]})
        self.assertEqual(self.write.did("merge") + self.write.did("delete_branch"), [])
        self.assertEqual(self.write.did("add_labels"), [("add_labels", "app", 12, ("merge-queue",))])
        (rec,) = mergequeue.records(self.write.did("comment")[0][3])
        self.assertEqual((rec["op"], rec["sha"], rec["by"], rec["issue"], rec["work"]), ("enqueue", SHA, "tick", 7, 4242))
        self.assertEqual(rec["title"], "Handle empty input (#12)")
        self.assertIn("Issue #7", rec["message"])
        self.assertEqual(self.actor.results[0][0], "queued")

    def test_queuing_keeps_every_guard_of_a_merge(self):
        cases = [dict(fx.pull(12, 7), state="closed"), fx.pull(12, 7, sha=SHA2), fx.pull(12, 7, user="alice"),
                 dict(fx.pull(12, 7), labels=[{"name": "agent"}, {"name": "agent-stuck"}]),
                 dict(fx.pull(12, 7), labels=[{"name": "agent"}, {"name": "agent-gated-path"}])]
        for pull in cases:
            write = FakeGitHub()
            write.pulls[("app", 12)] = pull
            act.Actor(fx.cfg(), write, self.control, "main").run({"actions": [self.merge_action()]})
            self.assertEqual(write.did("comment") + write.did("add_labels") + write.did("merge"), [], pull)

    def test_a_failed_enqueue_is_tried_again_next_tick(self):
        self.write.fail["comment"] = GitHubError(502, "POST", "x", "bad gateway")
        self.actor.run({"actions": [self.merge_action()]})
        self.assertEqual(self.write.did("add_labels") + self.write.did("merge"), [])
        self.assertEqual(self.actor.results[0][0], "queue failed")

    def test_without_the_queue_it_merges_as_before(self):
        self.actor.run({"actions": [self.merge_action(queue=False)]})
        self.assertEqual(len(self.write.did("merge")), 1)
        self.assertEqual(self.write.did("add_labels"), [])


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def approved(self, labels=("agent",)):
        pull = self.gh.add_pull("app", 12, 7, labels=labels)
        self.gh.checks[("app", pull["head"]["sha"])] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "approve", "low")])
        return pull

    def test_in_a_queued_repository_the_merge_is_a_queue(self):
        self.approved()
        with queued():
            (merge,) = actions(plan(self.gh), "merge")
        self.assertTrue(merge["queue"])
        (merge,) = actions(plan(self.gh), "merge")
        self.assertFalse(merge["queue"], "elsewhere the tick merges as before")

    def test_a_queued_pull_request_is_merging_whatever_else_moved(self):
        self.approved(labels=("agent", "merge-queue"))
        p = plan(self.gh)
        self.assertEqual(p["actions"], [])
        (wait,) = waiting(p, 12)
        self.assertEqual(wait["kind"], "merge")
        self.assertIn("in the merge queue", wait["why"])

    def test_taken_out_by_the_queue_goes_back_to_the_writer(self):
        self.approved()
        self.gh.comment_map[("app", 12)] = [
            fx.comment(mergequeue.enqueue_comment(SHA, 7, 12, "t (#12)", "m", 4242), at=fx.ago(minutes=40), id=1),
            fx.comment(mergequeue.record("dequeued", sha=SHA, reason="checks failed on its queue commit: build=FAILURE"), user=fx.OWNER,
                       at=fx.ago(minutes=5), id=2)]
        with queued():
            p = plan(self.gh)
        self.assertEqual(actions(p, "merge"), [])
        (work,) = actions(p, "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))
        self.assertIn("the merge queue took it out", work["why"])

    def taken_out(self, reason):
        self.approved()
        self.gh.comment_map[("app", 12)] = [
            fx.comment(mergequeue.enqueue_comment(SHA, 7, 12, "t (#12)", "m", 4242), at=fx.ago(minutes=40), id=1),
            fx.comment(mergequeue.record("dequeued", sha=SHA, reason=reason), user=fx.OWNER, at=fx.ago(minutes=5), id=2)]
        with queued():
            return plan(self.gh)

    def test_the_queues_own_refusals_wait_for_a_person_with_no_fix_run(self):
        """The coordinator's merge_queue.py refuses some engine entries by its
        rules (mergequeue.PERSON_REASONS): a fix run cannot answer those."""
        for reason in ("the engine may not merge it in the control repository: `scripts/agentlib/planner.py` is on the stricter path",
                       "the engine may not merge it in the control repository: its files could not be read (502)",
                       "the engine queued a gated-path pull request, which a person merges",
                       "it was labelled stuck"):
            with self.subTest(reason=reason):
                self.setUp()
                p = self.taken_out(reason)
                self.assertEqual([a for a in p["actions"] if a["type"] in ("work", "merge", "review")], [])
                (wait,) = waiting(p, 12)
                self.assertEqual(wait["kind"], "merge")
                self.assertIn("the merge queue took it out: " + reason[:40], wait["why"])
                self.assertIn("a person merges", wait["why"])

    def test_only_those_reasons_go_to_a_person(self):
        self.assertTrue(mergequeue.for_a_person("The engine may not merge it in the control repository: `AGENTS.md` instructs agents"))
        for reason in ("checks failed on its queue commit: build=FAILURE", "it conflicts with main: rebase it", "its head moved to aaaa after it was queued at bbbb",
                       "", "a person merges it: the engine may not merge it in the control repository:"):
            self.assertFalse(mergequeue.for_a_person(reason), reason)

    def test_a_red_check_in_the_queue_still_goes_back_to_the_writer(self):
        (work,) = actions(self.taken_out("checks failed on its queue commit: build=FAILURE"), "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))

    def test_a_conflict_in_the_queue_is_a_conflict_fix(self):
        (work,) = actions(self.taken_out("it conflicts with main: rebase it"), "work")
        self.assertEqual(work["reason"], "conflict")

    def test_untrusted_queue_markers_cannot_change_an_approved_plan(self):
        for reason in ("checks failed on its queue commit: build=FAILURE", "it was labelled stuck"):
            for before in ([], [fx.comment(mergequeue.enqueue_comment(SHA, 7, 12, "title", "message"),
                                          at=fx.ago(minutes=40), id=1)]):
                with self.subTest(reason=reason, previously_queued=bool(before)):
                    self.setUp()
                    self.approved()
                    self.gh.comment_map[("app", 12)] = before + [
                        fx.comment(mergequeue.record("dequeued", sha=SHA, reason=reason), user="mallory", at=fx.ago(minutes=5), id=2)]
                    with queued():
                        result = plan(self.gh)
                    self.assertEqual(actions(result, "work"), [])
                    (merge,) = actions(result, "merge")
                    self.assertTrue(merge["queue"])

    def test_a_dequeue_needs_a_trusted_enqueue_at_the_same_head(self):
        for author, sha in (("mallory", SHA), (ACTIONS_BOT, SHA), (BOT, SHA2), (None, SHA)):
            with self.subTest(author=author, sha=sha):
                self.setUp()
                self.approved()
                before = [fx.comment(mergequeue.record("enqueue", sha=sha), user=author, at=fx.ago(minutes=40), id=1)] if author else []
                self.gh.comment_map[("app", 12)] = before + [
                    fx.comment(mergequeue.record("dequeued", sha=SHA, reason="checks failed"), user=fx.OWNER, at=fx.ago(minutes=5), id=2)]
                with queued():
                    result = plan(self.gh)
                self.assertEqual(actions(result, "work"), [])
                (merge,) = actions(result, "merge")
                self.assertTrue(merge["queue"])

    def test_an_untrusted_reenqueue_does_not_erase_a_trusted_failure(self):
        self.approved()
        self.gh.comment_map[("app", 12)] = [
            fx.comment(mergequeue.record("enqueue", sha=SHA), at=fx.ago(minutes=40), id=1),
            fx.comment(mergequeue.record("dequeued", sha=SHA, reason="checks failed"), user=fx.OWNER, at=fx.ago(minutes=10), id=2),
            fx.comment(mergequeue.record("enqueue", sha=SHA), user="mallory", at=fx.ago(minutes=5), id=3)]
        with queued():
            (work,) = actions(plan(self.gh), "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))

    def test_a_configured_person_can_enqueue_and_dequeue(self):
        self.approved()
        self.gh.comment_map[("app", 12)] = [
            fx.comment(mergequeue.record("enqueue", sha=SHA, by="gate"), user=fx.OWNER.upper(), at=fx.ago(minutes=40), id=1),
            fx.comment(mergequeue.record("dequeued", sha=SHA, reason="checks failed"), user=fx.OWNER, at=fx.ago(minutes=5), id=2)]
        with queued():
            (work,) = actions(plan(self.gh), "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))

    def test_a_record_for_an_older_commit_does_not_count(self):
        self.approved()
        self.gh.comment_map[("app", 12)] = [fx.comment(mergequeue.record("dequeued", sha=SHA2, reason="its head moved"), user=fx.OWNER)]
        with queued():
            (merge,) = actions(plan(self.gh), "merge")
        self.assertTrue(merge["queue"])


class MergedLine(unittest.TestCase):
    def test_a_merge_by_the_queue_is_the_ticks_with_its_approval(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.run_ledger(fx.started("app", 7, at=fx.ago(days=1)), fx.comment(markers.merged_marker("app", 3, 30, SHA2, fx.TICK_RUN, "tick"), user=ACTIONS_BOT,
                                                                           at=fx.ago(days=1)))
        merged = dict(fx.pull(12, 7), state="closed", merged_at=fx.ago(hours=3), merge_commit_sha=SHA2,
                      labels=[{"name": "agent"}, {"name": "merge-queue"}])
        gh.closed_pull_map = {"app": [merged]}
        gh.comment_map[("app", 12)] = [fx.comment(mergequeue.enqueue_comment(SHA, 7, 12, "t (#12)", "m", 4242))]
        (line,) = actions(plan(gh), "merged_line")
        self.assertEqual((line["pr"], line["by"], line["work"]), (12, "tick", 4242))
        control = FakeGitHub()
        actor = act.Actor(fx.cfg(), FakeGitHub(), control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [line]})
        (entry,) = markers.merged_entries([fx.comment(c[3], user=ACTIONS_BOT) for c in control.did("comment")], ACTIONS_BOT)
        self.assertEqual((entry["pr"], entry["by"], entry["work"]), (12, "tick", 4242))
        # GitHub's comment author, not copied marker content, decides who can cancel the enqueue.
        enqueue = gh.comment_map[("app", 12)][0]
        for author, tick in (("mallory", True), (fx.OWNER, False)):
            with self.subTest(dequeue_author=author):
                gh.comment_map[("app", 12)] = [enqueue, fx.comment(
                    mergequeue.record("dequeued", sha=SHA, reason="checks failed"), user=author, at=fx.ago(minutes=1), id=2)]
                (line,) = actions(plan(gh), "merged_line")
                self.assertEqual(line.get("by") == "tick", tick)
        # Queued by someone else (the coordinator's gate): a person's merge, as before.
        gh.comment_map[("app", 12)] = [fx.comment(mergequeue.record("enqueue", sha=SHA, by="gate"), user=fx.OWNER)]
        (line,) = actions(plan(gh), "merged_line")
        self.assertNotEqual(line.get("by"), "tick")


class Projects(unittest.TestCase):
    def load(self, extra: str):
        text = ("projects:\n  app:\n    status: paused\n    about: \"An app for testing.\"\n    visibility: private\n" + extra)
        with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as f:
            f.write(text)
        try:
            return projects.load(f.name)
        finally:
            os.unlink(f.name)

    def test_merge_queue_is_a_strict_true_or_false(self):
        self.assertTrue(self.load("    merge_queue: true\n").get("app").merge_queue)
        self.assertFalse(self.load("").get("app").merge_queue)
        with self.assertRaises(projects.ProjectsError):
            self.load("    merge_queue: \"yes\"\n")

    def test_this_businesss_projects_say_it_strictly_if_at_all(self):
        """Any business's projects.yml, if it has one, loads with `merge_queue`
        a strict true or false. Which repositories the queue serves is that
        business's own choice: agents' is in tests/test_this_business.py."""
        registry = projects.load()
        if registry is None:
            self.skipTest("no projects.yml here")
        self.assertTrue(all(isinstance(p.merge_queue, bool) for p in registry.projects))

if __name__ == "__main__":
    unittest.main()
