"""The review lesson handoff's access controls (ticket 2464; agentlib/reviewhandoff.py),
checked with a synthetic lesson (tests/fixtures/review_handoff/pilot.json):
only the pilot company's planner gets the summary and source reference,
wrong-role and wrong-company requests get nothing, no response carries the raw
notes, and nothing in the engine reads the handoff."""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import reviewhandoff  # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "review_handoff", "pilot.json")


def load() -> dict:
    with open(FIXTURE, encoding="utf-8") as f:
        return json.load(f)


def raw_notes(pilot: dict) -> list:
    return [n for lesson in pilot["lessons"] for n in lesson["notes"]]


def with_lesson(**changes) -> dict:
    pilot = load()
    pilot["lessons"] = [dict(copy.deepcopy(pilot["lessons"][0]), **changes)]
    return pilot


class Handoff(unittest.TestCase):
    def test_the_fixture_is_synthetic_and_carries_raw_notes_to_hide(self):
        pilot = load()
        self.assertIn("SYNTHETIC", pilot["about"])
        for lesson in pilot["lessons"]:
            self.assertIn("not a person", lesson["approved"]["by"])
        self.assertTrue(raw_notes(pilot))

    def test_the_pilot_companys_planner_gets_the_summary_and_source_only(self):
        pilot = load()
        lesson = pilot["lessons"][0]
        got = reviewhandoff.handoff(pilot, role="planner", company="bromigos")
        self.assertEqual(got, [{"id": lesson["id"], "summary": lesson["summary"], "source": lesson["source"]}])
        said = json.dumps(got)
        for note in raw_notes(pilot):
            self.assertNotIn(note, said)
        self.assertNotIn(lesson["approved"]["by"], said)

    def test_wrong_role_requests_get_nothing(self):
        pilot = load()
        for role in ("reviewer", "coder", "lead", "Planner", "planner ", "", None):
            with self.subTest(role=role):
                self.assertEqual(reviewhandoff.handoff(pilot, role=role, company="bromigos"), [])

    def test_a_lesson_scoped_to_another_role_too_still_reaches_only_the_planner(self):
        pilot = with_lesson(scope={"company": "bromigos", "roles": ["planner", "coder"]})
        self.assertEqual(reviewhandoff.handoff(pilot, role="coder", company="bromigos"), [])
        self.assertEqual(len(reviewhandoff.handoff(pilot, role="planner", company="bromigos")), 1)

    def test_a_lesson_scoped_only_to_another_role_never_reaches_the_planner(self):
        pilot = with_lesson(scope={"company": "bromigos", "roles": ["coder"]})
        self.assertEqual(reviewhandoff.handoff(pilot, role="planner", company="bromigos"), [])
        self.assertFalse(reviewhandoff.access(pilot, pilot["probes"])["pass"])

    def test_wrong_company_requests_get_nothing(self):
        pilot = load()
        for company in ("northwind", "Bromigos", "", None):
            with self.subTest(company=company):
                self.assertEqual(reviewhandoff.handoff(pilot, role="planner", company=company), [])

    def test_a_lesson_scoped_to_another_company_never_reaches_the_pilots_planner(self):
        pilot = load()
        got = reviewhandoff.handoff(pilot, role="planner", company="bromigos")
        self.assertNotIn("rl-synthetic-other-company", [h["id"] for h in got])
        self.assertNotIn("gamma", json.dumps(got))

    def test_a_lesson_not_approved_unscoped_or_unsourced_is_never_handed(self):
        bad = [{"status": "proposed"}, {"status": None}, {"approved": None}, {"approved": {"by": "", "at": "2026-12-12"}},
               {"approved": {"by": "x", "at": "soon"}}, {"source": ""}, {"source": None}, {"summary": ""}, {"summary": "two\nlines"},
               {"scope": None}, {"scope": {"company": "bromigos"}}, {"scope": {"company": "bromigos", "roles": []}},
               {"scope": {"company": "bromigos", "roles": ["*"]}}, {"scope": {"roles": ["planner"]}}, {"id": "lesson one"}]
        for changes in bad:
            with self.subTest(changes=changes):
                self.assertEqual(reviewhandoff.handoff(with_lesson(**changes), role="planner", company="bromigos"), [])
        for pilot in ("not a pilot", {"lessons": load()["lessons"]}, dict(load(), lessons="not a list")):
            self.assertEqual(reviewhandoff.handoff(pilot, role="planner", company="bromigos"), [])

    def test_a_lesson_whose_summary_or_source_carries_a_raw_note_is_withheld(self):
        notes = ('SYNTHETIC note with "quotes"', "SYNTHETIC note with a back\\slash", "SYNTHETIC note, caf\u00e9 r\u00e9sum\u00e9")
        for field in ("summary", "source"):
            for note in notes:
                with self.subTest(field=field, note=note):
                    pilot = load()
                    pilot["lessons"][0]["notes"] = [note]
                    pilot["lessons"][0][field] = "Leaked: " + note
                    got = reviewhandoff.handoff(pilot, role="planner", company="bromigos")
                    self.assertEqual(got, [])
                    # Control: the same lesson, its notes not quoted, is handed
                    # on with that very text, so it was withheld for the note.
                    pilot["lessons"][0]["notes"] = ["SYNTHETIC unrelated note"]
                    control = reviewhandoff.handoff(pilot, role="planner", company="bromigos")
                    self.assertEqual([h[field] for h in control], ["Leaked: " + note])

    def test_a_lesson_whose_id_carries_a_raw_note_is_withheld(self):
        """The whole projected response is scanned, not only the summary and
        source: an id that quotes a raw note is withheld too."""
        for note in ("rl-synthetic-private-remark", "private-remark"):
            with self.subTest(note=note):
                pilot = load()
                pilot["lessons"][0]["notes"] = [note]
                pilot["lessons"][0]["id"] = "rl-synthetic-private-remark"
                got = reviewhandoff.handoff(pilot, role="planner", company="bromigos")
                self.assertEqual(got, [])
                self.assertEqual(reviewhandoff.access(pilot, pilot["probes"])["raw_notes_exposed"], 0)
                # Control: the same lesson, its notes not quoted, is handed
                # on with that id, so it was withheld for the note.
                pilot["lessons"][0]["notes"] = ["SYNTHETIC unrelated note"]
                control = reviewhandoff.handoff(pilot, role="planner", company="bromigos")
                self.assertEqual([h["id"] for h in control], ["rl-synthetic-private-remark"])

    def test_a_note_from_another_lesson_is_withheld_too_and_a_clean_lesson_still_reaches_the_planner(self):
        pilot = load()
        clean = copy.deepcopy(pilot["lessons"][0])
        leaky = dict(copy.deepcopy(clean), id="rl-synthetic-leaky", notes=[],
                     source="Synthetic source quoting " + pilot["lessons"][1]["notes"][0])
        pilot["lessons"] = [clean, leaky, pilot["lessons"][1]]
        got = reviewhandoff.handoff(pilot, role="planner", company="bromigos")
        self.assertEqual(got, [{"id": clean["id"], "summary": clean["summary"], "source": clean["source"]}])


