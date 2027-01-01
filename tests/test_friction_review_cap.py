"""The friction pass groups review_cap stops by the reviewer findings they repeat (control#7158).

On 2026-12-27 the shift doctor filed "5 tickets used up its reviews"
(control#4379, control#5589, control#5874, control#6384, control#6399) and said
"One fix answers them all" with nothing but the shared outcome to show for it.
VECTOR narrowed the ticket: the five stops share an outcome, not a cause. Now
each review_cap stop keeps its ticket and the reviewer's findings recorded for
it on the Reviews ledger; the stops are grouped by the findings repeated across
them, and a ticket whose findings no other shares (unrelated) or with none
recorded (missing) is listed apart. The review cap itself is not touched.
No network."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import config, doctor, friction, markers, unstick

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
FIVE = ("control#4379", "control#5589", "control#5874", "control#6384", "control#6399")
STAND_IN = "[new, medium] Stand-in more generous than the real thing: the fake answers every call."
REPORT = "[new, medium] Report does not match what ran: the body says tests ran."
SWALLOWED = "[new, low] Swallowed error: the except passes."
ALONE = "[new, low] Wrong file mode: the script lost its executable bit."


def verdict(card, reasons, hours):
    repo, number = card.split("#")
    return markers.ReviewEntry(repo, int(number), "a" * 40, "request_changes", "medium", reasons=reasons, at=NOW - timedelta(hours=hours))


def five():
    """The five of the issue: three repeat the stand-in finding, two of them the report one too; control#6384's one finding no
    other ticket has; control#6399 has no verdict with a finding on the Reviews ledger (its reviews only checked out)."""
    entries = [verdict("control#4379", [STAND_IN, REPORT], 20), verdict("control#4379", [STAND_IN], 10),
               verdict("control#5589", [STAND_IN, REPORT], 18),
               verdict("control#5874", [STAND_IN, SWALLOWED], 16),
               verdict("control#6384", [ALONE], 14),
               verdict("control#6399", ["[ok] The parser checks out."], 12)]
    stops = [{"card": card, "class": "review_cap", "at": NOW - timedelta(hours=5 - n)} for n, card in enumerate(FIVE)]
    return friction.reviews_of(entries), stops


class Grouping(unittest.TestCase):
    def pattern(self):
        reviews, stops = five()
        (pattern,) = [p for p in friction.evaluate(reviews, stops, NOW) if p["kind"] == "stop"]
        return pattern

    def test_five_review_cap_stops_keep_every_ticket_id(self):
        pattern = self.pattern()
        self.assertEqual((pattern["key"], pattern["class"], pattern["how_many"], pattern["count"]), ("review_cap", "review_cap", 5, 5))
        self.assertEqual(pattern["every"], sorted(FIVE))
        self.assertEqual([e["card"] for e in pattern["each"]], list(FIVE), "one row a stop, oldest first, none left out")

    def test_they_are_grouped_by_the_findings_repeated_across_them_most_tickets_first(self):
        repeated = self.pattern()["repeated"]
        self.assertEqual([(g["finding"], g["tickets"]) for g in repeated],
                         [("Stand-in more generous than the real thing", ["control#4379", "control#5589", "control#5874"]),
                          ("Report does not match what ran", ["control#4379", "control#5589"])])
        self.assertEqual(repeated[0]["count"], 4, "control#4379 was told it twice")

    def test_unrelated_and_missing_findings_are_told_apart(self):
        pattern = self.pattern()
        self.assertEqual(pattern["unrelated"], ["control#6384"], "its one finding no other capped ticket has")
        self.assertEqual(pattern["missing"], ["control#6399"], "no finding recorded for it")
        each = {e["card"]: e for e in pattern["each"]}
        self.assertEqual(each["control#5874"]["alone"], ["Swallowed error"], "a finding only it has is kept on its row")
        self.assertEqual(each["control#6399"]["findings"], [])
        self.assertTrue(pattern["unknown"])
        self.assertNotIn("control#6384", {t for g in pattern["repeated"] for t in g["tickets"]})
        self.assertNotIn("control#6399", {t for g in pattern["repeated"] for t in g["tickets"]})

    def test_a_finding_after_the_stop_or_on_another_ticket_is_not_its_evidence(self):
        reviews, stops = five()
        reviews += friction.reviews_of([verdict("control#6399", [STAND_IN], 0), verdict("control#9999", [ALONE], 3)])
        (pattern,) = [p for p in friction.evaluate(reviews, stops, NOW) if p["kind"] == "stop"]
        self.assertEqual(pattern["missing"], ["control#6399"], "the verdict came after its stop")
        self.assertEqual(pattern["unrelated"], ["control#6384"], "control#9999 is not a capped ticket")

    def test_the_lab_models_groups_join_two_wordings_of_one_finding(self):
        reviews, stops = five()
        reviews = [r for r in reviews if r["issue"] != 6384] + friction.reviews_of([verdict("control#6384", [SWALLOWED.replace("Swallowed error",
                                                                                                                   "Error swallowed")], 14)])
        clusters = [{"label": "Swallowed error", "headings": ["Swallowed error", "Error swallowed"]}]
        (pattern,) = [p for p in friction.evaluate(reviews, stops, NOW, clusters=clusters) if p["kind"] == "stop"]
        self.assertIn(("Swallowed error", ["control#5874", "control#6384"]), [(g["finding"], g["tickets"]) for g in pattern["repeated"]])
        self.assertEqual(pattern["unrelated"], [])


