"""The records a measurement of the loop needs: merged lines (by
the tick and by a person), the pull request on the contract line, what each
run consumed, what waited at each tick, and who labelled a start and when."""

import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, EPOCH, NOW, OWNER, SHA, SHA2, FakeGitHub

import act
import work
from agentlib import claude_cli, markers, planner, usage

TASK = "f" * 32


def comment(body, at=None):
    return {"body": body, "user": {"login": ACTIONS_BOT}, "created_at": at or markers.iso(NOW)}


class Lines(unittest.TestCase):
    def test_merged_lines_read_back_and_older_readers_skip_them(self):
        line = markers.merged_marker("app", 7, 12, SHA, fx.TICK_RUN, "tick", 4242)
        (entry,) = markers.merged_entries([comment(line + "\nnote")], ACTIONS_BOT)
        self.assertEqual((entry["repo"], entry["issue"], entry["pr"], entry["sha"], entry["run"], entry["by"], entry["work"]),
                         ("app", 7, 12, SHA, fx.TICK_RUN, "tick", 4242))
        self.assertEqual([e["kind"] for e in markers.run_entries([comment(line)], ACTIONS_BOT)], ["merged"])
        item = markers.WorkItem(markers.run_entries([comment(line)], ACTIONS_BOT))
        self.assertEqual((len(item.starts), item.refunds), (0, 0), "a merged line is no start and no refund")
        self.assertIn(" by=person ", markers.merged_marker("app", 7, 12, SHA, 1, "person") + " ")
        for bad in (("app", 7, 12, "x" * 40, 1, "tick"), ("../x", 7, 12, SHA, 1, "tick"), ("app", 7, 12, SHA, 1, "a b")):
            with self.assertRaises(ValueError):
                markers.merged_marker(*bad)
        self.assertEqual(markers.merged_entries([dict(comment(line), user={"login": "mallory"})], ACTIONS_BOT), [])

    def test_the_contract_line_names_its_pull_request_and_still_reads(self):
        line = markers.contract_marker("original", "app", 7, TASK, 4242, pr=12) + "\nThe contract."
        self.assertIn(" pr=12 -->", line)
        (entry,) = markers.contracts([comment(line)], ACTIONS_BOT)
        self.assertEqual((entry["repo"], entry["issue"], entry["task"]), ("app", 7, TASK))
        self.assertEqual(len(markers.contracts([comment(markers.contract_marker("original", "app", 7, TASK, 4242) + "\nOld.")], ACTIONS_BOT)), 1)

    def test_a_start_line_says_who_labelled_it_and_when(self):
        line = markers.run_marker("start", "app", 7, EPOCH, "new", 1, TASK, run=fx.TICK_RUN, labelled_by=OWNER, label_at=NOW - timedelta(hours=1))
        self.assertIn(f" labeller={OWNER} labelled={markers.epoch_of(NOW - timedelta(hours=1))} -->", line)
        (entry,) = markers.run_entries([comment(line)], ACTIONS_BOT)
        self.assertEqual((entry["kind"], entry["task"], entry["account"]), ("start", TASK, 1), "the fields the planner counts are as before")
        self.assertNotIn("labeller", markers.run_marker("start", "app", 7, EPOCH, "new", 1, TASK, labelled_by="a b"))

    def test_what_a_run_consumed_sums_per_issue(self):
        tokens = work.run_tokens({"input_tokens": 120, "output_tokens": 4000, "cache_read_input_tokens": 900000, "cache_creation_input_tokens": 5000})
        self.assertEqual(tokens, {"input": 120, "output": 4000, "cache_read": 900000, "cache_write": 5000})
        self.assertEqual(work.run_tokens({"input_tokens": 10, "cached_input_tokens": 3, "reasoning_output_tokens": 2}), {"input": 10, "cache_read": 3, "reasoning": 2},
                         "Codex's names")
        self.assertEqual(work.run_tokens({"input_tokens": 10.0, "cache_write_tokens": 4, "reasoning_tokens": 1}), {"input": 10, "cache_write": 4, "reasoning": 1},
                         "OpenCode's names")
        for bad in (None, "x", {"input_tokens": -1}, {"input_tokens": True}, {"input_tokens": 1.5}, {"input_tokens": 10 ** 13}, {}):
            self.assertIsNone(work.run_tokens(bad), bad)
        line = markers.spent_line(2, 601, "app", 7, tokens, {"five_hour": (0.41, 0.47), "seven_day": (0.2, 0.21)})
        self.assertEqual(line, "account 2 spent run=601 repo=app issue=7 input=120 output=4000 cache_read=900000 cache_write=5000 "
                               "five_hour=0.4100-0.4700 seven_day=0.2000-0.2100")
        usage_line = markers.usage_line(2, {"window": "seven_day", "utilization": 0.21, "resets_at": NOW + timedelta(days=2)}, 601)
        both = [comment(usage_line + "\n" + line), comment(markers.spent_line(2, 602, "app", 7, {"input": 5, "output": 6}, {}))]
        spent = markers.spent_entries(both, ACTIONS_BOT)
        self.assertEqual(sum(e["tokens"].get("output", 0) for e in spent if (e["repo"], e["issue"]) == ("app", 7)), 4006)
        self.assertEqual(spent[0]["windows"], {"five_hour": (0.41, 0.47), "seven_day": (0.2, 0.21)})
        self.assertEqual(len(markers.usage_reports(both, ACTIONS_BOT, NOW)), 1, "the strict usage reader reads its own line as before")

    def test_the_windows_as_a_run_began(self):
        def event(used):
            return {"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": used, "resetsAt": int((NOW + timedelta(hours=2)).timestamp()),
                                                                    "status": "allowed"}}
        messages = [event(0.41), {"type": "assistant"}, event(0.47), {"type": "result", "subtype": "success", "num_turns": 3, "result": "ok",
                                                                         "usage": {"input_tokens": 7, "output_tokens": 8}}]
        self.assertEqual(usage.every_window(usage.first_info(messages), NOW)[0]["utilization"], 0.41)
        self.assertEqual(usage.every_window(usage.latest_info(messages), NOW)[0]["utilization"], 0.47)
        self.assertEqual(claude_cli._last_result(messages).get("usage"), {"input_tokens": 7, "output_tokens": 8})

    def test_the_waits_of_a_tick_are_kinds_never_words(self):
        text = markers.waits_comment(fx.TICK_RUN, NOW, [{"repo": "app", "number": 7, "kind": "size", "why": "the size check is reading it"},
                                                        {"repo": "app", "number": None, "kind": "queued", "why": "x"},
                                                        {"repo": "../x", "number": 1, "kind": "size"}, {"repo": "app", "number": 8, "kind": "<b>"}])
        self.assertEqual(text, f"<!-- agent-waits run={fx.TICK_RUN} at={markers.epoch_of(NOW)} count=2 -->\napp#7 size\napp#- queued")


    def test_each_wait_names_its_rule_and_each_move_who_made_it(self):
        """ticket 606: a Waits row says which of the planner's rules holds it;
        what moved since the tick before says who moved it."""
        before = markers.waits_entries([comment(markers.waits_comment(1, NOW - timedelta(minutes=10), [
            {"repo": "app", "number": 7, "kind": "stuck", "rule": "fix_or_stuck"}, {"repo": "app", "number": 8, "kind": "blocked", "rule": "work_step"},
            {"repo": "app", "number": 9, "kind": "queued", "rule": "start_new_work"}, {"repo": "app", "number": 10, "kind": "parked", "rule": "parked"},
            {"repo": "app", "number": 11, "kind": "review", "rule": "review_or_wait"}, {"repo": "app", "number": None, "kind": "paused"}]))], ACTIONS_BOT)[-1]
        self.assertEqual(before["rows"][0], {"item": "app#7", "kind": "stuck", "rule": "fix_or_stuck"})
        waiting = [{"repo": "app", "number": 8, "kind": "queued", "rule": "start_new_work"}, {"repo": "app", "number": 11, "kind": "review"},
                   {"repo": "app", "number": None, "kind": "paused"}]
        actions = [{"type": "unstick", "repo": "app", "issue": 7}, {"type": "work", "repo": "app", "label_number": 9},
                   {"type": "unpark", "repo": "app", "issue": 10}, {"type": "note", "repo": "app", "issue": 7}]
        moved = markers.waits_moves(before, waiting, actions)
        self.assertEqual({(m["number"], m["from"], m["by"]) for m in moved},
                         {(7, "stuck", "lead"), (8, "blocked", "person"), (9, "queued", "tick"), (10, "parked", "ghost")},
                         "an unchanged wait and a whole repository's are no move")
        text = markers.waits_comment(2, NOW, waiting, moved)
        self.assertIn("\napp#8 queued rule=start_new_work", text)
        self.assertIn("\napp#8 moved by=person from=blocked", text)
        self.assertIn("count=3 -->", text, "the count is of waits, not moves")
        (entry,) = markers.waits_entries([comment(text)], ACTIONS_BOT)
        self.assertEqual(entry["kinds"], {"queued": 1, "review": 1, "paused": 1})
        self.assertEqual(len(entry["moves"]), 4)
        days = markers.hand_moves([entry])
        self.assertEqual(days[NOW.strftime("%Y-%m-%d")], {"moved": 4, "by_hand": 1, "by": {"lead": 1, "person": 1, "tick": 1, "ghost": 1}})
        self.assertEqual(markers.waits_moves(None, waiting, actions), [], "no line before: nothing is said to have moved")

    def test_the_planner_names_the_rule_of_each_wait(self):
        p = planner._Planner.__new__(planner._Planner)
        p.cfg, p.waiting, p.trial_waiting = fx.cfg(), [], []

        def held_back():
            p.wait("app", 7, "queued", "behind the others")

        held_back()
        self.assertEqual(p.waiting[0]["rule"], "held_back")

    def test_the_retro_prints_moves_by_hand(self):
        from agentlib import retro
        numbers = retro.compute([], [], {}, ACTIONS_BOT, NOW, hand_moves={NOW.strftime("%Y-%m-%d"): {"moved": 9, "by_hand": 2, "by": {"person": 2, "tick": 7}}})
        self.assertIn(f"| Moved by hand, {NOW.strftime('%Y-%m-%d')} | 2 of 9 (tick 7) |", retro.render(numbers))


