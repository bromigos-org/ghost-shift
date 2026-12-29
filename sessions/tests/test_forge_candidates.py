"""The forge lane's candidates through the store (sessions/mergeline.py `candidate`,
POST /v1/forge/candidates): whether a commit is one of the lane's candidates and which
changes it held, from the queue's own `candidates`, held to its shape."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mergeline  # noqa: E402
import sessions  # noqa: E402

A, B, C = "a" * 40, "b" * 40, "c" * 40
LINE = {"schema": 1, "repos": [{"repo": "example-org/app", "candidates": [
    {"sha": A, "parent": B, "tested_at": 1, "ended": "red", "holds": [{"number": 100004, "head": C}, {"number": 100003, "head": B}]},
    {"sha": B, "parent": C, "tested_at": 0, "ended": "weird", "holds": [{"number": True, "head": C}, {"number": 5, "head": "short"}]}]}]}


class Candidates(unittest.TestCase):
    def test_found_with_what_it_held(self):
        self.assertEqual(mergeline.candidate(LINE, "Example-Org/APP", A), {"found": True, "holds": [{"number": 100004, "head": C}, {"number": 100003, "head": B}], "ended": "red"})

    def test_anything_out_of_shape_is_not_found(self):
        self.assertEqual(mergeline.candidate(LINE, "example-org/app", B), {"found": False, "holds": [], "ended": None})
        self.assertEqual(mergeline.candidate(LINE, "example-org/app", C)["found"], False)
        self.assertEqual(mergeline.candidate(LINE, "other-org/app", A)["found"], False, "a same-named repository of another owner")
        self.assertEqual(mergeline.candidate(LINE, "example-org/web", A)["found"], False)
        self.assertEqual(mergeline.candidate({"repos": "x"}, "example-org/app", A)["found"], False)

    def test_the_ask(self):
        self.assertEqual(mergeline.candidate_ask({"schema": 1, "repo": "example-org/app", "sha": A}), {"repo": "example-org/app", "sha": A})
        for bad in ({"schema": 2, "repo": "a/b", "sha": A}, {"schema": 1, "repo": "app", "sha": A}, {"schema": 1, "repo": "a/b", "sha": "a" * 39},
                    {"schema": 1, "repo": "a/b", "sha": A, "x": 1}):
            self.assertIsNone(mergeline.candidate_ask(bad), bad)

    def test_a_writer_route_on_the_relay_token(self):
        self.assertEqual(sessions.WRITER_ROUTES["/v1/forge/candidates"], "POST")


if __name__ == "__main__":
    unittest.main()
