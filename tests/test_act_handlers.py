"""Every action the planner can emit has a handler in Act, Act carries out
the protected-file block's lapse (`lapse_block`, control#2333), and an action
with no handler is skipped, never a failed tick: one Runs line per type, and
the shift doctor's `act_unknown` check files it.

2026-12-12: tick run 49024157051 planned `lapse_block` for control#2645 and
control#2546; Act had no handler, counted each as a failure and exited 1, after
about twenty starts had gone out."""

import glob
import os
import re
import unittest
from unittest import mock

import fake_github as fx
from fake_actor import ActorFixture
from fake_github import ACTIONS_BOT, BOT, NOW

import act
from agentlib import doctor, markers, trackers

AGENTLIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "agentlib")
BLOCKED_AT = fx.ago(minutes=20)


def emitted_actions() -> set:
    """Every action type the planner's modules can put in a plan: each
    `self.act("name", ...)` (on one line or several), each action appended
    whole (`actions.append({"type": "name", ...})`), and the trackers'
    start actions (`self.act(source.action, ...)`)."""
    names = set()
    for path in glob.glob(os.path.join(AGENTLIB, "*.py")):
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        names |= set(re.findall(r'self\.act\(\s*"([A-Za-z0-9_]+)"', text))
        names |= set(re.findall(r'actions\.append\(\{\s*"type":\s*"([A-Za-z0-9_]+)"', text))
    return names | {source.action for source in trackers.SOURCES}


class EveryActionHasAHandler(unittest.TestCase):
    def test_the_scan_sees_the_planner(self):
        found = emitted_actions()
        # Known emitters, so a scan that silently finds nothing cannot pass.
        self.assertLessEqual({"work", "review", "merge", "stuck", "unpark", "lapse_block", "size"}, found)

    def test_every_emitted_action_has_a_handler(self):
        handled = {name for name in act.ORDER if callable(getattr(act.Actor, name, None))}
        self.assertEqual(sorted(emitted_actions() - handled), [], "planned actions with no Act handler (a method of Actor and a place in act.ORDER)")

    def test_every_ordered_action_is_a_method(self):
        self.assertEqual([name for name in act.ORDER if not callable(getattr(act.Actor, name, None))], [])


class LapseBlock(ActorFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.write.add_repo("app")
        self.write.add_issue("app", 7, labels=("agent-ready", "agent-blocked"))
        self.write.events["app", 7][-1] = fx.labeled("agent-blocked", BOT, BLOCKED_AT)

    def action(self, **over):
        return {"type": "lapse_block", "repo": "app", "number": 7, "blocked_at": BLOCKED_AT,
                "comment": "The file block has lapsed because main changed `tests/test_theme.py`.", "why": "main changed it", **over}

    def test_the_block_comes_off_with_one_comment(self):
        self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.actor.failed, 0)
        self.assertEqual([e[0] for e in self.write.log], ["comment", "remove_label"])
        self.assertTrue(self.write.log[0][3].startswith("The file block has lapsed"))
        self.assertTrue(self.write.log[0][3].endswith(f"<!-- agent-file-block-lapse {BLOCKED_AT} -->"))
        self.assertEqual(self.write.log[1], ("remove_label", "app", 7, "agent-blocked"))
        self.assertEqual(self.actor.results[-1][0], "lifted protected-file block")

    def test_a_retry_does_not_comment_again(self):
        self.write.comment_map["app", 7] = [fx.comment(f"Lapsed.\n\n<!-- agent-file-block-lapse {BLOCKED_AT} -->", user=BOT)]
        self.actor.run({"actions": [self.action()]})
        self.assertEqual([e[0] for e in self.write.log], ["remove_label"])

    def test_a_newer_block_or_one_already_off_is_left(self):
        cases = {
            "a person blocked it again": lambda gh: gh.events["app", 7].append(fx.labeled("agent-blocked", fx.OWNER, fx.ago(minutes=5))),
            "already unblocked": lambda gh: gh.items["app"][0].update(labels=[{"name": "agent-ready"}]),
            "working": lambda gh: gh.items["app"][0]["labels"].append({"name": "agent-working"}),
            "closed": lambda gh: gh.items["app"][0].update(state="closed"),
        }
        for words, change in cases.items():
            with self.subTest(words):
                self.setUp()
                change(self.write)
                self.actor.run({"actions": [self.action()]})
                self.assertEqual(self.write.log, [])
                self.assertEqual((self.actor.failed, self.actor.results[-1][0]), (0, "left block"))


