"""Nothing a ghost worked on is left without a next step for two hours
(ticket 1234; agentlib/stall.py, agentlib/stallplan.py, act.py `stall`).
The owner, 2 Dec 2026: "make sure that all of the work that is worked on gets
completed and implemented and fully done." That night ghost pull requests sat
green and unmerged while GitHub had not worked out their mergeability,
conflicting with no rebase (control#1057 waited on checks a conflicting pull
request never gets), and with no checks at all.

Each shape gets its step; a third failed try of the same step on the same
head goes to the coordinator's lane with the reason; progress resets the
clock; a pull request a person holds is left alone; and the tick's report
lists any stalled work with no step queued."""

import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, SHA, SHA2, FakeGitHub

from agentlib import planner, policy as policies, stall

import test_unstick as tu

STALL = tu.LADDER


def stall_line(step, at, shape=None, try_=1, sha=SHA, pr=12, issue=7, repo="app"):
    """A Stalls ledger line as the tick writes it."""
    shape = shape or {"rerun": "no_checks", "reread": "unknown_merge", "fix": "conflict", "lane": "no_checks"}[step]
    return fx.comment(stall.comment((repo, issue), pr, sha, shape, step, try_, fx.TICK_RUN, "no progress for 3.0 h"), user=ACTIONS_BOT, at=at)


