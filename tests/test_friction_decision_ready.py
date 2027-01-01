"""Every friction ticket the Shift doctor files is decision-ready (control#7147, ticket 7322; from control#7093).

control#6943 (#7040) made the ticket for tickets held before a start ask for
one evidence-backed action. VECTOR had narrowed it: "This finding itself
offers three alternatives without choosing one, so the readiness hold is
justified. Make Shift doctor produce decision-ready work ... without
weakening readiness checks." The doctor's other friction tickets (a repeated
review finding, stops at one engine step, stops with no readable step,
declined questions, owner reverts, any other stop) still ended in a menu:
"fix the step in the engine, or the writing of the tickets it rightly stops;
or file the fix as a builder's ticket", with a Done when no run can check
("The friction pass stops finding this pattern for a week"). Now each asks
for the recorded evidence of every ticket, a ranked breakdown by cause with
example tickets, and one corrective action for the top cause that cites the
evidence and never loosens a check; its Done when is that breakdown, that
action and a test. The readiness check itself is not touched. No network."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, friction

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
# The menu endings the readiness check rightly held (control#6943, control#7093): none may come back in any friction ticket.
MENU = ("; or file the fix as a builder's ticket", "; or file that as a builder's ticket", ", or file that as a builder's ticket",
        ", or file the fix as a builder's ticket", ", or the writing of the tickets it rightly", "; or, when the finding is wrong",
        # Round 1's review: "change the step when ..., change the writer when ..." still left the choice to the reader.
        "when they show a gap the tickets really leave", "when the reasons show tickets that could pass as written")


def at(hours):
    return doctor.iso(NOW - timedelta(hours=hours))


def check(reviews=(), stops=(), corrections=()):
    return doctor.check_friction({"taken_at": doctor.iso(NOW), "control_repo": "agents",
                                  "friction": {"reviews": list(reviews), "stops": list(stops), "corrections": list(corrections)}})


def section(body: str, heading: str) -> str:
    return body.split(f"## {heading}\n\n", 1)[1].split("\n\n## ", 1)[0]


def stop(card, klass, hours=1, **more):
    return {"card": card, "class": klass, "at": at(hours), **more}


# One case per kind of friction ticket the pass files, but the hold before a start (tests/test_friction_held_reasons.py).
CASES = {
    "a repeated review finding": dict(reviews=[{"repo": "app", "issue": n, "at": at(n), "headings": ["Swallowed error"]}
                                               for n in range(1, 11)]),
    "stops at one engine step": dict(stops=[stop(f"app#{n}", "blocked", n, step="cannot_as_asked", reason="needs_split")
                                            for n in range(1, 11)]),
    # As the collector hands them over: friction.with_evidence over comments read with no heading (control#7147).
    "stops with no readable step": dict(stops=[stop(f"app#{n}", "blocked", n, step="unknown", reason="unknown", read="no_heading")
                                               for n in range(1, 11)]),
    "another stop": dict(stops=[stop(f"app#{n}", "no_pr", n) for n in range(1, 11)]),
    "owner reverts": dict(corrections=[{"ref": f"app#{n}", "at": at(n)} for n in range(1, 11)]),
    "declined questions": dict(stops=[stop(f"app#{n}", "declined", n, step="cannot_as_asked", reason="needs_split", move="narrow",
                                           why="Narrower.") for n in range(1, 11)]),
}

# Reverts are pull requests, not tickets: the ticket says so.
NOUN = {"owner reverts": "pull requests"}


class EveryFrictionTicket(unittest.TestCase):
    def each(self):
        """(name, ticket body) of each case; the case's name goes on any failure as its subtest."""
        out = []
        for name, data in CASES.items():
            findings = check(**data)
            self.assertEqual(len(findings), 1, name)
            out.append((name, findings[0].ticket_body))
        return out

    def test_it_offers_no_menu_of_fixes(self):
        for name, body in self.each():
            with self.subTest(name):
                for words in MENU:
                    self.assertNotIn(words, body)

    def test_it_asks_for_a_ranked_breakdown_and_one_corrective_action(self):
        for name, body in self.each():
            with self.subTest(name):
                accepted = section(body, "If accepted")
                self.assertIn("ranked breakdown by cause", accepted)
                self.assertIn(f"most {NOUN.get(name, 'tickets')} first", accepted)
                self.assertIn(f"up to three example {NOUN.get(name, 'tickets')} (each of them, for a cause of one or two)", accepted)
                self.assertIn("one corrective action", accepted)
                self.assertIn("Cite the", accepted)

    def test_it_lists_every_ticket_not_only_the_first_eight(self):
        # The breakdown must cover them all: the Why lists eight "and more", the steps all ten.
        for name, body in self.each():
            with self.subTest(name):
                accepted = section(body, "If accepted")
                for n in range(1, 11):
                    self.assertIn(f"app#{n}", accepted)

    def test_its_done_when_is_a_check_a_run_can_make(self):
        for name, body in self.each():
            with self.subTest(name):
                done = section(body, "Done when")
                self.assertNotIn("for a week", done, "a week of quiet is no check a run can make")
                self.assertIn("ranked breakdown by cause", done)
                self.assertIn("one corrective action", done)
                self.assertIn(f"(the one there is, when the top cause holds a single {NOUN.get(name, 'tickets')[:-1]})", done)
                self.assertIn("adds a test", done)

    def test_it_never_weakens_a_check(self):
        for name, body in self.each():
            with self.subTest(name):
                self.assertIn("never by loosening", section(body, "If accepted"))


