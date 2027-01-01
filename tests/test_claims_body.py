"""The pull request text held to the writer's own session, like the receipt
(agentlib/claims.py `claims_of`'s `body`; control#6059, the reviewer's
repeated "Report does not match what ran").

The reviewer reads the pull request text and the receipt alike
(prompts/review.md, "Judge it like the pull request text"), but the system's
own check read only the receipt: a "the tests pass" in pr-body.md reached
the reviewer unchecked even when the session's last test run had failed."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import claims

BODY = """## What changed

The parser now returns [] for empty input.

## What I ran

python3 -m unittest discover -s tests -p test_parser.py: all tests pass.

## Not verified

The build succeeds in CI, I expect; it was left to CI.
"""


class ThePullRequestText(unittest.TestCase):
    def test_a_claim_in_the_body_is_found_and_says_where(self):
        found = claims.claims_of({"delivered": "Adds the column.", "why": "It was missing."}, BODY)
        self.assertEqual(found, [{"kind": "test", "line": "python3 -m unittest discover -s tests -p test_parser.py: all tests pass.",
                                  "where": "pull request"}])

    def test_a_false_claim_in_the_body_is_judged_false(self):
        # The session's last test run failed (lower case t), as claims.py's record says.
        judged = claims.judge(claims.claims_of({}, BODY), "Tet")
        self.assertEqual([(c["kind"], c["where"], c["status"]) for c in judged], [("test", "pull request", "false")])

    def test_each_text_keeps_its_own_claims(self):
        # A kind said in both texts is found in both, so the writer is told to correct each; the receipt's first.
        found = claims.claims_of({"delivered": "All tests pass."}, "Tests are green.\n\nLint is clean.")
        self.assertEqual([(c["kind"], c["where"]) for c in found], [("test", "receipt"), ("test", "pull request"), ("lint", "pull request")])

    def test_a_false_claim_in_both_texts_is_reported_for_both(self):
        judged = claims.judge(claims.claims_of({"delivered": "All tests pass."}, "Tests are green."), "Tet")
        self.assertEqual([(c["where"], c["status"]) for c in judged], [("receipt", "false"), ("pull request", "false")])
        self.assertEqual({claims.reason(c).rsplit("(", 1)[1] for c in judged}, {"receipt.json).", "pr-body.md)."})

    def test_a_bold_line_that_asserts_is_a_claim(self):
        for line in ("**All tests pass**", "__The build succeeds__", "## All tests pass"):
            with self.subTest(line=line):
                self.assertEqual(len(claims.claims_of({}, f"{line}\n\nThe parser is fixed.\n")), 1)

    def test_a_bold_label_claims_nothing(self):
        self.assertEqual(claims.claims_of({}, "**Tests:**\n\nThe parser is fixed.\n"), [])

    def test_no_body_reads_as_before(self):
        receipt = {"delivered": "All tests pass; the build succeeds."}
        self.assertEqual(claims.claims_of(receipt, None), claims.claims_of(receipt))
        self.assertEqual(claims.claims_of(receipt, ""), claims.claims_of(receipt))
        self.assertEqual(claims.claims_of(None, None), [])


class WhatWasNotRun(unittest.TestCase):
    def test_not_run_sections_claim_nothing(self):
        for heading in ("## Not verified", "### Unverified", "## What I could not run", "**Left to CI**", "## Limitations", "## Assumptions"):
            with self.subTest(heading=heading):
                body = f"{heading}\n\nThe tests pass in CI.\nThe build succeeds there.\n"
                self.assertEqual(claims.claims_of({}, body), [])

    def test_a_not_run_section_ends_at_the_next_heading(self):
        body = "## Not verified\n\nThe build succeeds in CI.\n\n## Ran\n\nAll tests pass.\n"
        self.assertEqual([c["kind"] for c in claims.claims_of({}, body)], ["test"])

    def test_not_run_section_holds_through_its_subheadings(self):
        for sub in ("### Browser", "#### Build", "**Browser**", "**All tests pass**"):
            with self.subTest(sub=sub):
                body = f"## Not verified\n\n{sub}\n\nAll tests pass.\nThe build succeeds.\n"
                self.assertEqual(claims.claims_of({}, body), [])

    def test_not_run_section_ends_at_a_heading_of_its_level_or_higher(self):
        for after in ("## Ran", "# Ran"):
            with self.subTest(after=after):
                body = f"## Not verified\n\n### Browser\n\nThe build succeeds.\n\n{after}\n\nAll tests pass.\n"
                self.assertEqual([c["kind"] for c in claims.claims_of({}, body)], ["test"])

    def test_browser_under_not_verified_stays_excluded_through_deeper_headings(self):
        # The reviewer's case (control#6059): `### Browser` under `## Not verified` claims
        # nothing, nor do the headings below it, nor a sibling `###`; an excluded `##`
        # keeps it excluded; only the next non-excluded `##` resumes.
        body = ("## Not verified\n\n### Browser\n\nChecked the page in the browser; it renders.\n\n"
                "#### Build\n\nThe build succeeds.\n\n### Lint\n\nLint is clean.\n\n"
                "## Could not run\n\n### Tests\n\nAll tests pass.\n\n"
                "## What I ran\n\n### Tests\n\nAll tests pass.\n\n#### Lint\n\nLint is clean.\n")
        found = claims.claims_of({}, body)
        self.assertEqual([c["kind"] for c in found], ["test", "lint"])
        self.assertEqual(claims.body_sentences(body)[0], "What I ran")

    def test_a_deeper_not_run_heading_ends_at_its_own_level(self):
        body = "## What I ran\n\n### Not verified\n\nThe build succeeds.\n\n#### Browser\n\nLint is clean.\n\n### Tests\n\nAll tests pass.\n"
        self.assertEqual([c["kind"] for c in claims.claims_of({}, body)], ["test"])

    def test_only_a_matching_fence_closes_a_fenced_block(self):
        for opening, inner, closing in (("````", "```", "````"), ("~~~", "```", "~~~"), ("```", "~~~", "```"),
                                         ("```", "```python", "```"), ("````", "```", "`````")):
            with self.subTest(opening=opening, inner=inner, closing=closing):
                body = f"{opening}\n{inner}\nAll tests pass.\n{closing}\nLint is clean.\n"
                self.assertEqual([c["kind"] for c in claims.claims_of({}, body)], ["lint"])

    def test_an_inline_code_line_opens_no_fence(self):
        body = "```a``` is how it runs.\nAll tests pass.\n"
        self.assertEqual([c["kind"] for c in claims.claims_of({}, body)], ["test"])

    def test_not_run_negations_quotes_and_fences_claim_nothing(self):
        body = ("I did not run the tests; they should pass in CI.\n"
                "> The issue says the tests pass on main.\n"
                "```\n12 passed in 0.4s\n```\n")
        self.assertEqual(claims.claims_of({}, body), [])

    def test_a_not_run_heading_inside_a_fence_is_not_a_heading(self):
        body = "```\n## Not verified\n```\nAll tests pass.\n"
        self.assertEqual([c["kind"] for c in claims.claims_of({}, body)], ["test"])


class WhatIsSaid(unittest.TestCase):
    def test_said_of_the_body_names_the_pull_request_text(self):
        item = {"kind": "test", "line": "All tests pass.", "where": "pull request", "status": "false"}
        self.assertEqual(claims.reason(item), "[new] The pull request text says the tests passed, but the last run of the tests in this session "
                                              "failed. Run it until it passes and say so, or correct the pull request text (pr-body.md).")
        self.assertTrue(claims.fact(1, item).startswith("Claim C1 in the author's pull request text (block CLAIMS IN THE RECEIPT) is about the tests"))

    def test_said_of_the_receipt_is_unchanged(self):
        for item in ({"kind": "build"}, {"kind": "build", "where": "receipt"}):
            with self.subTest(item=item):
                self.assertEqual(claims.reason(item), "[new] The receipt says the build passed, but the last run of the build in this session failed. "
                                                      "Run it until it passes and say so, or correct the receipt (receipt.json).")
                self.assertTrue(claims.fact(2, {**item, "status": "missing"}).startswith("Claim C2 in the author's receipt (block"))


if __name__ == "__main__":
    unittest.main()
