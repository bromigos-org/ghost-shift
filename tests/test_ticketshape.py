"""The one ticket shape (agentlib/ticketshape.py): what a ghost, a reviewer,
the roadmap planner and the schedules write, held to its fields, and its
optional fields held to the tracker's real catalog."""

import os
import tempfile
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import ticketshape


def ticket(**over):
    entry = {"title": "Parser drops the last line of a file", "why": "parse() stops one line early.", "acceptance": "A test parses a file without a final newline.",
             "kind": "fix", "repo": "app", "size": 30, "evidence": ["src/parser.py:41", "src/parser.py:40-44", "https://example.com/a/b", "app#12", "OPS-7"]}
    entry.update(over)
    return entry


FULL = dict(paths=["src/parser.py"], goal="O1", module="Engine", labels=["kind:bug", "company:bromigos"], estimate="S", parent="OPS-3", blocked_by=["OPS-4", "app#9"],
            due="2026-12-15", cycle="next", assignee="fandroid")
CATALOG = {"modules": ["Engine", "Watch"], "labels": ["kind:bug", "company:bromigos", "needs-owner"], "estimates": ["S", "M", "L", "XL"],
           "refs": ["OPS-3", "OPS-4", "app#9"], "roster": ["fandroid", "coder", "reviewer"]}


class Shape(unittest.TestCase):
    def test_every_field_with_its_type(self):
        made, why, notes = ticketshape.check(ticket(**FULL), goal_ids={"G1", "O1"})
        self.assertEqual((why, notes), ("", []))
        self.assertEqual({k: made[k] for k in FULL}, FULL)
        self.assertEqual(set(made), set(ticketshape.REQUIRED + ticketshape.OPTIONAL), "a text field is carried only when set")

    def test_the_person_facing_fields(self):
        """docs/ticket-style.md: what this is, if accepted, if declined, size
        and risk, and an owner's decision; plain text, each held to its
        limits; one of another shape is left out with a note, never the
        ticket (the style check and the rewrite pass deal with a missing one)."""
        person = {"what": "The lab console's tests wait a fixed time and hope.", "if_accepted": "A ghost makes them wait for the app instead.",
                  "if_declined": "Builds keep failing at random now and then.", "risk": "Medium, test files only.",
                  "question": "Will you grant the app two permissions?", "options": [{"choice": "Grant both", "leads_to": "Stop works."},
                                                                                       {"choice": "Not now", "leads_to": "Stop waits."}],
                  "recommendation": "Grant both.", "start": "The settle() helper.", "not_in_scope": "Product code."}
        made, why, notes = ticketshape.check(ticket(**person))
        self.assertEqual((why, notes), ("", []))
        self.assertEqual({k: made[k] for k in person}, person)
        made, why, notes = ticketshape.check(ticket(what="short", options=[{"choice": "Only one", "leads_to": "x"}], question="Two\nlines here?"))
        self.assertEqual(why, "")
        self.assertFalse({"what", "options", "question"} & set(made))
        self.assertEqual(len(notes), 3)
        self.assertIsNotNone(ticketshape.check(ticket())[0], "a ticket without them is still a ticket here")

    def test_the_required_fields(self):
        for key in ticketshape.REQUIRED:
            entry = ticket()
            del entry[key]
            self.assertIsNone(ticketshape.check(entry)[0], key)
        bad = {"title": "short", "why": "", "acceptance": "x" * 501, "kind": "Fix It", "repo": "../app", "size": 0, "evidence": []}
        for key, value in bad.items():
            self.assertIsNone(ticketshape.check(ticket(**{key: value}))[0], key)
        for citation in ("src/parser.py", "http://plain/x", "app#0", "ops-1", "x" * 301):
            self.assertIsNone(ticketshape.check(ticket(evidence=[citation]))[0], citation)
        self.assertEqual(ticketshape.check(ticket(evidence="src/parser.py:41"))[0]["evidence"], ["src/parser.py:41"], "one string is a list of one")
        self.assertIn("unknown key", ticketshape.check(ticket(owner="bob"))[1])

    def test_a_malformed_optional_field_is_left_out_with_a_note(self):
        bad = dict(paths=["*" * 300], goal="Q9", module="two\nlines", labels=["a"] * 2, estimate="XXL", parent="nope", blocked_by=["OPS-1"] * 6,
                   due="2026-13-01", cycle="later", assignee="Not A Ghost")
        made, why, notes = ticketshape.check(ticket(**bad))
        self.assertEqual(why, "")
        self.assertEqual(len(notes), len(bad))
        self.assertEqual({k: made[k] for k in bad}, {k: v for k, v in ticketshape.normal().items()})

    def test_a_goal_must_be_one_goals_md_has(self):
        self.assertEqual(ticketshape.check(ticket(goal="O9"), goal_ids={"O1"})[0]["goal"], "")
        self.assertEqual(ticketshape.check(ticket(goal="O9"), goal_ids=None)[0]["goal"], "O9", "no goals.md: the shape only")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "goals.md")
            with open(path, "w") as handle:
                handle.write('---\nstatus: draft\nowner: alice\nquarter: 2026-Q4\nreviewed: "2026-11-29"\n---\n# Goals\n\n## North star\n- G1: Ship it.\n\n'
                             "## Objectives\n- O1 (G1): Do it. Check: it is done.\n\n## Non-goals\n\n## Standing priorities\n- P1: Safety holds.\n")
            self.assertEqual(ticketshape.goal_ids(path), {"G1", "O1"})
            self.assertIsNone(ticketshape.goal_ids(os.path.join(tmp, "missing.md")))

    def test_a_reviewers_finding_is_for_the_repository_under_review(self):
        entry = ticket()
        del entry["repo"]
        self.assertEqual(ticketshape.check(entry, repo="app")[0]["repo"], "app")
        self.assertIsNone(ticketshape.check(ticket(), repo="app")[0])


