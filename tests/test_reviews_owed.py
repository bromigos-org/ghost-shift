"""Which change needs two approvals, and whether it has enough
(agentlib/reviewsowed.py): what the forge's lane asks main."""

import io
import json
import os
import sys
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

import yaml

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from agentlib import approvals, config, controlpaths, highrisk, reviewsowed  # noqa: E402

# A business of the tests' own: what these rules say depends on its settings, which every company chooses for itself (2026-12-23: two tests
# took ours for everyone's and failed in another company's copy).
BUSINESS = """
review:
  second_reviewer: gateway
  model_families: {hive: lab}
  second_skips_docs_and_new_tests: true
  high_risk_paths: ["*auth*", "*session*", "infra", "helm", "*.tf", "Dockerfile*", "policy.yml"]
work_gpt: {merge: after_claude}
work_local: {merge: after_claude}
"""
LEFT_OUT = object()
GPT, GEMINI, CLAUDE, LAB = "gpt-6.2-sol", "copilot-gemini-4-neon", "copilot-claude-sonnet-5.5", "hive"
PLAIN, RISKY = [["M", "src/colours.py"]], [["M", "src/colours.py"], ["M", "helm/x/values.yaml"]]


def settings(**review):
    data = yaml.safe_load(BUSINESS)
    for name, value in review.items():
        part, _, key = name.partition("__")
        data[part][key] = value
        if value is LEFT_OUT:
            del data[part][key]
    return yaml.safe_dump(data)


def said(*models, writer="claude", changes=PLAIN, text=BUSINESS, control=False, **more):
    ask = {"settings": text, "writer": writer, "changes": changes, "control": control,
           "approvals": [{"engine": "second" if n else "gate", "model": m} for n, m in enumerate(models)], **more}
    out = io.StringIO()
    with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(ask))), redirect_stdout(out):
        assert reviewsowed.main() == 0
    return json.loads(out.getvalue())["why"]


class Enough(unittest.TestCase):
    def test_an_ordinary_change_needs_one_of_another_family(self):
        self.assertEqual(said(GPT), "")
        self.assertIn("no model of another family", said())
        self.assertIn("no model of another family", said(CLAUDE))
        self.assertEqual(said(CLAUDE, GEMINI), "")

    def test_a_high_risk_path_needs_two_families(self):
        self.assertIn("`helm/x/values.yaml` is on a high-risk path", said(GPT, changes=RISKY))
        self.assertEqual(said(GPT, GEMINI, changes=RISKY), "")
        self.assertIn("only one other family", said(GPT, "gpt-6.1-sol", changes=RISKY), "two of one family are one")
        self.assertIn("only one other family", said(GPT, CLAUDE, changes=RISKY), "the writer's own is none")

    def test_what_gpt_or_the_labs_model_wrote_needs_two(self):
        for writer in ("gpt", "lab"):
            self.assertIn(f"the {writer} family wrote it", said(CLAUDE, writer=writer))
            self.assertEqual(said(GEMINI, CLAUDE, writer=writer), "")
        self.assertEqual(said(LAB, CLAUDE, writer="gpt"), "", "as on GitHub once Gemini's day is spent")
        self.assertEqual(said(GEMINI, writer="gpt", text=settings(work_gpt__merge="on_gate")), "")
        self.assertIn("second review", said(GEMINI, writer="gpt", changes=RISKY, text=settings(work_gpt__merge="on_gate")))

    def test_a_protected_file_needs_two_in_a_control_repository(self):
        for name in ("scripts/act.py", "scripts/agentlib/retro.py"):          # gated, closed
            path = [["M", name]]
            self.assertIn("protected file", said(GPT, changes=path, control=True), name)
            self.assertEqual(said(GPT, GEMINI, changes=path, control=True), "", name)
            self.assertEqual(said(GPT, changes=path), "", "another repository's file of that name is not one")
        for name in (".github/workflows/ci.yml", ".forgejo/workflows/ci.yml"):       # and a workflow, in every repository
            for control in (True, False):
                self.assertTrue(said(GPT, changes=[["M", name]], control=control), name)

    def test_a_very_long_change_needs_two(self):
        self.assertIn("3000 files or more", said(GPT, changes=[["M", f"a{n}.txt"] for n in range(3000)]))

    def test_an_added_test_alone_is_not_risky_and_a_moved_one_is(self):
        for skips, words in ((True, ""), (False, "`tests/test_session.py` is on a high-risk path"), (LEFT_OUT, "`tests/test_session.py` is on a high-risk path")):
            text = settings(review__second_skips_docs_and_new_tests=skips)
            with self.subTest(words, left_out=skips is LEFT_OUT):
                added = said(GPT, changes=[["A", "tests/test_session.py"]], text=text)
                self.assertEqual(bool(added), bool(words))
                self.assertIn(words, added)
                self.assertIn("second review", said(GPT, changes=[["A", "tests/test_session.py"], ["D", "tests/test_old.py"]], text=text))

    def test_no_second_reviewer_at_all_asks_for_one_only_where_github_does(self):
        self.assertEqual(said(GPT, changes=RISKY, text=settings(review__second_reviewer="")), "")
        self.assertIn("second review", said(CLAUDE, writer="gpt", text=settings(review__second_reviewer="")))


