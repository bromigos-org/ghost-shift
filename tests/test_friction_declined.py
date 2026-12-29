"""The friction pass reports declined questions by their evidence, not as one cause (control#7024).

On 2026-12-27 the shift doctor filed "4 tickets had its question declined"
(control#5397, control#6437, lab-infra#2235, lab-infra#2400) and asked for the one
step they all stopped on. The Unstick ledger's class `declined` is every ticket
whose run's question VECTOR declined, closed or sent back for another text, from
whatever step asked it: the evidence showed no common cause. Now each decline
carries the step its run stopped at (the engine's heading over the run's words,
as for `blocked`), the reason the run gave, and the decline as VECTOR recorded
it on the Unstick ledger (its move and why). What is not recorded is said so,
the causes are listed apart, and every decline stays in the one finding: none
falls below a threshold by being split. No network."""

from __future__ import annotations

import inspect
import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import doctor, friction, unstick, unstickplan
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
BOT = "bromigos-agent[bot]"
# The headings scripts/work.py writes over a run's own words (work.py `finish`).
CANNOT = unstick.BLOCKED_WORDS + ", and why:"
ESCALATED = work.ESCALATED_HEADINGS["asked"]
CLOSED = "Its ghost asked what to do with it (Q-480), and VECTOR chose to close this ticket. The ghost's reason is in its last comment."


def said(heading, words, hours=3, user=BOT):
    """The engine's comment where a run stopped, as GitHub lists it."""
    quoted = "\n".join(f"> {line}" for line in words.splitlines())
    return fx.comment(f"{heading}\n\n{quoted}", user=user, at=doctor.iso(NOW - timedelta(hours=hours)))


def ledger_line(card, move, why, hours=2, klass="declined", where="issue", pr=0):
    """An Unstick ledger comment as the tick writes the lead's move (unstick.comment), as GitHub lists it."""
    repo, number = card.split("#")
    body = unstick.comment((repo, int(number)), klass, move, False, where, pr, "", 42,
                           {"why": why, "done_when": "A test passes." if move == "narrow" else "", "title": ""}, None)
    return fx.comment(body, user=ACTIONS_BOT, at=doctor.iso(NOW - timedelta(hours=hours)))


class Collect(unittest.TestCase):
    def collector(self, ledger, comments):
        import doctor as doctor_cmd
        collector = doctor_cmd.Collector(None, "acme", [], NOW, control_repo="agents", bot_login=BOT)

        def read_ledger(base, since=None, months=2):
            if base != unstick.TITLE:
                return []
            return [c for c in ledger if since is None or c["created_at"] >= doctor.iso(since)]

        collector.ledger = read_ledger
        read = []

        class GH:
            def comments(self, org, repo, number, since=None):
                read.append((repo, number))
                return comments.get((repo, number), [])
        collector.gh = GH()
        return collector, read

    def four_declines(self):
        """The four of the issue, each from a different place, one with nothing recorded."""
        ledger = [ledger_line("control#5397", "drop", CLOSED),
                  ledger_line("control#6437", "narrow", "The question asked for a file outside this repository; narrowed to the engine part."),
                  ledger_line("lab-infra#2235", "narrow", "Answered: change what the ticket asks first."),
                  ledger_line("lab-infra#2400", "drop", "")]
        comments = {("agents", 5397): [said(ESCALATED, "Which option? Q-480")],
                    ("agents", 6437): [said(CANNOT, "agent-may-edit: scripts/work.py")],
                    ("lab-infra", 2235): [said(CANNOT, "It waits on Q-475.")],
                    ("lab-infra", 2400): [fx.comment("unrelated", user=BOT)]}
        return ledger, comments

    def test_each_decline_carries_its_step_its_runs_reason_and_its_recorded_decline(self):
        collector, read = self.collector(*self.four_declines())
        data = collector.friction()
        self.assertEqual(sorted(read), [("agents", 5397), ("agents", 6437), ("lab-infra", 2235), ("lab-infra", 2400)])
        got = {s["card"]: (s["step"], s["reason"], s["move"], s["why"]) for s in data["stops"]}
        self.assertEqual(got["control#5397"], ("escalated", "waits_on_question", "drop", CLOSED))
        self.assertEqual(got["control#6437"][:3], ("cannot_as_asked", "needs_file", "narrow"))
        self.assertEqual(got["lab-infra#2235"][:3], ("cannot_as_asked", "waits_on_question", "narrow"))
        self.assertEqual(got["lab-infra#2400"], ("unknown", "unknown", "drop", ""))

    def test_two_declines_read_nothing_as_before(self):
        ledger = [ledger_line("app#1", "drop", CLOSED), ledger_line("app#2", "drop", CLOSED)]
        collector, read = self.collector(ledger, {})
        data = collector.friction()
        self.assertEqual(read, [])
        self.assertEqual([s.get("step") for s in data["stops"]], [None, None])


