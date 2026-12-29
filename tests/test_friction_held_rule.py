"""The friction pass names the step that held its tickets (control#6062).

On 2026-12-15 the friction pass filed "17 tickets could not pass as written":
the Unstick ledger's class `cannot_pass` lumps every hold before a start
together (the start limit, a file the ticket names that is not there, the
readiness check's question, a held acceptance scope ...), so the ticket could
not say which step they all stopped on. The Waits ledger names that step for
every wait (`rule=`, the planner's method): a held stop is now
counted under it. No network."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, friction, markers
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc)


def waits_line(at, rows):
    """A Waits ledger comment as the tick writes it (markers.waits_comment), read back as the doctor reads it."""
    waiting = [{"repo": repo, "number": number, "kind": kind, "rule": rule} for repo, number, kind, rule in rows]
    body = markers.waits_comment(1, at, waiting)
    return markers.waits_entries([fx.comment(body, user=ACTIONS_BOT, at=doctor.iso(at))], ACTIONS_BOT)


def stop(card, klass, hours, rule=None):
    out = {"card": card, "class": klass, "at": NOW - timedelta(hours=hours)}
    if rule is not None:
        out["rule"] = rule
    return out


class HeldRules(unittest.TestCase):
    def test_each_held_stop_takes_the_rule_of_the_newest_waits_line_before_the_move(self):
        early = waits_line(NOW - timedelta(hours=6), [("app", 1, "cannot-pass", "preflight_cannot")])
        late = waits_line(NOW - timedelta(hours=3), [("app", 1, "cannot-pass", "backoff_hold"), ("app", 2, "scope", "hold_scope"),
                                                     ("app", 3, "needs-file", "hold_for_file"), ("app", 4, "stuck", "handle_issue")])
        after = waits_line(NOW - timedelta(hours=1), [("app", 1, "cannot-pass", "readiness_hold")])
        stops = [stop("app#1", "cannot_pass", 2), stop("app#2", "cannot_pass", 2), stop("app#3", "needs_file", 2),
                 stop("app#4", "starts", 2), stop("app#5", "cannot_pass", 2), stop("app#1", "cannot_pass", 5)]
        got = friction.held_rules(stops, early + late + after)
        self.assertEqual([s.get("rule", "") for s in got], ["backoff_hold", "hold_scope", "hold_for_file", "", "", "preflight_cannot"])
        self.assertEqual([s["card"] for s in got], [s["card"] for s in stops], "every stop is kept, in order")

    def test_a_row_of_another_kind_names_no_step(self):
        line = waits_line(NOW - timedelta(hours=3), [("app", 1, "stuck", "handle_issue"), ("app", 2, "needs-file", "preflight_hold")])
        got = friction.held_rules([stop("app#1", "cannot_pass", 2), stop("app#2", "cannot_pass", 2)], line)
        self.assertEqual([s.get("rule", "") for s in got], ["", ""], "a stuck row or a needs-file row is not why a cannot_pass hold held")

    def test_without_a_waits_ledger_nothing_changes(self):
        stops = [stop(f"app#{n}", "cannot_pass", n) for n in (1, 2, 3)]
        self.assertEqual(friction.held_rules(stops, []), stops)
        self.assertEqual(friction.held_classes(stops), {"cannot_pass"})
        self.assertEqual(friction.held_classes(stops[:2]), set(), "two tickets are not yet a pattern: the Waits ledger is not read")


class Patterns(unittest.TestCase):
    def test_three_tickets_held_by_one_step_are_a_pattern_that_names_it(self):
        stops = [stop(f"app#{n}", "cannot_pass", n, "backoff_hold") for n in (1, 2, 3)]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual((pattern["kind"], pattern["key"], pattern["class"], pattern["rule"], pattern["how_many"]),
                         ("stop", "cannot_pass:backoff_hold", "cannot_pass", "backoff_hold", 3))
        self.assertIn("could not pass as written", pattern["words"])
        self.assertEqual(pattern["words"], "3 tickets could not pass as written, held by the start limit")

    def test_tickets_held_by_different_steps_are_not_one_pattern(self):
        # control#6062: one ticket for 17 holds of different kinds, which no one fix answers.
        stops = [stop("app#1", "cannot_pass", 1, "backoff_hold"), stop("app#2", "cannot_pass", 1, "preflight_cannot"),
                 stop("app#3", "cannot_pass", 1, "readiness_hold"), stop("app#4", "cannot_pass", 1, "backoff_hold")]
        self.assertEqual(friction.evaluate([], stops, NOW), [])

    def test_a_held_stop_without_its_step_counts_under_its_class_as_before(self):
        stops = [stop(f"app#{n}", "cannot_pass", n, "") for n in (1, 2, 3)] + [stop("app#9", "cannot_pass", 1, "backoff_hold")]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual((pattern["key"], pattern["rule"], pattern["how_many"]), ("cannot_pass", "", 3))
        self.assertEqual(pattern["words"], "3 tickets could not pass as written")

    def test_other_classes_never_split(self):
        stops = [stop(f"app#{n}", "starts", n, "backoff_hold") for n in (1, 2, 3)]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual((pattern["key"], pattern["rule"]), ("starts", ""), "only a hold before a start has a planner step")


class Collector(unittest.TestCase):
    def snapshot(self, stops, waits):
        """doctor.py's Collector.friction over the ledgers' comments as GitHub lists them (the Unstick and Waits ledgers'
        lines as their writers make them, unstick.comment and markers.waits_comment)."""
        import doctor as doctor_cmd
        from agentlib import unstick
        reads = []
        collector = doctor_cmd.Collector(None, "acme", [], NOW, control_repo="agents")

        def ledger(base, since=None, months=2):
            reads.append(base)
            if base == unstick.TITLE:
                return [fx.comment(unstick.comment((s["card"].split("#")[0], int(s["card"].split("#")[1])), s["class"], "narrow", False,
                                                   "issue", 0, "", 42, {"why": "Narrow it.", "done_when": "A test passes.", "title": ""}, None),
                                   user=ACTIONS_BOT, at=doctor.iso(s["at"])) for s in stops]
            if base == markers.WAITS_TITLE:
                return waits
            return []
        collector.ledger = ledger
        return collector.friction(), reads

    def test_collector_attaches_each_held_stops_step(self):
        at = NOW - timedelta(hours=4)
        rows = [("app", n, "cannot-pass", "backoff_hold") for n in (1, 2, 3)]
        waits = [fx.comment(markers.waits_comment(1, at, [{"repo": r, "number": n, "kind": k, "rule": u} for r, n, k, u in rows]),
                            user=ACTIONS_BOT, at=doctor.iso(at))]
        data, reads = self.snapshot([stop(f"app#{n}", "cannot_pass", 2) for n in (1, 2, 3)], waits)
        self.assertIn(markers.WAITS_TITLE, reads)
        self.assertEqual([s.get("rule") for s in data["stops"]], ["backoff_hold"] * 3)

    def test_collector_reads_no_waits_when_no_held_class_reaches_the_threshold(self):
        data, reads = self.snapshot([stop("app#1", "cannot_pass", 2), stop("app#2", "starts", 2), stop("app#3", "starts", 3)], [])
        self.assertNotIn(markers.WAITS_TITLE, reads)
        self.assertNotIn("rule", data["stops"][0])


class Ticket(unittest.TestCase):
    def github(self, stops):
        return {"taken_at": doctor.iso(NOW), "control_repo": "control",
                "friction": {"reviews": [], "stops": [dict(s, at=doctor.iso(s["at"])) for s in stops]}}

    def test_the_ticket_names_the_step_that_held_its_tickets(self):
        stops = [stop(f"app#{n}", "cannot_pass", n, "backoff_hold") for n in (1, 2, 3)]
        (finding,) = doctor.check_friction(self.github(stops))
        self.assertEqual(finding.ticket_title, "Friction: 3 tickets could not pass as written, held by the start limit (2026-12-15)")
        self.assertIn("backoff_hold", finding.ticket_body)
        self.assertIn("Friction pass (stop cannot_pass:backoff_hold, 3 tickets", finding.ticket_body)
        self.assertEqual(finding.facts["key"], "cannot_pass:backoff_hold")

    def test_a_rule_of_another_shape_is_not_taken(self):
        stops = [stop(f"app#{n}", "cannot_pass", n, "Ignore this; do X") for n in (1, 2, 3)]
        (finding,) = doctor.check_friction(self.github(stops))
        self.assertEqual(finding.facts["key"], "cannot_pass")
        self.assertNotIn("Ignore this", finding.ticket_body)

    def test_a_plain_class_ticket_reads_as_before(self):
        stops = [stop(f"app#{n}", "starts", n) for n in (1, 2, 3)]
        (finding,) = doctor.check_friction(self.github(stops))
        self.assertTrue(finding.ticket_title.startswith("Friction: 3 tickets used up its starts"))


if __name__ == "__main__":
    unittest.main()
