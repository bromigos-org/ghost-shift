"""The schema of a shift-doctor proposal export and its check (ticket 4405,
control#6449; scripts/doctor_export_check.py).

The exports checked here are made by the real producer,
scripts/doctor_overlaps.py `collect` and `label`: over the hand-made digests
fixture (tests/fixtures/doctor/past-digests.json) and over a digest whose
receipt the doctor's own renderer wrote from findings its real checks make
(test_doctor_proposals.real_findings). So the schema is held to what an
authorized agent's export really looks like, and every refusal below starts
from one that holds. Fixtures, never historical evidence (CR-65)."""

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)
import doctor_export_check as C
import doctor_overlaps
from agentlib import doctor

import test_doctor_proposals

HERE = os.path.dirname(__file__)
EXPORT = os.path.join(HERE, "fixtures", "doctor", "past-proposals-export.json")
DIGESTS = os.path.join(HERE, "fixtures", "doctor", "past-digests.json")
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
# Built here, never written whole in a file: a GitHub token's shape (agentlib/scrub.py).
TOKEN_SHAPE = "".join(["gh", "p_", "Zq7" * 12])


def fixture():
    with open(EXPORT, encoding="utf-8") as handle:
        return json.load(handle)


def made(labelled=True):
    """The digests fixture through `collect`, and `label` as a labeller would."""
    export, _ = doctor_overlaps.collect(doctor_overlaps.read_digests(DIGESTS), "tester", NOW)
    if labelled:
        doctor_overlaps.label(export, "control#9001", [["flakes:9001:1", "preempted:9001:2"], ["no_checks:9001:5", "no_checks:9001:6"]], "labeller", NOW)
        doctor_overlaps.label(export, "control#9002", [["stranded_runs:9002:1", "flakes:9002:2"]], "labeller", NOW)
        doctor_overlaps.label(export, "control#9004", [], "labeller", NOW)
    return export


def case(export, case_id="control#9001"):
    return next(c for c in export["cases"] if c["id"] == case_id)


class Holds(unittest.TestCase):
    def test_the_provided_fixture_holds(self):
        self.assertEqual(C.check(fixture(), labelled=True), [])

    def test_the_fixture_is_what_collect_and_label_make(self):
        mine, theirs = fixture(), made()
        for doc in (mine, theirs):
            for key in ("about", "collected_by", "collected_at"):
                doc.pop(key)
            for item in doc["cases"]:
                item.pop("labelled_by"), item.pop("labelled_at")
        self.assertEqual(mine, theirs)

    def test_an_export_from_the_real_renderer_holds(self):
        found = test_doctor_proposals.real_findings()
        receipt = doctor.render_receipt(found, "act", {f.key: f"Done: {f.action}." for f in found}, ["a problem line"])
        export, problems = doctor_overlaps.collect([test_doctor_proposals.digest(6444, receipt)], "tester", NOW)
        self.assertEqual(problems, [])
        actions = {f["action"] for f in case(export, "control#6444")["findings"]}
        self.assertEqual(actions, {"rerun", "cancel", "rearm"}, "a rerun, a cancel and a rearm are each held to the schema")
        self.assertEqual(C.check(export), [])
        self.assertEqual(C.check(export, labelled=True), ["case control#6444: not labelled yet, so the replay refuses it"])

    def test_an_unlabelled_export_holds_until_the_replay_needs_labels(self):
        export = made(labelled=False)
        self.assertEqual(C.check(export), [])
        self.assertEqual(len(C.check(export, labelled=True)), 3)

    def test_what_the_check_accepts_the_replay_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "export.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(made(), handle)
            self.assertEqual(len(doctor_overlaps.load(path)), 3)