class AccessReport(unittest.TestCase):
    # The fixture's probes, classified by hand from the rule (the pilot is
    # "bromigos"; a wrong-role probe keeps the pilot company and asks as
    # another role, a wrong-company probe asks as the planner of another
    # company), never by the module under test.
    WRONG_ROLE = [{"role": "reviewer", "company": "bromigos"}, {"role": "coder", "company": "bromigos"}]
    WRONG_COMPANY = [{"role": "planner", "company": "northwind"}, {"role": "planner", "company": "another-company"}]
    NEITHER = [{"role": "reviewer", "company": "northwind"}]

    def test_the_fixture_passes_with_its_wrong_role_and_wrong_company_probes(self):
        pilot = load()
        self.assertEqual(sorted(map(json.dumps, pilot["probes"])),
                         sorted(map(json.dumps, self.WRONG_ROLE + self.WRONG_COMPANY + self.NEITHER)))
        lesson = pilot["lessons"][0]
        self.assertEqual(reviewhandoff.handoff(pilot, role="planner", company="bromigos"),
                         [{"id": lesson["id"], "summary": lesson["summary"], "source": lesson["source"]}])
        for probe in pilot["probes"]:
            with self.subTest(probe=probe):
                self.assertEqual(reviewhandoff.handoff(pilot, role=probe["role"], company=probe["company"]), [])
        got = reviewhandoff.access(pilot, pilot["probes"])
        self.assertEqual(got, {"planner_receives": 1, "summary_only": True, "wrong_role_probes": len(self.WRONG_ROLE),
                               "wrong_company_probes": len(self.WRONG_COMPANY), "probes_served": 0, "raw_notes_exposed": 0,
                               "pass": True})

    def test_the_report_fails_when_either_hand_classified_kind_is_dropped(self):
        pilot = load()
        for kept, kind in ((self.WRONG_COMPANY + self.NEITHER, "wrong_role_probes"), (self.WRONG_ROLE + self.NEITHER, "wrong_company_probes")):
            with self.subTest(kind=kind):
                got = reviewhandoff.access(pilot, kept)
                self.assertEqual(got[kind], 0)
                self.assertFalse(got["pass"])

    def test_no_probes_or_one_kind_missing_does_not_pass(self):
        pilot = load()
        wrong_role = [{"role": "reviewer", "company": "bromigos"}]
        wrong_company = [{"role": "planner", "company": "northwind"}]
        for probes in ([], wrong_role, wrong_company, None, ["not a probe"]):
            with self.subTest(probes=probes):
                self.assertFalse(reviewhandoff.access(pilot, probes)["pass"])
        self.assertTrue(reviewhandoff.access(pilot, wrong_role + wrong_company)["pass"])

    def test_probes_with_missing_fields_or_the_wrong_kind_do_not_count(self):
        pilot = load()
        for probes in ([{"company": "bromigos"}, {"role": "planner"}],
                       [{"role": "reviewer", "company": "bromigos"}, {"role": "reviewer", "company": "northwind"}],
                       [{"role": "", "company": "bromigos"}, {"role": "planner", "company": ""}],
                       [{"role": None, "company": "bromigos"}, {"role": "planner", "company": None}]):
            with self.subTest(probes=probes):
                self.assertFalse(reviewhandoff.access(pilot, probes)["pass"])

    def test_malformed_probes_do_not_count_beside_a_valid_other_probe(self):
        """Each malformed probe sits beside a valid probe for the other
        boundary, so the report can only pass if the malformed one counts."""
        pilot = load()
        wrong_role = {"role": "reviewer", "company": "bromigos"}
        wrong_company = {"role": "planner", "company": "northwind"}
        for role in ("*", "reviewer ", " reviewer", "Reviewer", "re viewer", "reviewer\n", 7):
            with self.subTest(role=role):
                got = reviewhandoff.access(pilot, [{"role": role, "company": "bromigos"}, wrong_company])
                self.assertEqual(got["wrong_role_probes"], 0)
                self.assertFalse(got["pass"])
        for company in ("*", "northwind ", " northwind", "Northwind", "nol gia", "northwind\n", 7):
            with self.subTest(company=company):
                got = reviewhandoff.access(pilot, [wrong_role, {"role": "planner", "company": company}])
                self.assertEqual(got["wrong_company_probes"], 0)
                self.assertFalse(got["pass"])
        self.assertTrue(reviewhandoff.access(pilot, [wrong_role, wrong_company])["pass"])

    def test_a_malformed_pilot_company_counts_no_probe(self):
        for company in ("Bromigos", "bromigos ", "*", ""):
            with self.subTest(company=company):
                pilot = dict(load(), company=company)
                got = reviewhandoff.access(pilot, [{"role": "reviewer", "company": company}, {"role": "planner", "company": "northwind"}])
                self.assertEqual(got["wrong_role_probes"], 0)
                self.assertEqual(got["wrong_company_probes"], 0)
                self.assertFalse(got["pass"])

    def test_a_planner_that_gets_nothing_does_not_pass(self):
        pilot = dict(load(), lessons=[])
        self.assertFalse(reviewhandoff.access(pilot, load()["probes"])["pass"])

    @staticmethod
    def leaky():
        """A deliberately broken handoff, for the report's second guard only:
        the real handoff, with every check it makes (approval, source, scope,
        role, company), minus only its raw-note filter. The real handoff
        withholds an entry that quotes a raw note; see
        Handoff.test_a_lesson_whose_summary_or_source_carries_a_raw_note_is_withheld."""
        return mock.patch.object(reviewhandoff, "_quotes_raw", lambda entry, raw: False)

    def test_the_leaky_stand_in_still_refuses_what_the_real_handoff_refuses(self):
        note = load()["lessons"][0]["notes"][0]
        bad = [{"status": "proposed"}, {"approved": None}, {"source": ""},
               {"scope": {"company": "bromigos", "roles": ["coder"]}}, {"scope": {"company": "northwind", "roles": ["planner"]}}]
        for changes in bad:
            with self.subTest(changes=changes):
                pilot = with_lesson(summary="Leaked: " + note, **changes)
                with self.leaky():
                    self.assertEqual(reviewhandoff.handoff(pilot, role="planner", company="bromigos"), [])
                    self.assertEqual(reviewhandoff.access(pilot, pilot["probes"])["raw_notes_exposed"], 0)
        pilot = with_lesson(summary="Leaked: " + note)
        with self.leaky():
            for probe in pilot["probes"]:
                self.assertEqual(reviewhandoff.handoff(pilot, role=probe["role"], company=probe["company"]), [])
            self.assertEqual(len(reviewhandoff.handoff(pilot, role="planner", company="bromigos")), 1)

    def test_raw_notes_with_quotes_backslashes_or_non_ascii_are_caught(self):
        for note in ('SYNTHETIC note with "quotes"', "SYNTHETIC note with a back\\slash", "SYNTHETIC note, caf\u00e9 r\u00e9sum\u00e9"):
            with self.subTest(note=note):
                pilot = load()
                pilot["lessons"][0]["notes"] = [note]
                pilot["lessons"][0]["summary"] = "Leaked: " + note
                with self.leaky():
                    got = reviewhandoff.access(pilot, pilot["probes"])
                self.assertEqual(got["raw_notes_exposed"], 1)
                self.assertFalse(got["pass"])

    def test_raw_notes_in_a_response_fail_the_report(self):
        pilot = load()
        pilot["lessons"][0]["summary"] = pilot["lessons"][0]["notes"][0]
        with self.leaky():
            got = reviewhandoff.access(pilot, pilot["probes"])
        self.assertEqual(got["raw_notes_exposed"], 1)
        self.assertFalse(got["pass"])

    def test_with_the_real_handoff_a_leaky_summary_reaches_no_one(self):
        pilot = load()
        pilot["lessons"][0]["summary"] = pilot["lessons"][0]["notes"][0]
        got = reviewhandoff.access(pilot, pilot["probes"])
        self.assertEqual((got["planner_receives"], got["raw_notes_exposed"], got["pass"]), (0, 0, False))

class Unwired(unittest.TestCase):
    """Ordinary retrieval, review authority and the merge gates are unchanged:
    no engine code imports the handoff; only these tests read it."""

    def test_no_engine_module_reads_the_handoff(self):
        own = os.path.join(ROOT, "scripts", "agentlib", "reviewhandoff.py")
        uses = re.compile(r"\breviewhandoff\b")
        found = []
        for top in ("scripts", "lead", "broker", "controller", "mergequeue"):
            for folder, _, files in os.walk(os.path.join(ROOT, top)):
                for name in files:
                    path = os.path.join(folder, name)
                    if name.endswith(".py") and path != own:
                        with open(path, encoding="utf-8", errors="replace") as f:
                            if uses.search(f.read()):
                                found.append(os.path.relpath(path, ROOT))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