class Waits(unittest.TestCase):
    """What cannot be told is a no."""

    def test_the_stores_answer(self):
        for more in ({"approvals": None}, {"approvals": [GPT]}, {"approvals": [{"engine": "gate"}]}, {"approvals": [{"engine": "gate", "model": ""}]}, {"approvals": {}},
                     {"writer": None}, {"writer": "gemini"}, {"writer": "unknown"}, {"writer": ["claude"]}):
            with self.subTest(more):
                self.assertIn("is not known", said(GPT, GEMINI, **more))

    def test_a_model_the_table_does_not_know(self):
        self.assertIn("the family of `mystery-1`", said(GPT, "mystery-1"))

    def test_the_settings_and_the_question(self):
        for text in ("", "[", "- a", settings(review__high_risk_paths=None), settings(review__high_risk_paths="*"), settings(review__high_risk_paths=["../x"]),
                     settings(review__second_reviewer="nobody"), settings(review__second_skips_docs_and_new_tests="yes"), settings(review__model_families=["x"])):
            with self.subTest(text[:40]):
                self.assertIn("is not known", said(GPT, GEMINI, text=text))
        self.assertIn("is not known", said(CLAUDE, GEMINI, writer="gpt", text=settings(work_gpt__merge="always")))
        for changes in ([], None, [["M"]], ["a.py"], [["M", ""]]):
            with self.subTest(changes):
                self.assertIn("is not known", said(GPT, GEMINI, changes=changes))


class AsTheEngine(unittest.TestCase):
    def test_the_same_files_are_risky_as_in_a_review(self):
        with open(os.path.join(ROOT, "business.yml"), encoding="utf-8") as file:
            own = file.read()
        for name, text in (("on", settings()), ("off", settings(review__second_skips_docs_and_new_tests=False)),
                           ("left out", settings(review__second_skips_docs_and_new_tests=LEFT_OUT)), ("this repository's own", own)):
            review = yaml.safe_load(text)["review"]
            if "high_risk_paths" not in review:
                self.assertRaises(reviewsowed.Unknown, reviewsowed.owed, text, "claude", PLAIN, False)      # the lane doesn't guess the list
                continue
            cfg = types.SimpleNamespace(high_risk_paths=tuple(review["high_risk_paths"]),
                                        review_second_skips_plain=review.get("second_skips_docs_and_new_tests", config.Config.review_second_skips_plain))
            cfg.high_risk = lambda path, cfg=cfg: config.Config.high_risk(cfg, path)
            for path in ("docs/sessions.md", "AGENTS.md", "prompts/x.md", "src/auth/a.py", "SRC/OAuth.py", "infra/a/b", "a.tf", "x/Dockerfile", "src/a.py", "policy.yml",
                         "tests/conftest.py", "tests/test_session.py", "db/0004_due.sql", "docs/secrets.md", "tests/test_billing.py"):
                for status in "AMD":
                    with self.subTest(name, path=path, status=status):
                        changes = [[status, path]]
                        self.assertEqual(bool(reviewsowed.owed(text, "claude", changes, False)), bool(highrisk.risky(cfg, [path], highrisk.new_files(changes))))

    def test_all_it_is_made_of_is_closed_and_the_family_table_is_approvals_own(self):
        for name in ("reviewsowed", "highrisk", "approvals", "protected", "globs", "sanitizer", "controlpaths"):
            self.assertTrue(controlpaths.person_only(f"scripts/agentlib/{name}.py"), name)
        self.assertTrue(controlpaths.person_only("tests/test_reviews_owed.py"))
        with mock.patch.object(approvals, "model_family", return_value="gemini"):
            self.assertEqual(said("mystery-1"), "")


if __name__ == "__main__":
    unittest.main()