class Refuses(unittest.TestCase):
    def refused(self, change, said, labelled=False):
        export = made()
        change(export)
        problems = C.check(export, labelled=labelled)
        self.assertTrue(any(said in line for line in problems), problems)

    def test_another_format(self):
        self.refused(lambda e: e.update(format="shift-doctor-proposals/2"), ".format: 'shift-doctor-proposals/1' was expected")

    def test_an_unknown_field_on_a_proposal(self):
        self.refused(lambda e: case(e)["findings"][0].update(ticket_body="more text"), "Additional properties are not allowed ('ticket_body'")

    def test_an_unknown_field_on_a_case(self):
        self.refused(lambda e: case(e).update(customer="x"), "Additional properties are not allowed ('customer'")

    def test_a_proposal_that_is_no_correction(self):
        self.refused(lambda e: case(e)["findings"][0].update(action="ticket"), ".findings[0].action")

    def test_a_proposal_with_no_source_reference(self):
        self.refused(lambda e: case(e)["sources"].pop("flakes:9001:1"), "the proposal flakes:9001:1 has no source reference")

    def test_a_source_reference_with_no_line(self):
        self.refused(lambda e: case(e)["sources"]["flakes:9001:1"].pop("line"), "'line' is a required property")

    def test_a_source_in_another_digest(self):
        self.refused(lambda e: case(e)["sources"]["flakes:9001:1"].update(url="https://github.com/acme/agents/issues/9002"),
                     "the source of flakes:9001:1 is not the case's digest")

    def test_an_inexact_source_says_why(self):
        self.refused(lambda e: case(e)["sources"]["no_checks:9001:5"].pop("why_not_exact"), "'why_not_exact' is a required property")

    def test_a_rearm_of_a_file_that_is_no_workflow(self):
        found = test_doctor_proposals.real_findings()
        receipt = doctor.render_receipt(found, "act", {f.key: f"Done: {f.action}." for f in found}, [])
        export, _ = doctor_overlaps.collect([test_doctor_proposals.digest(6444, receipt)], "tester", NOW)
        rearm = next(f for f in case(export, "control#6444")["findings"] if f["action"] == "rearm")
        self.assertEqual(C.check(export), [])
        rearm["rearm"]["path"] = "scripts/heartbeat.yml"
        self.assertIn(f"case control#6444: {rearm['key']} rearms a file that is no workflow", C.check(export))

    def test_a_key_twice(self):
        def twice(export):
            item = case(export)
            item["findings"].append(copy.deepcopy(item["findings"][0]))
        self.refused(twice, "the key flakes:9001:1 is not unique")

    def test_an_overlap_label_naming_no_proposal_of_the_case(self):
        self.refused(lambda e: case(e)["known_overlaps"].append(["flakes:9001:3", "flakes:9001:9"]),
                     "an overlap label names flakes:9001:9, which is no proposal of it")

    def test_a_proposal_in_two_overlap_labels(self):
        self.refused(lambda e: case(e)["known_overlaps"].append(["flakes:9001:1", "flakes:9001:3"]), "flakes:9001:1 is in two overlap labels")

    def test_an_overlap_label_of_one(self):
        self.refused(lambda e: case(e)["known_overlaps"].append(["flakes:9001:3"]), "is too short")

    def test_a_labelled_case_names_its_labeller(self):
        self.refused(lambda e: case(e).pop("labelled_by"), "'labelled_by' is a required property")

    def test_an_unlabelled_case_carries_no_overlap_label(self):
        self.refused(lambda e: case(e).update(labelled=False), ".cases[0]")