def kinds(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


class Stalled(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7, labeled_at=fx.ago(hours=5))
        self.cfg = fx.cfg()

    def plan(self, extra=STALL, cfg=None):
        policy = tu.pol(extra)
        return planner.build_plan(cfg or self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": [], "policy": policy, "autostart": True})

    def pull(self, checks=None, hours=3, **kwargs):
        made = self.gh.add_pull("app", 12, 7, created=fx.ago(hours=hours), **kwargs)
        # Its issue sees it open (it is the one that waits, not a new start).
        self.gh.branch_pulls[("app", "agent/issue-7")] = [made]
        if checks is not None:
            self.gh.checks[("app", made["head"]["sha"])] = checks
        return made

    def approved(self, at=None, base=fx.TIP):
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "approve", "low", at=at or fx.ago(hours=3), base=base)])

    def main_has_checks(self):
        self.gh.checks[("app", "main")] = [fx.check()]

    def stalls(self, *lines):
        self.gh.state_issue("Stalls", 90, lines)

    # -- each shape gets its step ------------------------------------------
    def test_conflicting_with_no_checks_is_rebased_at_once(self):
        """control#1057: a conflicting pull request gets no checks, so it waited on "no checks" for hours."""
        self.main_has_checks()
        self.pull(mergeable=False, hours=1)
        (work,) = kinds(self.plan(), "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "conflict"))

    def test_conflicting_with_checks_that_never_finish_is_rebased(self):
        self.pull(checks=[fx.check(status="queued", conclusion=None)], mergeable=False)
        p = self.plan()
        (work,) = kinds(p, "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "conflict"))
        (line,) = kinds(p, "stall")
        self.assertEqual((line["shape"], line["step"], line["try_"], line["sha"]), ("conflict", "fix", 1, SHA))

    def test_approved_but_stale_is_reviewed_again(self):
        self.pull(checks=[fx.check()])
        self.approved(base="0" * 40)
        p = self.plan()
        self.assertEqual(len(kinds(p, "review")), 1)
        (row,) = p["stalled"]["rows"]
        self.assertEqual((row["card"], row["pr"], row["by"]), ("app#7", 12, "a step queued this tick"))

    def test_red_checks_get_a_fix_run(self):
        self.pull(checks=[fx.check(conclusion="failure")])
        (work,) = kinds(self.plan(), "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))

    def test_too_large_goes_to_the_size_checks_split(self):
        import test_sizecheck as ts
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 12, labels=(self.cfg.label("ready"), self.cfg.label("stuck")), labeled_at=fx.ago(hours=5))
        self.gh.comment_map[("app", 12)] = [fx.comment(tu.TooLarge.RECORD, user=fx.BOT, at=fx.ago(hours=3))]
        self.gh.run_ledger(fx.started("app", 12, epoch="20261127T150000Z", at=fx.ago(hours=4)))
        p = self.plan(STALL + ts.SPLIT.format(per_tick=2, per_day=6))
        self.assertEqual([e["kind"] for e in p["size_queue"]], ["large"])
        (row,) = p["stalled"]["rows"]
        self.assertEqual((row["card"], row["by"]), ("app#12", "the size check is cutting it"))

    def test_no_checks_at_all_are_started_again_as_the_doctor_does(self):
        self.main_has_checks()
        self.pull()
        p = self.plan()
        (line,) = kinds(p, "stall")
        self.assertEqual((line["shape"], line["step"], line["try_"], line["pr"]), ("no_checks", "rerun", 1, 12))
        self.assertIn("app", p["write_repos"], "starting the checks again writes with the App")
        self.assertEqual(kinds(p, "stuck"), [], "before the ladder's no-checks stop")

    def test_mergeability_unknown_is_read_again(self):
        self.pull(checks=[fx.check()], mergeable=None)
        self.approved()
        with mock.patch("time.sleep"):
            p = self.plan()
        (line,) = kinds(p, "stall")
        self.assertEqual((line["shape"], line["step"]), ("unknown_merge", "reread"))
        self.assertEqual(kinds(p, "merge"), [])

    def test_mergeability_worked_out_on_the_read_again_merges(self):
        self.pull(checks=[fx.check()], mergeable=None)
        self.approved()
        reads = []
        real = self.gh.pull

        def pull(owner, name, number):
            reads.append(number)
            return dict(real(owner, name, number), mergeable=None if len(reads) == 1 else True)

        with mock.patch.object(self.gh, "pull", pull), mock.patch("time.sleep"):
            p = self.plan()
        self.assertEqual(len(kinds(p, "merge")), 1)

    def test_approved_and_green_waiting_for_a_persons_merge_goes_to_the_coordinators_lane(self):
        """A gated engine path: a person merges it (the coordinator's gate), so the coordinator is told."""
        self.pull(checks=[fx.check()], labels=("agent", "agent-gated-path"))
        self.approved()
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "BROMI")):
            p = self.plan()
        (line,) = kinds(p, "stall")
        self.assertEqual((line["repo"], line["shape"], line["step"]), ("app", "gate", "lane"))
        (item,) = kinds(p, "file_tracker_item")
        self.assertTrue(item["item"]["key"].startswith("stall/app/7/12/"))
        self.assertEqual(kinds(p, "for_builder"), [], "done work: it stays where it is, the coordinator merges it")
        self.assertEqual(kinds(p, "merge"), [])
        # Once per head: the next tick finds its line and files nothing more.
        self.stalls(stall_line("lane", fx.ago(minutes=5), shape="gate", try_=0))
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "BROMI")):
            p = self.plan()
        self.assertEqual((kinds(p, "stall"), kinds(p, "file_tracker_item")), ([], []))
        (row,) = p["stalled"]["rows"]
        self.assertEqual(row["by"], "the coordinator's lane")

    def lane(self, **kwargs):
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "BROMI")):
            return self.plan(**kwargs)

    def test_it_is_on_the_lane_the_moment_it_is_ready_with_one_thing_to_do(self):
        """2026-12-16: five approved changes waited for a person, and the items filed for such ones had no lane, so no list showed them."""
        self.pull(checks=[fx.check()], hours=0.1, labels=("agent", "agent-gated-path"))["title"] = "Broker: one thing"
        self.approved(at=fx.ago(minutes=4))
        p = self.lane()
        (item,) = kinds(p, "file_tracker_item")
        self.assertEqual(item["item"]["title"], "Merge it: Broker: one thing")
        self.assertIn("for:coordinator", item["item"]["labels"])
        self.assertIn("If accepted: merge it. https://github.com/", item["item"]["text"])
        self.assertEqual(p["stalled"]["count"], 0, "nothing stalled: it has just become ready")

    def test_one_whose_approval_stands_while_the_base_moves_is_on_the_lane_too(self):
        """The one rule for that is `approved_unchanged` (tests/test_approved_unchanged.py): the same change, line for line."""
        for checked in (SHA, SHA2):                 # approved at this head, or at the one before a rebase
            self.setUp()
            self.pull(checks=[fx.check()], labels=("agent", "agent-gated-path"))
            self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, checked, "approve", "low", at=fx.ago(hours=3), base="e" * 40)])
            with mock.patch.object(planner._Planner, "approved_unchanged", return_value="it changes a gated engine path: a person merges it"):
                p = self.lane()
            self.assertEqual((kinds(p, "review"), kinds(p, "merge")), ([], []))
            (item,) = kinds(p, "file_tracker_item")
            self.assertTrue(item["item"]["title"].startswith("Merge it: "), checked)

    def test_a_change_the_system_merges_is_never_on_the_lane(self):
        self.pull(checks=[fx.check()])
        self.approved(base="e" * 40)
        p = self.lane()
        self.assertEqual((len(kinds(p, "review")), kinds(p, "merge"), kinds(p, "file_tracker_item")), (1, [], []))

    def test_the_lanes_item_closes_with_its_pull_request(self):
        row = {"id": "00000000-0000-4000-8000-000000000001", "project_id": "00000000-0000-4000-8000-000000000002", "key": stall.item_key("app", 7, 12, SHA)}
        self.assertEqual(stall.item_of(row["key"]), ("app", 7, 12, SHA[:12]))
        self.assertIsNone(stall.item_of("stall/owner-ask/2026-12-16"))
        pull = self.pull(checks=[fx.check()])
        p = planner._Planner.__new__(planner._Planner)
        p.gh, p.cfg, p.pull_facts, p.open_issues, p.stall_item_reads = self.gh, self.cfg, {}, {"app": {}}, 0
        over = lambda: p.stall_item_over(row, "https://github.com", "", "group:completed")  # noqa: E731
        self.assertIsNone(over(), "open at that head: it waits")
        for change, state, words in (({"state": "closed", "merged_at": fx.ago(minutes=1)}, "group:completed", "Merged"),
                                     ({"merged_at": None}, "group:cancelled", "closed without a merge"),
                                     ({"state": "open", "head": {**pull["head"], "sha": SHA2}}, "group:cancelled", "new commits")):
            pull.update(change)
            found = over()
            self.assertEqual(found["state"], state)
            self.assertIn(words, found["text"])
        self.assertIsNone([over() for _ in range(5)][-1], "a few reads a tick, the rest next time")

    def test_a_notice_ends_once_its_work_moves_and_the_same_head_stands(self):
        """2026-12-23: eleven "its checks never finished" notices were open, and every ticket was somewhere the system moves it."""
        key = stall.item_key("app", 7, 12, SHA)
        row = {"id": "00000000-0000-4000-8000-000000000001", "project_id": "00000000-0000-4000-8000-000000000002", "key": key, "name": "Builder: Keep the last line"}
        p = planner._Planner.__new__(planner._Planner)
        self.pull(checks=[fx.check()])

        def over(checks="pending", name=row["name"], labels=("agent-ready",), **held):
            p.gh, p.cfg, p.stall_item_reads, p._links = self.gh, self.cfg, 0, mock.Mock(of=lambda *a: [])
            p.open_issues = {"app": {7: {"number": 7, "labels": [{"name": n} for n in labels]}}}
            p.pull_facts = {("app", 12): {"issue": 7, "head": SHA, "sha": SHA, "checks": checks}}
            p.active_work, p.needs_file_holds, p.stuck_pulls = held.get("work", {}), held.get("file", {}), held.get("stuck", {})
            found = p.stall_item_over(dict(row, name=name), "https://github.com", "", "group:completed")
            return found and (found["state"], found["text"])
        self.assertIsNone(over(), "its checks still run: it waits")
        for held, words in (({"checks": "success"}, "its checks finished since"), ({"checks": "failure"}, "its checks finished since"),
                            ({"work": {("app", 7): 1}}, "a ghost's run works on it"), ({"file": {("app", 7): {}}}, "waits for a file to be opened"),
                            ({"stuck": {("app", 7): 12}}, "the lead's list of stopped work")):
            state, text = over(**held)
            self.assertEqual(state, "group:cancelled")
            self.assertIn(words, text)
        self.assertIsNone(over("success", name="Merge it: Keep the last line"), "a merge that waits for a person stays")
        self.assertIsNone(over("success", labels=("agent-builder",)), "off the ghosts' queue: nothing else moves it")

    # -- the third failure lanes it with the reason -------------------------
    def test_a_third_failed_try_goes_to_the_coordinators_lane_with_the_reason_and_the_tries(self):
        self.main_has_checks()
        # Under the ladder's no-checks stop (4 h after the push): the stall pass's turn.
        self.pull(hours=3.5)
        self.stalls(stall_line("rerun", fx.ago(hours=7)), stall_line("rerun", fx.ago(hours=5), try_=2), stall_line("rerun", fx.ago(hours=3), try_=3))
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "BROMI")):
            p = self.plan()
        (line,) = kinds(p, "stall")
        self.assertEqual((line["step"], line["try_"]), ("lane", 3))
        (item,) = kinds(p, "file_tracker_item")
        text = item["item"]["text"]
        self.assertIn("3 tries of its checks started again on the same head", text)
        self.assertIn("no checks ran on its head", text)
        self.assertEqual(text.count("- try "), 3)
        (builder,) = kinds(p, "for_builder")
        self.assertEqual((builder["repo"], builder["number"]), ("app", 7))
        self.assertIn("off the ghosts' queue", builder["comment"])
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "BROMI")), \
                mock.patch.object(planner._Planner, "builder_item", return_value="builder/app/7"):
            p = self.plan()
        self.assertEqual(kinds(p, "file_tracker_item"), [], "its ticket has a hand-off item open already: one item a ticket")
        self.assertEqual([len(kinds(p, kind)) for kind in ("stall", "for_builder")], [1, 1])

    def test_a_new_head_starts_the_count_again(self):
        self.main_has_checks()
        self.pull(hours=3.5, sha=SHA2)
        self.stalls(*[stall_line("rerun", fx.ago(hours=7 - 2 * n), try_=n + 1) for n in range(3)])
        (line,) = kinds(self.plan(), "stall")
        self.assertEqual((line["step"], line["try_"], line["sha"]), ("rerun", 1, SHA2))

    def test_a_laned_pull_request_rests_with_the_builder(self):
        self.gh.items["app"][0]["labels"] = [{"name": "agent-builder"}]
        self.main_has_checks()
        self.pull(hours=9)
        p = self.plan()
        self.assertEqual(p["actions"], [])
        self.assertEqual([w["kind"] for w in p["waiting"] if w["number"] == 12], ["for-builder"])

    # -- progress resets the clock -----------------------------------------
    def test_progress_resets_the_clock(self):
        self.main_has_checks()
        progress = {
            "a push or a label on it": lambda: self.gh.pulls[("app", 12)].update(updated_at=fx.ago(minutes=40)),
            "a review verdict": lambda: self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "unavailable", "unknown", error="engine",
                                                                                     at=fx.ago(minutes=40))]),
            "a run's line": lambda: self.gh.run_ledger(fx.started("app", 7, epoch="20261127T150000Z", mode="fix", at=fx.ago(minutes=40))),
            "a CI run finishing": lambda: self.gh.sha_runs.__setitem__(("app", SHA), [{"name": "CI", "path": ".github/workflows/ci.yml", "status": "completed",
                                                                                     "conclusion": "failure", "updated_at": fx.ago(minutes=40)}]),
        }
        for what, made in progress.items():
            self.gh = FakeGitHub()
            self.gh.add_repo("app")
            self.gh.add_issue("app", 7, labeled_at=fx.ago(hours=5))
            self.main_has_checks()
            self.pull()
            made()
            p = self.plan()
            self.assertEqual(kinds(p, "stall"), [], what)
            self.assertEqual(p["stalled"]["count"], 0, what)

    def test_a_try_waits_an_hour_for_its_outcome(self):
        self.main_has_checks()
        self.pull(hours=3)
        self.stalls(stall_line("rerun", fx.ago(minutes=20)))
        p = self.plan()
        self.assertEqual(kinds(p, "stall"), [])
        (row,) = p["stalled"]["rows"]
        self.assertEqual(row["by"], "its last try (its checks started again) waits for its outcome")
        self.assertEqual(p["stalled"]["none"], [])

    # -- a pull request a person holds is left alone ------------------------
    def test_a_draft_is_left_alone(self):
        self.main_has_checks()
        self.pull(draft=True)
        p = self.plan()
        self.assertEqual(kinds(p, "stall"), [])
        (row,) = p["stalled"]["rows"]
        self.assertEqual(row["by"], "held by a person: a draft")

    def test_one_a_person_labelled_stuck_is_left_alone(self):
        self.main_has_checks()
        self.pull(labels=("agent", "agent-stuck"))
        self.gh.events[("app", 12)] = [fx.labeled("agent-stuck", actor=fx.OWNER, at=fx.ago(hours=3))]
        p = self.plan(tu.UNSTICK)
        self.assertEqual((kinds(p, "stall"), kinds(p, "work"), kinds(p, "file_tracker_item")), ([], [], []))
        self.assertEqual(p["stalled"]["none"], [])

    # -- the tick's report -------------------------------------------------
    def test_the_report_lists_stalled_work_with_no_step_queued(self):
        """A worked ticket whose start label no one who counts put on: nothing moves it. Listed, and a warning."""
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 9, actor="mallory", labeled_at=fx.ago(hours=5))
        self.gh.run_ledger(fx.started("app", 9, epoch="20261127T150000Z", at=fx.ago(hours=4)))
        p = self.plan()
        (row,) = p["stalled"]["none"]
        self.assertEqual((row["card"], row["pr"], row["by"]), ("app#9", 0, ""))
        self.assertTrue(any("app#9: no progress for" in w for w in p["warnings"]))
        self.assertTrue(any(line.startswith("Stalled work (no progress for 2 h or more): 1, 1 with no next step queued") for line in p["groom_report"]))

    def test_the_report_says_none_when_nothing_stalled(self):
        self.pull(checks=[fx.check()], hours=1)
        p = self.plan()
        self.assertEqual(p["stalled"]["count"], 0)
        self.assertIn("Stalled work: none (no ghost pull request or worked ticket without progress for 2 h).", p["groom_report"])

    def test_off_with_the_unstick_block_or_its_stall_switch(self):
        self.main_has_checks()
        self.pull()
        self.assertIsNone(planner.build_plan(self.cfg, self.gh, NOW, 2, ())["stalled"])
        p = self.plan(STALL + "  stall: false\n")
        self.assertEqual((kinds(p, "stall"), p["stalled"]), ([], None))