class WhereTheEvidenceIs(unittest.TestCase):
    def accepted(self, name):
        (finding,) = check(**CASES[name])
        return section(finding.ticket_body, "If accepted")

    def test_a_finding_points_at_the_reviews_that_gave_it(self):
        accepted = self.accepted("a repeated review finding")
        self.assertIn("Reviews ledger", accepted)
        self.assertIn("\"Swallowed error\"", accepted)

    def test_a_stop_at_a_step_points_at_that_step_and_the_reason(self):
        accepted = self.accepted("stops at one engine step")
        self.assertIn("`cannot_as_asked`", accepted)
        self.assertIn("`needs_split`", accepted)

    def test_a_stop_with_no_step_asks_for_the_heading_that_names_it(self):
        accepted = self.accepted("stops with no readable step")
        self.assertIn("write its own heading over the run's words (scripts/work.py)", accepted)
        self.assertIn("since their comments were read and none carries one", accepted)

    def test_reverts_point_at_the_pull_requests(self):
        accepted = self.accepted("owner reverts")
        self.assertIn("revert pull request", accepted)

    def test_declines_keep_their_top_cause(self):
        # tests/test_friction_declined.py holds the rest of a decline's evidence; the action starts from its top cause.
        accepted = self.accepted("declined questions")
        self.assertIn("Start from the top cause, `cannot_as_asked` / `needs_split` / `narrow`", accepted)

    def test_every_pattern_carries_every_ticket(self):
        for name, data in CASES.items():
            with self.subTest(name):
                reviews = [dict(r, at=datetime.fromisoformat(r["at"].replace("Z", "+00:00"))) for r in data.get("reviews", [])]
                stops = [dict(s, at=datetime.fromisoformat(s["at"].replace("Z", "+00:00"))) for s in data.get("stops", [])]
                corrections = [dict(c, at=datetime.fromisoformat(c["at"].replace("Z", "+00:00"))) for c in data.get("corrections", [])]
                (pattern,) = friction.evaluate(reviews, stops, NOW, corrections=corrections)
                self.assertEqual(len(pattern["every"]), 10)
                self.assertEqual(len(pattern["tickets"]), friction.MAX_LISTED)


ENGINE = "bromigos-agent[bot]"


def collected(places):
    """Stops on a question as the doctor's collector hands them over: friction.with_evidence over {card: comments},
    where None is a read that failed (scripts/doctor.py, the friction pass) and a missing card a place not read."""
    stops = [{"card": card, "class": "blocked", "at": NOW - timedelta(hours=n + 1)} for n, card in enumerate(places)]
    comments = {(card, 0): said for card, said in places.items() if said != "not read"}
    out = friction.with_evidence(stops, comments, ENGINE)
    return [dict(s, at=doctor.iso(s["at"])) for s in out]


