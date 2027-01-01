"""A run that published no pull request labels its ticket stuck itself
(scripts/work.py, "6. Labels"): its run record is the stop VECTOR moves on
(agentlib/unstickplan.py `run_stop`; ticket 3769: 94 tickets waited with no
mover in 48 hours on 2026-12-18).

Before: `stop_words` read only "Needs a person" comments, so such a ticket
had no class, waited `unstick.age_hours` with no mover and went to VECTOR as
`aged` with an older stop or none. After: its reason is the stop, a class the
lead has takes it, and the rest are `no_pr`, offered on the next tick. Each
case: the card before, what the tick offers, after."""

import re
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import envfit, friction, planner, unstick, unstickplan

import test_triage as tt

UNSTICK = """
unstick:
  enabled: true
  every_hours: 2
  per_tick: 2
  per_day: 5
  ladder: false
"""
TITLE = "Keep the parser's last line when a file has no newline"


def record(why: str, label: str = "agent-stuck", number: int = 12) -> str:
    """A run record as scripts/work.py writes it (step 7, "The run record", with step 6's `marked`): the shape of
    control#3384's of 2026-12-16T09:59:55Z and control#3449's of 2026-12-17, the run's own words kept, its numbers made up."""
    return (f"Agent run (new work) for #{number}: started 2026-11-27T13:00:00Z, took 30m 30s (limit 90 min), turns 45 (no turn limit: "
            f"Claude Code runs until it stops making progress, within the 90-minute limit), account 2, result: no pull request ({why}). "
            f"Labelled `{label}`: remove that label to let an agent try again. Its work is on the lab forge at `wip/issue-{number}/run-1.1` "
            "(ce2657ecc254, not reviewed yet): the next attempt starts from it and reads this run's handoff first. [Run](https://example.invalid/run)")


def pushed_record(number: int = 12) -> str:
    """The record of a run that opened its pull request: no label, nothing stopped (work.py's `result` for a pull request)."""
    return (f"Agent run (new work) for #{number}: started 2026-11-26T13:00:00Z, took 20m 10s (limit 90 min), turns 30 (no turn limit), "
            "account 1, result: pull request #40 (2 commit(s), 3 file(s), approved by the reviewer before the push).")


TOO_LARGE = "too large: split the task (1183 changed lines; the limit is 1000)"
NO_START = "the run stopped before the agent started (prepare job)"
OLD_STOP = ("The reviewer has reviewed this ticket 6 times over all its attempts, which is the cap (`max_reviews_per_ticket` in business.yml). "
            "To give it more reviews, a person writes one line.\n\nNeeds a person: do it by hand, or make the issue clearer.")
SAID = "The line this ticket corrects, docs/parser.md:27, is not on the default branch. Nothing to change."


class WorkWritesThisRecord(unittest.TestCase):
    def test_the_record_shape_is_the_one_work_py_writes(self):
        """The stand-in record above is held to the code that writes the real one: if work.py words it
        differently, this fails before the planner silently stops reading it."""
        source = (Path(__file__).resolve().parent.parent / "scripts" / "work.py").read_text()
        self.assertIn('marked = f" Labelled `{cfg.label(\'stuck\')}`: remove that label to let an agent try again."', source)
        self.assertIn('f"Agent run ({\'fix\' if fix else \'new work\'}) for #{inputs[\'issue\']}: started {started_iso}', source)
        self.assertIn('result: {result}.{marked}"', source)
        self.assertIn('f"no pull request ({why})"', source)
        self.assertIn('"The agent stopped without a pull request. Its reason:"', source, "the agent's own note, posted before the record")

    def test_its_reason_is_read_and_nothing_else_is(self):
        self.assertEqual(unstickplan.run_stop(record(TOO_LARGE), "agent-stuck"), f"Its run ended with no pull request ({TOO_LARGE}).")
        self.assertEqual(unstickplan.run_stop(record(NO_START), "agent-stuck"), f"Its run ended with no pull request ({NO_START}).")
        self.assertEqual(unstickplan.run_stop(record(NO_START, label="agent-blocked"), "agent-stuck"), "", "another label is another stop")
        self.assertEqual(unstickplan.run_stop("Quoting: " + record(NO_START), "agent-stuck"), "", "only a record, from its first word")
        self.assertEqual(unstickplan.run_stop(OLD_STOP, "agent-stuck"), "")
        self.assertEqual(unstickplan.run_stop(pushed_record(), "agent-stuck"), "", "a run that opened a pull request did not stop")
        self.assertTrue(unstickplan.RUN_RECORD.match(pushed_record()), "but it is a run's record: the run before ends there")

    def test_the_ledger_knows_the_class_so_a_move_on_it_is_recorded(self):
        self.assertIn("no_pr", unstick.CLASSES)
        self.assertIn("no_pr", unstick.LOOK_CLASSES, "as `aged`, which it was")
        self.assertIn("no_pr", friction.STOP_WORDS)
        self.assertIn("writer", unstick.allowed(0, True, "no_pr"), "a run that wrote nothing may go to the other writer")