def stop(card, hours=1, step=None, reason=None, move="narrow", why="Narrower.", klass="declined"):
    out = {"card": card, "class": klass, "at": NOW - timedelta(hours=hours), "move": move, "why": why}
    out.update({k: v for k, v in (("step", step), ("reason", reason)) if v is not None})
    return out


class Evaluate(unittest.TestCase):
    def test_the_close_answer_is_read_from_the_words_close_answered_writes(self):
        # The cause `close` must be the drop agentlib/unstickplan.py `close_answered` records, by its own words.
        self.assertIn(friction.CLOSE_WHY, inspect.getsource(unstickplan.Unsticking.close_answered))
        self.assertEqual(friction.decline_cause({"move": "drop", "why": CLOSED}), "close")
        self.assertEqual(friction.decline_cause({"move": "drop", "why": "Not needed."}), "drop")
        self.assertEqual(friction.decline_cause({"move": "drop", "why": ""}), friction.UNKNOWN)
        self.assertEqual(friction.decline_cause({"move": "same", "why": "Still asks the same."}), friction.UNKNOWN)
        for move in friction.DECLINE_WORDS:
            if move != "close":
                self.assertIn(move, unstick.MOVES)

    def test_different_causes_stay_one_pattern_with_every_decline(self):
        # Split by cause, none of these reached three tickets and all four would have gone unreported.
        stops = [stop("control#5397", step="escalated", reason="waits_on_question", move="drop", why=CLOSED),
                 stop("control#6437", step="cannot_as_asked", reason="needs_file"),
                 stop("lab-infra#2235", step="cannot_as_asked", reason="waits_on_question"),
                 stop("lab-infra#2400", move="drop", why="")]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual((pattern["key"], pattern["how_many"], pattern["count"]), ("declined", 4, 4))
        self.assertEqual(pattern["every"], ["control#5397", "control#6437", "lab-infra#2235", "lab-infra#2400"])
        self.assertEqual(len(pattern["causes"]), 4)
        self.assertEqual({(c["step"], c["reason"], c["decline"]) for c in pattern["causes"]},
                         {("escalated", "waits_on_question", "close"), ("cannot_as_asked", "needs_file", "narrow"),
                          ("cannot_as_asked", "waits_on_question", "narrow"), ("unknown", "unknown", "unknown")})
        self.assertEqual(sum(c["count"] for c in pattern["causes"]), 4)
        self.assertIn("for 3 different causes, 1 not fully recorded", pattern["words"])
        self.assertEqual([c["resolved"] for c in pattern["causes"] if c["step"] == "unknown"], [False])
        missing = {e["card"]: e["missing"] for e in pattern["each"]}
        self.assertEqual(missing, {"control#5397": [], "control#6437": [], "lab-infra#2235": [], "lab-infra#2400": ["step", "reason", "decline"]})
        self.assertTrue(pattern["unknown"])

    def test_the_same_cause_is_counted_together_and_a_ticket_declined_twice_is_kept_twice(self):
        stops = [stop(f"app#{n}", step="cannot_as_asked", reason="needs_split") for n in (1, 2, 3)]
        stops.append(stop("app#1", hours=5, step="cannot_as_asked", reason="needs_split"))
        (pattern,) = friction.evaluate([], stops, NOW)
        (cause,) = pattern["causes"]
        self.assertEqual((cause["tickets"], cause["count"]), (["app#1", "app#2", "app#3"], 4))
        self.assertEqual(len(pattern["each"]), 4)
        self.assertEqual(pattern["words"], "3 tickets had its question declined")
        self.assertFalse(pattern["unknown"])

    def test_the_same_move_with_different_recorded_reasons_is_two_causes(self):
        # Review of round 1: three otherwise identical stops whose recorded reasons differ were one cause.
        stops = [stop("app#1", step="cannot_as_asked", reason="needs_split", why="The ticket needs a split into lab-infra and agents."),
                 stop("app#2", step="cannot_as_asked", reason="needs_split", why="The ticket needs a split into lab-infra and agents."),
                 stop("app#3", step="cannot_as_asked", reason="needs_split", why="Its Done when asks for a dashboard nobody uses.")]
        (pattern,) = friction.evaluate([], stops, NOW)
        got = sorted((c["said"], c["tickets"]) for c in pattern["causes"])
        self.assertEqual(got, [("Its Done when asks for a dashboard nobody uses.", ["app#3"]),
                               ("The ticket needs a split into lab-infra and agents.", ["app#1", "app#2"])])
        self.assertIn("for 2 different causes", pattern["words"])
        self.assertEqual(len(pattern["each"]), 3)

    def test_an_unknown_move_with_different_recorded_reasons_is_two_groups(self):
        # The sibling: a move the pass does not know (`same`) keeps its recorded reason apart too.
        stops = [stop(f"app#{n}", step="cannot_as_asked", reason="needs_split", move="same", why=why)
                 for n, why in ((1, "Still asks the same."), (2, "Still asks the same."), (3, "Asks for another repository."))]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual(sorted(len(c["tickets"]) for c in pattern["causes"]), [1, 2])
        self.assertTrue(all(not c["resolved"] for c in pattern["causes"]))

    def test_the_same_reason_but_for_spacing_case_and_question_number_is_one_cause(self):
        stops = [stop("app#1", step="escalated", reason="waits_on_question", why="Q-12 was answered: change the ticket first."),
                 stop("app#2", step="escalated", reason="waits_on_question", why="q-480 was  answered: Change the ticket first."),
                 stop("app#3", step="escalated", reason="waits_on_question", move="drop", why=CLOSED),
                 stop("app#4", step="escalated", reason="waits_on_question", move="drop", why=CLOSED.replace("Q-480", "Q-77"))]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual(sorted((c["decline"], c["tickets"]) for c in pattern["causes"]),
                         [("close", ["app#3", "app#4"]), ("narrow", ["app#1", "app#2"])])

    def test_more_tickets_than_listed_are_all_kept_in_the_evidence(self):
        stops = [stop(f"app#{n}", step="cannot_as_asked", reason="needs_split") for n in range(1, 13)]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual(len(pattern["tickets"]), friction.MAX_LISTED)
        self.assertEqual(len(pattern["every"]), 12)
        self.assertEqual(len(pattern["each"]), 12)

    def test_blocked_stops_are_still_split_by_step(self):
        stops = [stop(f"app#{n}", step="cannot_as_asked", reason="needs_split", klass="blocked") for n in (1, 2, 3)]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual(pattern["key"], "blocked:cannot_as_asked:needs_split")
        self.assertNotIn("causes", pattern)


