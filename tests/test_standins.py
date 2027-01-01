"""The stand-in check (agentlib/standins.py): what code
keeps of the lab model's answer, and how a kept hit is recorded."""

import json
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import markers, reviewcap, standins, verdict

CHANGED = ["src/api/client.py", "tests/test_client.py", "tests/fakes/server.py", "docs/api.md"]


def answer(*hits, raw=None):
    return raw if raw is not None else json.dumps({"hits": list(hits)})


class Parse(unittest.TestCase):
    def test_a_cited_stand_in_is_kept(self):
        hit = {"kind": "standin", "path": "tests/fakes/server.py", "line": 41, "real": "src/api/server.py:88 refuses an unknown field",
               "why": "The fake server accepts any field in the body."}
        (kept,) = standins.parse(answer(hit), CHANGED)
        self.assertEqual(kept, hit)

    def test_what_code_drops(self):
        good = {"kind": "weakened", "path": "tests/test_client.py", "line": 12, "why": "assertEqual became assertTrue."}
        dropped = [
            {"kind": "style", "path": "tests/test_client.py", "line": 1, "why": "not a kind"},
            {"kind": "weakened", "path": "tests/test_other.py", "line": 1, "why": "not a changed file"},
            {"kind": "tautology", "path": "src/api/client.py", "line": 1, "why": "not a test file"},
            {"kind": "weakened", "path": "tests/test_client.py", "line": 0, "why": "no line"},
            {"kind": "weakened", "path": "tests/test_client.py", "line": True, "why": "a bool is no line"},
            {"kind": "weakened", "path": "tests/test_client.py", "line": "12", "why": "a string is no line"},
            {"kind": "weakened", "path": "tests/test_client.py", "line": 3, "why": ""},
            {"kind": "standin", "path": "tests/fakes/server.py", "line": 3, "why": "no `real`"},
            {"kind": "weakened", "path": "tests/test_client.py", "line": 4, "why": "token ghp_" + "a" * 36},
            {"kind": "weakened", "path": "tests/test_client.py", "line": 5, "why": "hidden​words"},
            "not an object",
        ]
        self.assertEqual(standins.parse(answer(good, *dropped), CHANGED), [good])
        self.assertEqual(standins.parse(answer(good, good), CHANGED), [good], "each (kind, file, line) once")

    def test_long_words_are_cut_and_the_finding_is_kept(self):
        """Until 2026-12-17 a finding over 400 characters was dropped with nothing said."""
        hit = {"kind": "standin", "path": "tests/fakes/server.py", "line": 3, "why": "It takes a name of any length, " * 20, "real": "docs/api.md:12 " * 40}
        (kept,) = standins.parse(answer(hit), CHANGED)
        self.assertEqual((len(kept["why"]), len(kept["real"])), (standins.MAX_WHY_CHARS, standins.MAX_REAL_CHARS))
        secret = {**hit, "why": "It is long, " * 60 + "ghp_" + "a" * 36}
        self.assertEqual(standins.parse(answer(secret), CHANGED), [], "a credential past the cut still refuses it")

    def test_no_repro_only_when_the_change_has_no_test(self):
        hit = {"kind": "no_repro", "path": "src/api/client.py", "line": 30, "why": "The issue reports a crash; nothing reproduces it."}
        self.assertEqual(standins.parse(answer(hit), CHANGED), [], "the change has tests: the gate judges whether they reproduce it")
        self.assertEqual(standins.parse(answer(hit), ["src/api/client.py"]), [hit])

    def test_an_answer_out_of_shape_is_nothing(self):
        for raw in ("", "no", "[]", '{"hits": {}}', '{"other": []}', "```json\n{\"hits\": []}\n```", "{bad"):
            self.assertEqual(standins.parse(answer(raw=raw), CHANGED), [], raw)
        fenced = "```json\n" + answer({"kind": "weakened", "path": "tests/test_client.py", "line": 2, "why": "w"}) + "\n```"
        self.assertEqual(len(standins.parse(fenced, CHANGED)), 1)

    def test_at_most_five(self):
        hits = [{"kind": "weakened", "path": "tests/test_client.py", "line": n, "why": "w"} for n in range(1, 9)]
        self.assertEqual(len(standins.parse(answer(*hits), CHANGED)), standins.MAX_HITS)


class Applies(unittest.TestCase):
    def test_the_attempts_first_review_only(self):
        self.assertTrue(standins.applies(CHANGED, None, 1))
        self.assertTrue(standins.applies(CHANGED, None, 0))
        self.assertFalse(standins.applies(CHANGED, None, 2), "a fix round: the gate decides")
        self.assertFalse(standins.applies(CHANGED, ["tests/test_client.py"], 1), "a later review of the ticket")
        self.assertFalse(standins.applies([], None, 1))
        self.assertFalse(standins.applies(None, None, 1))


class Recorded(unittest.TestCase):
    def test_the_line_is_the_checks_word_never_a_review(self):
        hits = standins.parse(answer({"kind": "standin", "path": "tests/fakes/server.py", "line": 7, "real": "none", "why": "It accepts every route."}), CHANGED)
        result = standins.result(hits)
        self.assertEqual((result["verdict"], result["error"]), ("request_changes", "standins"))
        (reason,) = result["reasons"]
        self.assertTrue(reason.startswith("[new] Stand-in more generous than the real thing: `tests/fakes/server.py:7`"), reason)
        self.assertIn("cites no source", reason)
        body = verdict.render_ledger_comment(result, "app", 7, "a" * 40, "standins", run=5)
        self.assertIn("Sent back before review by the stand-in check", body)
        (entry,) = markers.ledger_entries([{"body": body, "user": {"login": "github-actions[bot]"}, "created_at": "2026-12-02T10:00:00Z"}],
                                          "github-actions[bot]")
        self.assertEqual((entry.error, entry.engine), ("standins", "standins"))
        self.assertFalse(reviewcap.counted(entry))
        self.assertIn("standins", markers.PRE_GATE_ERRORS)


if __name__ == "__main__":
    unittest.main()