class InTheTick(unittest.TestCase):
    def setUp(self):
        self.write, self.control = FakeGitHub(), FakeGitHub()
        self.actor = act.Actor(fx.cfg(), self.write, self.control, "main")

    def lines(self):
        return [entry[3] for entry in self.control.did("comment")]

    def test_a_merge_by_the_tick_writes_its_line(self):
        self.write.pulls[("app", 12)] = fx.pull(12, 7)
        self.control.add_repo(fx.CONTROL)
        fx.register(4242, "work.yml", "work app#7 new a1")
        self.control.state_issue("Reviews", 4, [fx.ledger("app", 7, SHA, "approve", "low", run=4242)])
        # The Reviews ledger is read by the month of the tick's clock: the test's (NOW, the ledger's month), never the real one.
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}), mock.patch.object(act.runtime, "now", lambda: NOW):
            self.actor.run({"actions": [{"type": "merge", "repo": "app", "pr": 12, "issue": 7, "sha": SHA, "method": "squash", "branch": "agent/issue-7",
                                         "title": "t", "why": "green", "approved_run": 4242}]})
        (entry,) = markers.merged_entries([comment(body) for body in self.lines()], ACTIONS_BOT)
        self.assertEqual((entry["pr"], entry["sha"], entry["by"], entry["work"], entry["run"]), (12, SHA, "tick", 4242, fx.TICK_RUN))

    def test_the_waits_line_says_what_moved_since_the_tick_before(self):
        earlier = markers.waits_comment(1, NOW - timedelta(minutes=10), [{"repo": "app", "number": 7, "kind": "blocked", "rule": "work_step"}])
        self.control.state_issue("Waits", 30, [comment(earlier, at=fx.ago(minutes=10))])
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}), mock.patch.object(act.runtime, "now", lambda: NOW):
            self.actor.run({"actions": [], "waiting": [{"repo": "app", "number": 7, "kind": "queued", "why": "w", "rule": "start_new_work"}]})
        line = self.lines()[-1]
        self.assertIn("app#7 queued rule=start_new_work", line)
        self.assertIn("app#7 moved by=person from=blocked", line)

    def test_a_merge_by_a_person_is_found_and_written_once(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.run_ledger(fx.started("app", 7, at=fx.ago(days=1)), comment(markers.merged_marker("app", 3, 30, SHA2, fx.TICK_RUN, "tick"), at=fx.ago(days=1)))
        merged = dict(fx.pull(12, 7), state="closed", merged_at=fx.ago(hours=3), merge_commit_sha=SHA)
        gh.closed_pull_map = {"app": [merged, dict(fx.pull(13, 8), state="closed", merged_at=fx.ago(days=3), merge_commit_sha=SHA),
                                      dict(fx.pull(14, 9, user="alice"), state="closed", merged_at=fx.ago(hours=1), merge_commit_sha=SHA),
                                      dict(fx.pull(30, 3), state="closed", merged_at=fx.ago(hours=2), merge_commit_sha=SHA2)]}
        p = planner.build_plan(fx.cfg(), gh, NOW, 2)
        (line,) = [a for a in p["actions"] if a["type"] == "merged_line"]
        self.assertEqual((line["repo"], line["pr"], line["issue"], line["sha"]), ("app", 12, 7, SHA))
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            self.actor.run({"actions": [line]})
        (entry,) = markers.merged_entries([comment(body) for body in self.lines()], ACTIONS_BOT)
        self.assertEqual((entry["pr"], entry["by"]), (12, "person"))
        # Before the tick writes merged lines itself, nothing is taken for a person's.
        gh.run_ledger(fx.started("app", 7, at=fx.ago(days=1)))
        self.assertEqual([a for a in planner.build_plan(fx.cfg(), gh, NOW, 2)["actions"] if a["type"] == "merged_line"], [])

    def test_every_tick_writes_what_waited(self):
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            self.actor.run({"actions": [], "waiting": [{"repo": "app", "number": 7, "kind": "size", "why": "reading it"}]})
        (body,) = self.lines()
        self.assertTrue(body.startswith(f"<!-- agent-waits run={fx.TICK_RUN} "))
        self.assertIn("\napp#7 size", body)
        self.assertNotIn("reading it", body)
        self.assertEqual(self.control.did("create_issue")[0][2].split(" ")[0], "Waits")


if __name__ == "__main__":
    unittest.main()


import test_rounds  # noqa: E402  (the replay of a work run, job by job)


class SpentInAWorkRun(test_rounds.Replay):
    """A work run's finish job writes what the run consumed, beside its usage line."""

    CASE = "acme-site-3136"

    def author(self, binary, prompt_text, **kwargs):
        result = super().author(binary, prompt_text, **kwargs)
        resets = int((NOW + timedelta(hours=3)).timestamp())
        window = lambda used: {"window": "five_hour", "utilization": used, "resets_at": resets, "status": "allowed"}  # noqa: E731
        return {**result, "tokens": {"input_tokens": 120, "output_tokens": 4000, "cache_read_input_tokens": 900000}, "usage_before": [window(0.41)],
                "usage": window(0.47), "usage_windows": [window(0.47)]}

    def test_the_spent_line(self):
        self.replay()
        bodies = [c["body"] for (name, _n), cs in self.control.comment_map.items() if name == test_rounds.CONTROL for c in cs]
        spent = markers.spent_entries([comment(b) for b in bodies], ACTIONS_BOT)
        self.assertEqual([(e["run"], e["repo"], e["issue"]) for e in spent], [(601, "app", 7), (602, "app", 7)])
        self.assertEqual(spent[0]["tokens"], {"input": 120, "output": 4000, "cache_read": 900000})
        self.assertEqual(spent[0]["windows"], {"five_hour": (0.41, 0.47)})
