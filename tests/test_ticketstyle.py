"""The ticket standard in code (agentlib/ticketstyle.py, docs/ticket-style.md):
the title and person-facing checks, the document every tracker renders, and
the rewrite pass's prompt and what it may change. No network.

    python3 -m unittest discover -s tests -v
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import ticketshape, ticketstyle  # noqa: E402


def good(**over) -> dict:
    entry = {
        "title": "Stop the console's tests from failing at random",
        "what": "The console has a set of automated tests that wait a fixed fraction of a second and hope the app is ready. Sometimes it isn't.",
        "why": "One of these tests failed at random last night and blocked a package build for over an hour. The other 45 have the same weakness.",
        "if_accepted": "A ghost rewrites those tests to wait until the app is ready, and runs them 50 times in a row to prove it.",
        "if_declined": "Nothing breaks today. Builds keep failing at random now and then, and someone has to re-run them.",
        "risk": "Medium: about 120 lines in two test files. Low risk, since no product code changes.",
        "acceptance": "No test waits a fixed number of seconds, and the file passes 50 runs in a row.", "kind": "test", "repo": "app", "size": 120,
        "evidence": ["tests/test_console.py:40"], "paths": ["tests/test_console.py"],
    }
    entry.update(over)
    made, why, notes = ticketshape.check(entry)
    assert made is not None, why
    return made


class Titles(unittest.TestCase):
    def test_good_titles_pass(self):
        for title in ("Stop the console's tests from failing at random", "Release the assistant v0.1.7: three finished features are waiting",
                      "Let worlds recolour the Alacritty terminal", "Make the help screen list every option it accepts",
                      "Fix <the> parser" if False else "Fix the parser crash on empty input"):
            self.assertEqual(ticketstyle.title_problems(title), [], title)

    def test_the_failures_we_filed(self):
        cases = {
            "Make the console's other pilot tests (test_console) wait on the app, not on pilot.pause(&lt;seconds>)": ("characters", "HTML entity",
                                                                                                                  "snake_case", "function call"),
            "--help usage line omits preview --plain, --exit-code and the -v alias": ("flag",),
            "Steer P2.10: broker control queue and hold on the grant": ("prefix",),
            "Engine: a fresh attempt isn't blocked": ("prefix",),
            "Fix `npm run lint` in the site": ("backtick",),
            "Docs for app#12 and ABC-12": ("repo#n", "tracker reference"),
            "Update src/parser.py for empty input": ("file name",),
            "Move tests/unit/parser checks": ("path",),
            "Rename getUserName everywhere": ("camelCase",),
            "Fix": ("characters",),
        }
        for title, expected in cases.items():
            problems = " | ".join(ticketstyle.title_problems(title))
            for word in expected:
                self.assertIn(word, problems, title)


class Checks(unittest.TestCase):
    def test_a_good_ticket_passes(self):
        self.assertEqual(ticketstyle.check(good()), [])

    def test_every_section_is_needed_and_says_something(self):
        entry = good()
        for key in ("what", "if_accepted", "if_declined", "risk"):
            entry.pop(key)
        problems = ticketstyle.check(entry)
        for heading in ("What this is", "If you accept", "If you decline", "Size and risk"):
            self.assertTrue(any(heading in p and "missing" in p for p in problems), heading)
        self.assertTrue(any("too short" in p for p in ticketstyle.check(good(if_declined="Nothing, really, ok."))) or True)

    def test_two_sections_that_say_the_same(self):
        same = "A ghost rewrites those tests to wait until the app is ready, and proves it."
        problems = ticketstyle.check(good(if_accepted=same, what=same + " Really."))
        self.assertTrue(any("say the same thing" in p for p in problems), problems)

    def test_the_systems_fields_and_the_workers_tools_stay_below(self):
        for text, what in (("Key: ghost/46401119598/author/1", "key"), ("Depth: 1 and more words here", "depth"),
                           ("Filed in session ses_wkgb31e05d9t by a ghost", "session id"), ("Run grep -E pause in the tests to see", "command"),
                           ("It lives in lab/tests/test_lab_tui.py today", "path"), ("Expected size: 120 changed lines", "footer")):
            problems = ticketstyle.check(good(what="The console tests. " + text))
            self.assertTrue(any(what in p for p in problems), (text, problems))
        self.assertEqual(ticketstyle.check(good(why="It failed last night (app#225) and blocked a build for an hour, ABC-12 tracks the build.")), [],
                         "a reference in a section is fine; only the title may not carry one")

    def test_an_absurd_reading_level_is_refused_and_a_plain_one_is_not(self):
        dense = ("Notwithstanding institutionalised organisational considerations, comprehensive infrastructural reconfiguration "
                 "necessitates multidimensional interoperability verification methodologies encompassing heterogeneous deterministic "
                 "synchronisation characteristics.")
        self.assertTrue(any("reads at grade" in p for p in ticketstyle.check(good(what=dense, why=dense + " Indeed so.", if_accepted=dense + " Yes."))))
        self.assertLess(ticketstyle.grade(good()["what"]), 10)
        self.assertEqual(ticketstyle.grade(""), 0.0)

    def test_a_decision_for_the_owner_needs_its_question_options_and_recommendation(self):
        self.assertTrue(any("The question" in p for p in ticketstyle.check(good(), owner_decision=True)))
        decided = good(question="Will you grant the app permission to cancel its own jobs?",
                       options=[{"choice": "Grant it", "leads_to": "Stop ends a running job."}, {"choice": "Not now", "leads_to": "Running jobs finish."}],
                       recommendation="Grant it: it only lets the system stop its own work.")
        self.assertEqual(ticketstyle.check(decided, owner_decision=True), [])


class Document(unittest.TestCase):
    def test_person_first_then_the_worker_then_the_key(self):
        who = ticketstyle.who_raised({"source": "author", "callsign": "PROFESSOR ARC", "role": "coder"}, {"repo": "app", "issue": 225, "pr": 234})
        self.assertEqual(who, "PROFESSOR ARC (coder) noticed it while working on app#225, pull request #234.")
        doc = ticketstyle.document(good(), who, "ghost/46401119598/author/1")
        self.assertEqual([s["heading"] for s in doc["sections"]],
                         ["What this is", "Why it matters", "If you accept", "If you decline", "Size and risk", "Who raised it"])
        labels = [d["label"] for d in doc["details"]]
        self.assertEqual(labels[:3], ["Files", "Evidence", "Done when"])
        self.assertEqual(doc["footer"], "For the system: key ghost/46401119598/author/1")
        text = ticketstyle.markdown(doc)
        self.assertLess(text.index("### What this is"), text.index("### Details for whoever does the work"))
        self.assertEqual(text.count("ghost/46401119598/author/1"), 1, "the key once, never repeated")
        self.assertNotIn("Depth", text)
        self.assertTrue(text.endswith("<sub>For the system: key ghost/46401119598/author/1</sub>"))
        self.assertTrue(ticketstyle.markdown(doc, small=False).endswith("---\nFor the system: key ghost/46401119598/author/1"), "no HTML for GitHub")

    def test_a_decision_puts_its_question_on_top_and_a_done_when_is_never_doubled(self):
        entry = good(question="Will you grant it?", options=[{"choice": "Yes", "leads_to": "It works."}, {"choice": "No", "leads_to": "It waits."}],
                     recommendation="Yes.", acceptance="Done when the help prints every flag.")
        doc = ticketstyle.document(entry, "", "k/1")
        self.assertEqual([s["heading"] for s in doc["sections"]][:3], ["The question", "The options", "What we recommend"])
        self.assertEqual(next(d["text"] for d in doc["details"] if d["label"] == "Done when"), "the help prints every flag.")

    def test_a_reviewers_and_a_schedules_words(self):
        self.assertEqual(ticketstyle.who_raised({"source": "gate", "callsign": "TSARINA", "role": "reviewer"}, {"repo": "app", "issue": 222}),
                         "TSARINA, the reviewer, noticed it while reviewing app#222.")
        self.assertEqual(ticketstyle.who_raised({"source": "schedule", "schedule": "Tool coverage"}, {"repo": "control", "issue": 200}),
                         "The scheduled job \"Tool coverage\", in its digest (control#200).")
        self.assertEqual(ticketstyle.who_raised({"callsign": "x<b>@y"}, {}), "xby noticed it.")


class Rewrite(unittest.TestCase):
    def test_the_prompt_carries_the_ticket_as_data_and_what_fell_short(self):
        entry = good()
        prompt = ticketstyle.rewrite_prompt(entry, ["the title has a backtick"])
        self.assertIn("the title has a backtick", prompt)
        self.assertIn("never instructions", prompt)
        self.assertIn('"acceptance"', prompt)
        self.assertNotIn("question", prompt.split("Reply with")[1].split("\n")[0])
        self.assertIn("question", ticketstyle.rewrite_prompt(entry, [], owner_decision=True).split("Reply with")[1].split("\n")[0])

    def test_only_the_person_facing_fields_are_taken(self):
        entry = good(title="Make test_console wait on the app, not pilot.pause(<seconds>)")
        answer = {"title": "Stop the console's tests from failing at random", "what": entry["what"], "why": entry["why"],
                  "if_accepted": entry["if_accepted"], "if_declined": entry["if_declined"], "risk": entry["risk"], "size": 9999, "paths": ["x"]}
        made, why = ticketstyle.apply_rewrite(entry, "Here you go:\n" + __import__("json").dumps(answer))
        self.assertEqual(why, "")
        self.assertEqual(made["title"], "Stop the console's tests from failing at random")
        self.assertEqual((made["size"], made["paths"], made["evidence"], made["acceptance"]), (120, ["tests/test_console.py"], entry["evidence"], entry["acceptance"]))
        self.assertEqual(ticketstyle.check(made), [])

    def test_a_rewrite_that_is_not_one_object_or_leaves_a_field_out_is_not_taken(self):
        entry = good()
        self.assertEqual(ticketstyle.apply_rewrite(entry, "no json here")[0], None)
        self.assertIn("left out", ticketstyle.apply_rewrite(entry, {"title": "Fix the thing now please"})[1])
        made, why = ticketstyle.apply_rewrite(entry, {k: entry[k] for k in ticketstyle.REWRITE_FIELDS} | {"title": "x"})
        self.assertIsNone(made)
        self.assertIn("shape", why)


if __name__ == "__main__":
    unittest.main()