class Ticket(unittest.TestCase):
    def finding(self, reviews, stops):
        github = {"taken_at": doctor.iso(NOW), "control_repo": "agents",
                  "friction": {"reviews": [dict(r, at=doctor.iso(r["at"])) for r in reviews],
                               "stops": [dict(s, at=doctor.iso(s["at"])) for s in stops]}}
        (finding,) = [f for f in doctor.check_friction(github) if f.facts["kind"] == "stop"]
        return finding

    def test_the_ticket_lists_every_stop_by_its_findings_and_claims_no_one_fix(self):
        finding = self.finding(*five())
        body = finding.ticket_body
        for card in FIVE:
            self.assertIn(f"- {card} (", body, "every capped ticket has its row")
        self.assertIn("## Repeated findings", body)
        self.assertIn("1. \"Stand-in more generous than the real thing\": 3 ticket(s), 4 time(s) (control#4379, control#5589, control#5874)", body)
        unrelated = body.split("## Unrelated findings")[1].split("## ")[0]
        self.assertIn("- control#6384: \"Wrong file mode\"", unrelated)
        self.assertEqual(unrelated.count("\n- "), 1)
        missing = body.split("## No finding recorded")[1].split("## ")[0]
        self.assertEqual([line for line in missing.splitlines() if line.startswith("- ")], ["- control#6399"])
        self.assertNotIn("One fix answers them all", body, "an outcome they share is not a cause")
        self.assertNotIn("the fake answers every call", body, "never a finding's own text")
        self.assertIn("\"Stand-in more generous than the real thing\"", body.split("## If accepted")[1].split("## If declined")[0])
        self.assertEqual(finding.facts, {"kind": "stop", "key": "review_cap", "day": "2026-12-27"}, "the same fingerprint as before")

    def test_one_finding_on_every_ticket_is_the_one_cause_it_names(self):
        stops = [{"card": card, "class": "review_cap", "at": NOW - timedelta(hours=1)} for card in FIVE[:3]]
        reviews = friction.reviews_of([verdict(card, [STAND_IN], 4) for card in FIVE[:3]])
        body = self.finding(reviews, stops).ticket_body
        self.assertIn("Every one was told the same finding", body)
        self.assertNotIn("## Unrelated findings", body)
        self.assertNotIn("## No finding recorded", body)


class CapUnchanged(unittest.TestCase):
    """The engine's review cap is as it was. Its value in this business's business.yml is that business's own, held in
    tests/test_this_business.py alone (tests/test_workflows.py NothingBusinessSpecific): a copy for another business runs
    this module too, with its own business.yml."""

    def test_the_review_cap_and_its_stop_are_as_they_were(self):
        self.assertEqual(config.LIMIT_DEFAULTS["max_reviews_per_ticket"], 6)
        self.assertEqual(config.LIMIT_RANGES["max_reviews_per_ticket"], (1, 50))
        self.assertIn("review_cap", unstick.CLASSES)
        self.assertEqual(friction.STOP_WORDS["review_cap"], "used up its reviews")

    def test_the_friction_pass_reads_no_cap_and_never_asks_to_change_it(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "scripts", "agentlib", "friction.py"), encoding="utf-8") as f:
            self.assertNotIn("max_reviews_per_ticket", f.read(), "the grouping reads the Reviews ledger, never the cap")
        reviews, stops = five()
        github = {"taken_at": doctor.iso(NOW), "control_repo": "agents",
                  "friction": {"reviews": [dict(r, at=doctor.iso(r["at"])) for r in reviews],
                               "stops": [dict(s, at=doctor.iso(s["at"])) for s in stops]}}
        (finding,) = [f for f in doctor.check_friction(github) if f.facts["kind"] == "stop"]
        self.assertIn("the review cap itself stays as it is", finding.ticket_body.split("## If accepted")[1].split("## If declined")[0])


class DecisionReady(unittest.TestCase):
    """As every other friction ticket since control#7147 (tests/test_friction_decision_ready.py): one corrective action, the
    one the evidence points at, and a Done when a run can check."""

    def body(self):
        reviews, stops = five()
        github = {"taken_at": doctor.iso(NOW), "control_repo": "agents",
                  "friction": {"reviews": [dict(r, at=doctor.iso(r["at"])) for r in reviews],
                               "stops": [dict(s, at=doctor.iso(s["at"])) for s in stops]}}
        (finding,) = [f for f in doctor.check_friction(github) if f.facts["kind"] == "stop"]
        return finding.ticket_body

    def test_one_action_from_the_finding_most_of_them_repeat(self):
        accepted = self.body().split("## If accepted\n\n")[1].split("\n\n## ")[0]
        for card in FIVE:
            self.assertIn(card, accepted, "the breakdown reads every capped ticket")
        self.assertIn("ranked breakdown by cause", accepted)
        self.assertIn("one corrective action", accepted)
        self.assertIn("the writers of control#4379, control#5589, control#5874 lacked", accepted)
        self.assertIn("never by loosening", accepted)
        self.assertIn("with no finding recorded are read before they are counted in any cause", accepted)
        for menu in ("or file the fix as a builder's ticket", "; or, when the finding is wrong", "or an engine fix"):
            self.assertNotIn(menu, accepted)

    def test_its_done_when_is_a_check_a_run_can_make(self):
        done = self.body().split("## Done when\n\n")[1].split("\n\n")[0]
        self.assertNotIn("for a week", done)
        self.assertIn("ranked breakdown by cause", done)
        self.assertIn("adds a test", done)


class Others(unittest.TestCase):
    def test_other_stops_carry_no_finding_grouping(self):
        reviews, stops = five()
        (pattern,) = [p for p in friction.evaluate(reviews, [dict(s, **{"class": "starts"}) for s in stops], NOW) if p["kind"] == "stop"]
        self.assertNotIn("repeated", pattern)
        self.assertNotIn("each", pattern)


if __name__ == "__main__":
    unittest.main()