class UnknownAction(ActorFixture, unittest.TestCase):
    def test_an_unknown_action_is_skipped_written_down_and_never_fails_the_tick(self):
        plan = {"actions": [{"type": "launch_missiles", "repo": "app", "number": 1, "why": "x"},
                            {"type": "launch_missiles", "repo": "app", "number": 2, "why": "x"},
                            {"type": "stuck", "repo": "app", "number": 14, "comment": "stuck because", "why": "x"}]}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "49024157051"}):
            self.actor.run(plan)
        self.assertEqual(self.actor.failed, 0)
        self.assertIn(("marked stuck", "app#14"), [r[:2] for r in self.actor.results], "the rest of the plan still runs")
        lines = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=1)} for e in self.control.did("comment")]
        (line,) = markers.act_unknown_entries(lines, ACTIONS_BOT)
        self.assertEqual((line["type"], line["count"], line["run"]), ("launch_missiles", 2, 49024157051))
        self.assertIn("app#1, app#2", line["words"])

    def test_a_type_that_is_not_a_name_is_written_as_invalid(self):
        self.actor.run({"actions": [{"type": "Bad <type>", "repo": "app", "number": 1, "why": "x"}]})
        self.assertEqual(self.actor.failed, 0)
        self.assertEqual(list(self.actor.unknown), ["invalid"])

    def test_a_line_that_cannot_be_written_is_still_not_a_failure(self):
        from agentlib.github import GitHubError
        self.control.fail["comment"] = GitHubError(500, "POST", "x", "boom")
        self.actor.run({"actions": [{"type": "launch_missiles", "repo": "app", "number": 1, "why": "x"}]})
        self.assertEqual(self.actor.failed, 0)


class ActUnknownDoctor(unittest.TestCase):
    def test_marker_round_trip_and_shape(self):
        text = markers.act_unknown_line("lapse_block", 2, 49024157051, ["control#2645", "control#2546"])
        (seen,) = markers.act_unknown_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT)
        self.assertEqual((seen["type"], seen["count"], seen["run"]), ("lapse_block", 2, 49024157051))
        self.assertEqual(markers.act_unknown_entries([{"body": text, "user": {"login": "someone"}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT), [])
        with self.assertRaises(ValueError):
            markers.act_unknown_line("Bad type", 1, 1, [])

    def test_one_ticket_per_action_type(self):
        lines = [{"type": "lapse_block", "count": 2, "run": 1, "words": "control#2645", "at": markers.iso(NOW)},
                 {"type": "lapse_block", "count": 1, "run": 2, "words": "control#2546", "at": markers.iso(NOW)},
                 {"type": "other", "count": 1, "run": 3, "words": "", "at": markers.iso(NOW)}]
        findings = doctor.check_act_unknown({"act_unknown": lines, "control_repo": "control", "taken_at": markers.iso(NOW)})
        self.assertEqual([f.key for f in findings], ["act_unknown:lapse_block", "act_unknown:other"])
        first = findings[0]
        self.assertEqual((first.check, first.action, first.repo, first.lane), ("act_unknown", "ticket", "control", "coordinator"))
        self.assertIn("3 time(s)", first.summary)
        self.assertIn("Actor.lapse_block", first.ticket_body)
        self.assertEqual(doctor.check_act_unknown({"act_unknown": [], "control_repo": "control"}), [])


if __name__ == "__main__":
    unittest.main()