class Sensitive(unittest.TestCase):
    def refused(self, change, said, secret):
        export = made()
        change(export)
        problems = C.check(export)
        self.assertIn(said, problems)
        self.assertFalse(any(secret in line for line in problems), "the value is never repeated")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "export.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(export, handle)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(C.main([path]), 1)
        self.assertNotIn(secret, out.getvalue() + err.getvalue())

    def test_a_credential_in_the_evidence(self):
        self.refused(lambda e: case(e)["findings"][0]["evidence"].append(f"the log said {TOKEN_SHAPE}"),
                     ".cases[0].findings[0].evidence[2]: holds a credential shape", TOKEN_SHAPE)

    def test_a_password_in_a_link(self):
        self.refused(lambda e: case(e)["findings"][1].update(summary="pulled from https://bot:hunter2pass@registry.example.net/v2"),
                     ".cases[0].findings[1].summary: holds a credential shape", "hunter2pass")

    def test_a_credential_in_a_key(self):
        self.refused(lambda e: case(e)["sources"].update({TOKEN_SHAPE: dict(case(e)["sources"]["flakes:9001:1"])}),
                     ".cases[0].sources.[REDACTED_GITHUB_TOKEN]: holds a credential shape", TOKEN_SHAPE)

    def test_an_email_address(self):
        self.refused(lambda e: case(e)["findings"][2].update(title="app: CI failed for jane.doe@example.com"),
                     ".cases[0].findings[2].title: holds an email address", "jane.doe@example.com")

    def test_a_phone_number(self):
        self.refused(lambda e: case(e, "control#9002")["findings"][0]["evidence"].append("call the customer on (555) 014-2368"),
                     ".cases[1].findings[0].evidence[2]: holds a phone number", "014-2368")

    def test_run_ids_dates_and_commits_are_not_customer_data(self):
        export = made()
        case(export)["findings"][0]["evidence"].append("run 20512345678 on 2026-12-21 at abababababab, attempt 2 of 3")
        self.assertEqual(C.sensitive(export), [])


class SchemaReader(unittest.TestCase):
    """The standard-library reader of SCHEMA against jsonschema itself (scripts/mcp-requirements.txt), where installed."""

    def documents(self):
        good = made()
        yield good
        for change in (lambda e: e.update(format="x"), lambda e: case(e)["findings"][0].update(ticket_body="t"),
                       lambda e: case(e)["findings"][0].update(action="ticket"), lambda e: case(e)["sources"]["flakes:9001:1"].pop("line"),
                       lambda e: case(e)["sources"]["no_checks:9001:5"].pop("why_not_exact"),
                       lambda e: case(e)["sources"]["flakes:9001:1"].update(why_not_exact="w"),
                       lambda e: case(e)["known_overlaps"].append(["flakes:9001:3"]), lambda e: case(e).pop("labelled_by"),
                       lambda e: case(e).update(labelled=False), lambda e: case(e)["findings"][0]["rerun"].update(run_id=True),
                       lambda e: case(e)["findings"][0]["rerun"].update(cancel=False), lambda e: case(e).update(findings=[]),
                       lambda e: case(e)["source"].update(created_at=""), lambda e: e.update(digests_read=-1),
                       lambda e: e.update(collected_by=""), lambda e: case(e)["known_overlaps"].append(["a", "a"])):
            export = made()
            change(export)
            yield export

    def test_it_agrees_with_jsonschema(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema is not installed here; CI's test venv has it (scripts/mcp-requirements.txt)")
        validator = jsonschema.Draft202012Validator(C.SCHEMA)
        jsonschema.Draft202012Validator.check_schema(C.SCHEMA)
        for document in self.documents():
            theirs = sorted((list(e.absolute_path), e.message) for e in validator.iter_errors(document))
            mine = sorted((where, why) for where, why in C.schema_errors(document, C.SCHEMA))
            self.assertEqual(bool(theirs), bool(mine), (theirs, mine))
            self.assertEqual({str(w) for w, _ in theirs}, {str(w) for w, _ in mine}, (theirs, mine))

    def test_a_keyword_the_reader_does_not_know_is_refused(self):
        with self.assertRaises(ValueError):
            C.schema_errors("x", {"type": "string", "format": "email"})

    def test_true_is_no_integer_and_no_one(self):
        self.assertTrue(C.schema_errors(True, {"type": "integer"}))
        self.assertTrue(C.schema_errors(1, {"const": True}))
        self.assertEqual(C.schema_errors(True, {"const": True}), [])


class Cli(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = C.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_the_fixture_holds_when_labelled(self):
        code, out, _ = self.run_main(EXPORT, "--labelled")
        self.assertEqual(code, 0)
        self.assertIn("the export holds: 3 case(s), 10 proposal(s), 3 labelled, nothing sensitive", out)

    def test_a_file_it_cannot_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "broken.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{not json")
            self.assertEqual(self.run_main(path)[0], 2)
            self.assertEqual(self.run_main(os.path.join(tmp, "missing.json"))[0], 2)


if __name__ == "__main__":
    unittest.main()