def chatter(card):
    # Read, by the engine, but with none of the headings scripts/work.py writes (friction.STEPS).
    return [fx.comment("Still looking at this one.", user=ENGINE, at=at(30))]


class NoStepShows(unittest.TestCase):
    """Round 1's review: a read that failed or never ran is no proof that a heading was missing."""

    def body(self, places):
        (finding,) = check(stops=collected(places))
        return finding.ticket_body

    def test_the_collector_says_why_no_step_shows(self):
        out = collected({"app#1": chatter("app#1"), "app#2": None, "app#3": "not read"})
        self.assertEqual([(s["card"], s["step"], s["read"]) for s in out],
                         [("app#1", "unknown", "no_heading"), ("app#2", "unknown", "unreadable"), ("app#3", "unknown", "not_read")])

    def test_comments_read_with_no_heading_ask_for_the_heading(self):
        body = self.body({"app#1": chatter("app#1"), "app#2": chatter("app#2"), "app#3": chatter("app#3"), "app#4": None})
        accepted = section(body, "If accepted")
        self.assertIn("write its own heading over the run's words (scripts/work.py)", accepted)
        why = section(body, "Why")
        self.assertIn("3 ticket(s): its comments were read and none starts with a heading", why)
        self.assertIn("1 ticket(s): the doctor's read of its comments failed (app#4)", why)

    def test_a_failed_read_asks_for_the_read_never_a_heading(self):
        body = self.body({"app#1": None, "app#2": None, "app#3": "not read", "app#4": chatter("app#4")})
        accepted = section(body, "If accepted")
        self.assertNotIn("write its own heading", accepted)
        self.assertIn("the doctor's read of those comments (scripts/doctor.py", accepted)
        self.assertIn("no heading is claimed missing", accepted)
        self.assertIn("1 ticket(s): its comments were not read this run (app#3)", section(body, "Why"))


class OneActionByReason(unittest.TestCase):
    """The action at a step is the one its run's recorded reason points at, not a choice between two (control#7147)."""

    def accepted(self, reason):
        stops = [stop(f"app#{n}", "blocked", n, step="cannot_as_asked", reason=reason) for n in (1, 2, 3)]
        (finding,) = check(stops=stops)
        return section(finding.ticket_body, "If accepted")

    def test_each_reason_names_its_own_single_action(self):
        expected = {"needs_split": "files each part a run cannot deliver alone",
                    "needs_file": "the planner's pre-flight (agentlib/planner.py `preflight_hold`)",
                    "waits_on_question": "each states the choice its run had to ask about",
                    "machine_network": "start only on a machine that has `network`",
                    "unknown": "make `cannot_as_asked` (scripts/work.py) write the run's reason"}
        actions = {}
        for reason, words in expected.items():
            with self.subTest(reason):
                accepted = self.accepted(reason)
                self.assertIn(words, accepted)
                actions[reason] = accepted.split("3. Make one corrective action, for the top cause: ", 1)[1]
        self.assertEqual(len(set(actions.values())), len(expected), "each reason its own action")


def decline(card, hours, step=None, reason=None, move="narrow", why="Narrower."):
    out = {"card": card, "class": "declined", "at": at(hours), "move": move, "why": why}
    out.update({k: v for k, v in (("step", step), ("reason", reason)) if v is not None})
    return out


