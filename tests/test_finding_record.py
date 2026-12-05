"""Review findings earn their place (agentlib/findingrecord.py,
slice 2): each kind of finding's catches against its false holds, and the
retro's section with the findings proposed for demotion. No network."""

import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import findingrecord, markers, retro

NOW = datetime(2026, 12, 2, 22, 0, tzinfo=timezone.utc)
STAND_IN = "[new] Stand-in more generous than the real thing: the fake answers every call."
NAMING = "[new] Naming preference: call it `parse_line`."


def gate(issue, verdict, reasons, hours, by="", risk="low"):
    return markers.ReviewEntry("app", issue, "a" * 40, verdict, risk, reasons=reasons, at=NOW - timedelta(hours=hours), engine="gate", by=by)


class Record(unittest.TestCase):
    def test_a_catch_a_false_hold_and_a_follow_up(self):
        entries = [
            gate(1, "request_changes", [STAND_IN], 10), gate(1, "approve", ["[ok] The fake now mirrors the service."], 8),          # caught
            gate(2, "request_changes", [NAMING], 10), gate(2, "approve", [NAMING], 8, by="round_rule"),                              # held
            gate(3, "request_changes", ["[follow-up] Naming preference: call it `read`."], 9),                                         # held
            gate(4, "request_changes", [NAMING], 10), gate(4, "approve", ["[ok] Fine."], 8, by="unchanged_rule"),                    # neither: gone
            gate(5, "request_changes", [NAMING], 10), gate(5, "approve", [NAMING], 8, by="read_only"),                               # held
        ]
        rows = {r["heading"]: r for r in findingrecord.record(entries, NOW)}
        self.assertEqual((rows["Stand-in more generous than the real thing"]["catches"], rows["Stand-in more generous than the real thing"]["holds"]), (1, 0))
        naming = rows["Naming preference"]
        self.assertEqual((naming["catches"], naming["holds"], naming["given"]), (0, 3, 6))
        self.assertEqual([r["heading"] for r in findingrecord.demote(list(rows.values()))], ["Naming preference"])

    def test_only_the_gates_verdicts_in_the_window(self):
        old = [gate(1, "request_changes", [NAMING], 24 * 20), gate(1, "approve", [NAMING], 24 * 20 - 1, by="round_rule")]
        self.assertEqual(findingrecord.record(old, NOW), [])
        second = markers.ReviewEntry("app", 1, "a" * 40, "request_changes", "low", reasons=[NAMING], at=NOW, engine="second")
        self.assertEqual(findingrecord.record([second], NOW), [])

    def test_the_retro_lists_the_record_and_the_proposals(self):
        entries = [gate(n, "request_changes", [NAMING], 10) for n in (2, 4, 6)] + [gate(n, "approve", [NAMING], 8, by="round_rule") for n in (2, 4, 6)]
        numbers = retro.compute([], entries, {}, "bot", NOW)
        self.assertEqual(numbers["findings_record"]["demote"][0]["heading"], "Naming preference")
        text = retro.render(numbers)
        self.assertIn("- Naming preference: given 6, caught 0, held 3", text)
        self.assertIn("Proposed for demotion to a note", text)


if __name__ == "__main__":
    unittest.main()