class Offered(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.cfg = fx.cfg()
        early = mock.patch.object(unstick, "RESTARTS_COUNT_FROM", NOW - timedelta(days=30))
        early.start()
        self.addCleanup(early.stop)

    def stuck_by_its_run(self, why: str, older: str = "", user=fx.BOT):
        labels = (self.cfg.label("ready"), self.cfg.label("stuck"))
        self.gh.items.setdefault("app", []).append(dict(fx.issue(12, labels, user=self.cfg.bot_login, title=TITLE), body="The parser drops a file's last line."))
        comments = [fx.comment(older, user=fx.BOT, at=fx.ago(hours=30), id=1)] if older else []
        self.gh.comment_map[("app", 12)] = comments + [fx.comment(record(why), user=user, at=fx.ago(minutes=5), id=2)]

    def plan(self):
        policy = tt.policy(lead=True, extra=UNSTICK)
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": [], "policy": policy, "autostart": True})

    def test_a_run_that_published_nothing_goes_to_vector_on_the_next_tick_with_its_reason(self):
        """Card before: labelled stuck by its own run five minutes ago ("the run stopped before the agent started"),
        an older review-cap stop on it from the day before. Offered: at once, as `no_pr`, with the run's reason, never
        the older stop."""
        self.stuck_by_its_run(NO_START, older=OLD_STOP)
        (entry,) = self.plan()["unstick_queue"]
        self.assertEqual(entry["class"], "no_pr")
        self.assertTrue(entry["stop"].startswith(f"Its run ended with no pull request ({NO_START})."), entry["stop"])
        self.assertNotIn("reviewed this ticket 6 times", entry["stop"])
        self.assertEqual(entry["moves"][:2], ["rule", "narrow"])
        self.assertIn("drop", entry["moves"])

    def test_a_too_large_run_record_is_too_large_as_docs_lead_md_says(self):
        """Card before: its run was refused as too large (control#3394, #3396, #3443 and #3451 on 16 Dec, each dropped
        as `aged`). With no size check it is offered as `too_large` (narrow or drop), not `aged`, and not after an hour."""
        self.stuck_by_its_run(TOO_LARGE)
        with mock.patch.object(planner._Planner, "split_policy", return_value=None):
            (entry,) = self.plan()["unstick_queue"]
        self.assertEqual((entry["class"], entry["moves"]), ("too_large", ["narrow", "drop"]))

    def test_the_agents_own_reason_still_speaks_for_its_run(self):
        """work.py posts the agent's reason ("The agent stopped without a pull request. Its reason:") and then the
        run record, a moment later. The record is newer, yet the agent's reason stays the stop: `blocked`, as
        tests/test_unstick.py has it, never `no_pr`."""
        self.stuck_by_its_run(NO_START)
        note = fx.comment(envfit.STOP_HEADING + "\n\n> " + SAID, user=fx.BOT, at=fx.ago(minutes=6), id=3)
        self.gh.comment_map[("app", 12)].insert(0, note)
        (entry,) = self.plan()["unstick_queue"]
        self.assertEqual((entry["class"], entry["moves"]), ("blocked", ["narrow", "drop"]))
        self.assertTrue(entry["stop"].startswith(unstick.ENDED_NOTE), entry["stop"])
        self.assertIn(SAID, entry["stop"])

    def test_an_earlier_runs_reason_never_speaks_for_this_run(self):
        """An agent's note, then its run's record, then later runs. Whatever the run before this one ended with, its
        record ends the search: a stuck record, another label's record, or a run that opened a pull request."""
        note = fx.comment(envfit.STOP_HEADING + "\n\n> " + SAID, user=fx.BOT, at=fx.ago(hours=21), id=3)
        for between in (record(TOO_LARGE), record(NO_START, label="agent-blocked"), pushed_record()):
            with self.subTest(between=between[:60]):
                self.gh = FakeGitHub()
                self.gh.add_repo("app")
                self.gh.add_repo(fx.CONTROL)
                self.stuck_by_its_run(NO_START)
                self.gh.comment_map[("app", 12)][:0] = [note, fx.comment(between, user=fx.BOT, at=fx.ago(hours=20), id=4)]
                (entry,) = self.plan()["unstick_queue"]
                self.assertEqual(entry["class"], "no_pr", "the earlier run's reason is that run's, not this one's")
                self.assertTrue(entry["stop"].startswith(f"Its run ended with no pull request ({NO_START})."), entry["stop"])
                self.assertNotIn(SAID, entry["stop"])

    def test_a_record_someone_else_wrote_is_not_the_runs_stop(self):
        """The same words in a comment by anyone but the bot are not the tick's: no class, so `aged` after `age_hours`."""
        self.stuck_by_its_run(NO_START, user="someone")
        self.assertEqual(self.plan()["unstick_queue"], [])
        self.gh.items["app"][0]["updated_at"] = fx.ago(hours=8)
        (entry,) = self.plan()["unstick_queue"]
        self.assertEqual(entry["class"], "aged")


class Friction(unittest.TestCase):
    def test_friction_names_the_step_not_waited_with_no_mover(self):
        """The shift doctor's friction pass, over moves on such tickets: their lines carry `no_pr`, so the pattern it
        reports names the step they stopped on, and `aged` ("waited with no mover") is not found for them."""
        stops = [{"card": f"app#{n}", "class": "no_pr", "at": NOW - timedelta(hours=1)} for n in range(1, 5)]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual((pattern["key"], pattern["how_many"]), ("no_pr", 4))
        self.assertEqual(pattern["words"], "4 tickets stopped with no pull request from their run")
        self.assertNotIn("no mover", pattern["words"])
        self.assertFalse(re.search(r"\baged\b", " ".join(p["key"] for p in friction.evaluate([], stops, NOW))))

if __name__ == "__main__":
    unittest.main()