class Ticket(unittest.TestCase):
    def github(self, stops):
        return {"taken_at": doctor.iso(NOW), "control_repo": "control",
                "friction": {"reviews": [], "stops": [dict(s, at=doctor.iso(s["at"])) for s in stops]}}

    def test_the_ticket_names_each_tickets_step_and_decline_reason_and_marks_what_is_missing(self):
        stops = [stop("control#5397", hours=4, step="escalated", reason="waits_on_question", move="drop", why=CLOSED),
                 stop("control#6437", hours=3, step="cannot_as_asked", reason="needs_file", why="Narrowed to the engine part."),
                 stop("lab-infra#2235", hours=2, step="cannot_as_asked", reason="waits_on_question", why="Change what the ticket asks first."),
                 stop("lab-infra#2400", hours=1, move="drop", why="")]
        (finding,) = doctor.check_friction(self.github(stops))
        body = finding.ticket_body
        self.assertEqual(finding.facts["key"], "declined")
        self.assertEqual(finding.ticket_title, "Friction: 4 tickets had its question declined, for 3 different causes, 1 not fully recorded (2026-12-27)")
        self.assertIn("The evidence shows 3 different causes", body)
        self.assertNotIn("One fix answers them all", body)
        self.assertNotIn("Find the step they all stopped on", body)
        self.assertIn("## Evidence by ticket", body)
        self.assertIn("- control#5397 (2026-12-27 08:00): stopped at an escalated decision (`escalated`); for a question still unanswered "
                      "(`waits_on_question`); declined: VECTOR answered the question with \"close this ticket\" (`close`), VECTOR's recorded "
                      f"reason: \"{CLOSED}\".", body)
        self.assertIn("- control#6437 (2026-12-27 09:00): stopped at the run's \"cannot be done honestly as asked\" (`cannot_as_asked`); "
                      "for a file the run may not change (`needs_file`); declined: VECTOR narrowed the ticket (`narrow`), VECTOR's recorded "
                      "reason: \"Narrowed to the engine part.\".", body)
        self.assertIn("lab-infra#2235 (2026-12-27 10:00): stopped at", body)
        self.assertIn("- lab-infra#2400 (2026-12-27 11:00): step: not recorded", body)
        self.assertIn("run's reason: not recorded", body)
        self.assertIn("decline reason: not recorded (its Unstick line has no why)", body)
        self.assertIn("For 1 of them part of the evidence is not recorded (lab-infra#2400)", body)
        self.assertIn("## Causes", body)
        causes, unresolved = body.split("## Causes", 1)[1].split("## Unresolved evidence", 1)
        for cause in ("`escalated` / `waits_on_question` / `close`: 1 ticket(s), 1 time(s) (control#5397)",
                      "`cannot_as_asked` / `needs_file` / `narrow` / \"Narrowed to the engine part.\": 1 ticket(s), 1 time(s) (control#6437)",
                      "`cannot_as_asked` / `waits_on_question` / `narrow` / \"Change what the ticket asks first.\": 1 ticket(s), 1 time(s) "
                      "(lab-infra#2235)"):
            self.assertIn(cause, causes)
        self.assertNotIn("lab-infra#2400", causes)
        self.assertIn("`unknown` / `unknown` / `unknown`: 1 ticket(s), 1 time(s) (lab-infra#2400)", unresolved)
        self.assertIn("one fix is not claimed for all", body)

    def test_one_cause_says_so_and_names_it(self):
        stops = [stop(f"app#{n}", hours=n, step="cannot_as_asked", reason="needs_split", why="Split it.") for n in (1, 2, 3)]
        (finding,) = doctor.check_friction(self.github(stops))
        body = finding.ticket_body
        self.assertIn("Every one has the same recorded cause.", body)
        self.assertIn("Start from the top cause, `cannot_as_asked` / `needs_split` / `narrow` (app#1, app#2, app#3)", body)
        self.assertNotIn("not recorded", body)
        self.assertNotIn("## Unresolved evidence", body)
        self.assertNotIn("One fix answers them all", body)
        self.assertEqual(body.count("VECTOR's recorded reason: \"Split it.\""), 3)

    def test_an_entirely_unknown_group_is_unresolved_evidence_never_a_shared_cause(self):
        # Review of round 1: one group of unknown evidence was reported as "Every one has the same recorded cause".
        stops = [stop(f"app#{n}", hours=n, move="drop", why="") for n in (1, 2, 3)]
        (finding,) = doctor.check_friction(self.github(stops))
        body = finding.ticket_body
        self.assertNotIn("Every one has the same recorded cause", body)
        self.assertNotIn("## Causes", body)
        self.assertIn("No cause could be read for any of them", body)
        self.assertIn("## Unresolved evidence", body)
        self.assertIn("`unknown` / `unknown` / `unknown`: 3 ticket(s), 3 time(s) (app#1, app#2, app#3)", body)
        self.assertIn("No cause is recorded to act on yet.", body)
        self.assertNotIn("Start from the top cause", body)
        self.assertNotIn("One fix answers them all", body)
        self.assertEqual(finding.ticket_title, "Friction: 3 tickets had its question declined, 3 not fully recorded (2026-12-27)")

    def test_a_partly_known_group_is_unresolved_too_and_never_the_top_cause(self):
        # The sibling: the step and reason are known, the decline has no why. A larger such group is still not the cause to start from.
        stops = ([stop(f"app#{n}", hours=n, step="cannot_as_asked", reason="needs_split", move="drop", why="") for n in (1, 2, 3)]
                 + [stop("web#1", hours=1, step="escalated", reason="waits_on_question", why="Narrower.")])
        (finding,) = doctor.check_friction(self.github(stops))
        body = finding.ticket_body
        self.assertNotIn("Every one has the same recorded cause", body)
        self.assertIn("Start from the top cause, `escalated` / `waits_on_question` / `narrow` (web#1)", body)
        unresolved = body.split("## Unresolved evidence", 1)[1]
        self.assertIn("`cannot_as_asked` / `needs_split` / `unknown`: 3 ticket(s), 3 time(s) (app#1, app#2, app#3)", unresolved)
        self.assertNotIn("app#1", body.split("## Causes", 1)[1].split("## Unresolved evidence", 1)[0])

    def test_another_stop_class_keeps_the_one_fix_sentence(self):
        stops = [stop(f"app#{n}", klass="starts") for n in (1, 2, 3)]
        (finding,) = doctor.check_friction(self.github(stops))
        self.assertIn("One fix answers them all", finding.ticket_body)


if __name__ == "__main__":
    unittest.main()