class DeclinesInSteps(unittest.TestCase):
    """Round 1's review: the decline ticket read only its top cause's tickets and was not numbered steps. Round 2's: it
    asked a second action for unresolved declines, and with no cause it asked every missing part fixed at once."""

    def test_several_causes_and_unresolved_declines(self):
        stops = [decline("app#1", 6, "cannot_as_asked", "needs_split"), decline("app#2", 5, "cannot_as_asked", "needs_split"),
                 decline("web#3", 4, "escalated", "waits_on_question", why="Say which."), decline("web#4", 3, move="drop", why="")]
        (finding,) = check(stops=stops)
        accepted = section(finding.ticket_body, "If accepted")
        lines = accepted.split("\n")
        self.assertEqual([line[:3] for line in lines], ["1. ", "2. ", "3. "], "one action: none asked for the unresolved decline")
        for card in ("app#1", "app#2", "web#3", "web#4"):
            self.assertIn(card, lines[0], "every decline is read, not only the top cause's")
        self.assertIn("the declines under Unresolved evidence stay apart, never counted as a cause, and this ticket asks no action "
                      "for them", lines[1])
        self.assertIn("Start from the top cause, `cannot_as_asked` / `needs_split` / `narrow` (app#1, app#2)", lines[2])
        self.assertIn("files each part a run cannot deliver alone", lines[2])
        self.assertIn("one fix is not claimed for all", lines[2])
        self.assertNotIn("web#4", lines[2])
        self.assertIn("one corrective action for the top cause", section(finding.ticket_body, "Done when"))

    def test_no_cause_recorded_ranks_the_gaps_and_asks_one_action(self):
        # Two declines' lines have no why (their step shows), one also lacks its step: the top gap is the missing why.
        stops = [decline("app#1", 3, "cannot_as_asked", "needs_split", move="drop", why=""),
                 decline("app#2", 2, "cannot_as_asked", "needs_split", move="drop", why=""),
                 decline("app#3", 1, move="narrow", why="Narrower.")]
        (finding,) = check(stops=stops)
        accepted = section(finding.ticket_body, "If accepted")
        lines = accepted.split("\n")
        self.assertEqual([line[:3] for line in lines], ["1. ", "2. ", "3. "])
        self.assertIn("No cause is recorded to act on yet.", lines[1])
        self.assertIn("1. no decline reason: VECTOR's Unstick line has no why: 2 ticket(s) (app#1, app#2)", lines[1])
        self.assertIn("2. no step: its line does not say why: 1 ticket(s) (app#3)", lines[1])
        self.assertIn("3. Make one corrective action, for the top gap (app#1, app#2): make VECTOR's move write its reason", lines[2])
        self.assertNotIn("heading", lines[2], "one action, for the top gap only")
        done = section(finding.ticket_body, "Done when")
        self.assertIn("ranked breakdown of what the declines' evidence lacks", done)
        self.assertIn("one corrective action for the top gap", done)
        self.assertNotIn("for a week", done)


def declines_collected(places):
    """Declines as the doctor's collector hands them over: friction.with_evidence over {card: comments}, None a read
    that failed, "not read" a place not read (scripts/doctor.py, the friction pass)."""
    stops = [dict(decline(card, n + 1, move="drop", why="Not needed."), at=NOW - timedelta(hours=n + 1)) for n, card in enumerate(places)]
    comments = {(card, 0): said for card, said in places.items() if said != "not read"}
    return [dict(s, at=doctor.iso(s["at"])) for s in friction.with_evidence(stops, comments, ENGINE)]


class DeclinesWithNoStep(unittest.TestCase):
    """Round 2's review: a decline with no step was told to write a heading even when its comments were never read or the
    read failed; why no step shows is kept through the decline's evidence."""

    def accepted(self, places):
        (finding,) = check(stops=declines_collected(places))
        return section(finding.ticket_body, "If accepted")

    def test_the_read_status_reaches_each_decline(self):
        stops = [dict(s, at=datetime.fromisoformat(s["at"].replace("Z", "+00:00")))
                 for s in declines_collected({"app#1": chatter("app#1"), "app#2": None, "app#3": "not read"})]
        each, _ = friction.causes_of(stops)
        self.assertEqual({e["card"]: e["read"] for e in each}, {"app#1": "no_heading", "app#2": "unreadable", "app#3": "not_read"})

    def test_a_failed_read_asks_for_the_read_never_a_heading(self):
        accepted = self.accepted({"app#1": None, "app#2": None, "app#3": chatter("app#3")})
        self.assertIn("no step: the doctor's read of its comments failed: 2 ticket(s) (app#1, app#2)", accepted)
        self.assertIn("the doctor's read of those comments (scripts/doctor.py", accepted)
        self.assertNotIn("write its own heading", accepted)

    def test_a_read_never_made_asks_for_the_read(self):
        accepted = self.accepted({"app#1": "not read", "app#2": "not read", "app#3": None})
        self.assertIn("no step: its comments were not read this run: 2 ticket(s)", accepted)
        self.assertIn("no heading is claimed missing", accepted)

    def test_comments_read_with_no_heading_ask_for_the_heading(self):
        accepted = self.accepted({"app#1": chatter("app#1"), "app#2": chatter("app#2"), "app#3": None})
        self.assertIn("no step: its comments were read and none starts with a heading the engine writes: 2 ticket(s)", accepted)
        self.assertIn("write its own heading over the run's words (scripts/work.py)", accepted)