class Settings(unittest.TestCase):
    def test_defaults_and_ranges(self):
        rules = tu.pol(STALL).unstick
        self.assertEqual((rules.stall, rules.stall_hours, rules.stall_tries), (True, 2, 3))
        rules = tu.pol(STALL + "  stall_hours: 4\n  stall_tries: 2\n").unstick
        self.assertEqual((rules.stall_hours, rules.stall_tries), (4, 2))
        with self.assertRaises(policies.PolicyError):
            tu.pol(STALL + "  stall_tries: 0\n")


class Ledger(unittest.TestCase):
    def test_a_line_reads_back_and_an_edited_one_does_not(self):
        text = stall.comment(("app", 7), 12, SHA, "no_checks", "rerun", 2, 1001, "no checks ran <script>")
        (line,) = stall.lines([{"user": {"login": ACTIONS_BOT}, "body": text, "created_at": fx.ago(hours=1)}], ACTIONS_BOT)
        self.assertEqual((line["card"], line["pr"], line["sha"], line["step"], line["try"], line["why"]), ("app#7", 12, SHA, "rerun", 2, "no checks ran script"))
        edited = {"user": {"login": ACTIONS_BOT}, "body": text, "created_at": fx.ago(hours=1), "updated_at": fx.ago(minutes=1)}
        self.assertEqual(stall.lines([edited], ACTIONS_BOT), [])
        self.assertEqual(stall.lines([{"user": {"login": "mallory"}, "body": text, "created_at": fx.ago(hours=1)}], ACTIONS_BOT), [])
        with self.assertRaises(ValueError):
            stall.comment(("app", 7), 12, "nothex", "no_checks", "rerun", 1, 1001, "")