class Catalog(unittest.TestCase):
    def test_what_the_tracker_has_stays(self):
        made = ticketshape.check(ticket(**FULL))[0]
        kept, notes = ticketshape.apply_catalog(made, CATALOG)
        self.assertEqual((kept, notes), (made, []))

    def test_what_it_does_not_have_is_dropped_and_said_never_invented(self):
        made = ticketshape.check(ticket(**dict(FULL, module="Moon", labels=["kind:bug", "made-up"], parent="OPS-99", blocked_by=["OPS-4", "OPS-98"],
                                               assignee="nobody")))[0]
        kept, notes = ticketshape.apply_catalog(made, CATALOG)
        self.assertEqual((kept["module"], kept["labels"], kept["parent"], kept["blocked_by"], kept["assignee"]), ("", ["kind:bug"], "", ["OPS-4"], ""))
        self.assertEqual(len(notes), 5)
        self.assertTrue(any("'made-up'" in note for note in notes))
        self.assertEqual(ticketshape.apply_catalog(dict(made, assignee="ghosts"), CATALOG)[0]["assignee"], "ghosts", "any ghost is always known")
        self.assertEqual(ticketshape.apply_catalog(dict(made, estimate="XL"), dict(CATALOG, estimates=["1", "2"]))[0]["estimate"], "")

    def test_without_a_catalog_the_tracker_only_fields_go(self):
        made = ticketshape.check(ticket(**FULL))[0]
        kept, notes = ticketshape.apply_catalog(made, None)
        self.assertEqual((kept["module"], kept["labels"], kept["estimate"], kept["parent"], kept["blocked_by"], kept["cycle"]), ("", [], "", "", [], ""))
        self.assertEqual((kept["goal"], kept["due"], kept["assignee"], kept["paths"]), ("O1", "2026-12-15", "fandroid", ["src/parser.py"]))
        self.assertEqual(len(notes), 6)


if __name__ == "__main__":
    unittest.main()