def ledger_declines(rows):
    """Declines as the Unstick ledger records them and the doctor reads them back: unstick.comment writes each line (it
    refuses a move outside unstick.MOVES), unstick.lines and friction.stops_of read it, and friction.with_evidence reads
    the step from the engine's comment where each run stopped (a friction.STEPS heading over the run's words).
    rows: [(card, move, why, hours)]."""
    from agentlib import unstick
    from agentlib.github import ACTIONS_BOT
    comments = []
    for card, move, why, hours in rows:
        repo, number = card.split("#")
        body = unstick.comment((repo, int(number)), "declined", move, False, "issue", 0, "", 42,
                               {"why": why, "done_when": "A test passes." if move == "narrow" else "", "title": ""}, None)
        comments.append(fx.comment(body, user=ACTIONS_BOT, at=at(hours)))
    stops = friction.stops_of(unstick.lines(comments, ACTIONS_BOT))
    heading = dict((name, words) for words, name in friction.STEPS)["cannot_as_asked"]
    said = {(card, 0): [fx.comment(f"{heading}, and why:\n\n> Needs a split: two repositories.", user=ENGINE, at=at(hours + 1))]
            for card, _move, _why, hours in rows}
    stops = friction.with_evidence(stops, said, ENGINE)
    return [dict(s, at=doctor.iso(s["at"])) for s in stops]


class DeclineWithAWhyButAnUnknownMove(unittest.TestCase):
    """Round 3's review: a decline is unknown with no why or with a move the friction pass does not name
    (friction.decline_cause); the second is not a missing reason, so it is not answered by "write the reason"."""

    def ticket(self, rows):
        (finding,) = check(stops=ledger_declines(rows))
        return finding.ticket_body

    def test_a_recorded_why_with_a_move_the_pass_does_not_name(self):
        body = self.ticket([("app#1", "done", "Merged already.", 3), ("app#2", "done", "Merged already.", 2),
                            ("app#3", "look", "Read the lab.", 1)])
        accepted = section(body, "If accepted")
        self.assertIn("no decline move the friction pass knows: VECTOR's Unstick line has a why, and a move the pass does not "
                      "name: 3 ticket(s) (app#1, app#2, app#3)", accepted)
        self.assertNotIn("no decline reason", accepted)
        self.assertIn("teach the friction pass the decline move `done`, `look` (agentlib/friction.py `DECLINE_WORDS`", accepted)
        self.assertNotIn("make VECTOR's move write its reason", accepted)

    def test_a_line_with_no_why_still_asks_for_the_reason(self):
        stops = [decline(f"app#{n}", n, "cannot_as_asked", "needs_split", move="drop", why="") for n in (1, 2, 3)]
        (finding,) = check(stops=stops)
        accepted = section(finding.ticket_body, "If accepted")
        self.assertIn("no decline reason: VECTOR's Unstick line has no why: 3 ticket(s)", accepted)
        self.assertIn("make VECTOR's move write its reason on its Unstick line", accepted)
        self.assertNotIn("teach the friction pass", accepted)

    def test_the_two_gaps_are_counted_apart(self):
        stops = ledger_declines([("app#1", "done", "Merged already.", 4), ("app#2", "done", "Merged already.", 3)])
        stops += [decline("web#3", 2, "cannot_as_asked", "needs_split", move="drop", why="")]
        (finding,) = check(stops=stops)
        accepted = section(finding.ticket_body, "If accepted")
        self.assertIn("1. no decline move the friction pass knows", accepted)
        self.assertIn("2. no decline reason: VECTOR's Unstick line has no why: 1 ticket(s) (web#3)", accepted)
        self.assertIn("for the top gap (app#1, app#2): teach the friction pass the decline move `done`", accepted)


if __name__ == "__main__":
    unittest.main()