class Acted(unittest.TestCase):
    def test_the_line_first_then_the_checks_started_again(self):
        import act
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.state_issue("Stalls", 90, [])
        actor = act.Actor(fx.cfg(), gh, gh, "main")
        a = {"type": "stall", "repo": "app", "number": 12, "issue": 7, "pr": 12, "sha": SHA, "shape": "no_checks", "step": "rerun", "try_": 1, "tries": 3,
             "why": "no progress for 3.0 h: no checks ran on its head; next: its checks started again (try 1 of 3)"}
        with mock.patch("schedule.retrigger", return_value="Closed and reopened it at once, so GitHub starts its checks (once for this commit).") as rerun:
            actor.stall(a)
        rerun.assert_called_once()
        self.assertEqual(rerun.call_args.args[2], {"repo": "app", "pull": 12, "sha": SHA})
        comments = [e for e in gh.log if e[0] == "comment"]
        self.assertEqual(comments[0][1], fx.CONTROL, "the ledger line comes first")
        (written,) = stall.lines([{"user": {"login": ACTIONS_BOT}, "body": comments[0][3], "created_at": fx.ago(minutes=1)}], ACTIONS_BOT)
        self.assertEqual((written["step"], written["try"], written["pr"]), ("rerun", 1, 12))
        self.assertEqual(comments[1][1:3], ("app", 12))
        self.assertIn("(try 1 of 3; after that, the coordinator's lane.)", comments[1][3])
        self.assertNotIn("once for this commit", comments[1][3])

    def test_cancelled_checks_started_again_are_said_so(self):
        import act
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.state_issue("Stalls", 90, [])
        with mock.patch("schedule.retrigger", return_value="Closed and reopened it at once (once for this commit)."):
            act.Actor(fx.cfg(), gh, gh, "main").stall({"type": "stall", "repo": "app", "number": 12, "issue": 7, "pr": 12, "sha": SHA, "shape": "cancelled", "step": "rerun",
                                                       "try_": 1, "tries": 1, "why": "its checks were cancelled (unit)"})
        note = [e for e in gh.log if e[0] == "comment"][1][3]
        self.assertIn("were cancelled, which says nothing about the change", note)

    def test_a_lane_line_writes_nothing_in_the_repository(self):
        import act
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.state_issue("Stalls", 90, [])
        actor = act.Actor(fx.cfg(), None, gh, "main")
        actor.stall({"type": "stall", "repo": "app", "number": 12, "issue": 7, "pr": 12, "sha": SHA, "shape": "gate", "step": "lane", "try_": 0,
                     "why": "waits for a person's merge"})
        self.assertEqual([e[1] for e in gh.log if e[0] == "comment"], [fx.CONTROL])


if __name__ == "__main__":
    unittest.main()


class AReviewWithNoReviewerAlive(unittest.TestCase):
    """A review wait with no reviewer run alive is not "queued or in progress"
    (another company's ticket read so for 3.4 h, 2026-12-09)."""

    def mover(self, why, active_review=()):
        from agentlib import planner
        plan = planner._Planner.__new__(planner._Planner)
        plan.stall_seen, plan.active_work, plan.active_review = {}, set(), set(active_review)
        return plan.stall_mover("app", 7, 12, set(), {("app", 12): {"kind": "review", "why": why}})

    def test_stuck_unless_a_retry_is_due_or_a_reviewer_runs(self):
        self.assertEqual(self.mover("the kept fix archive is no longer eligible; recover its review before starting another writer"),
                         "the review is stuck: no reviewer run alive (the kept fix archive is no longer eligible; recover its review before "
                         "starting another writer)")
        self.assertTrue(self.mover("completed work is preserved; waiting before retrying its unavailable reviewer (at 2026-12-09T03:21:00Z)")
                        .startswith("a review is queued or in progress: completed work is preserved"))
        self.assertEqual(self.mover("anything", active_review={("app", 12, "a" * 40)}), "a run is in progress")
