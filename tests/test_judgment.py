"""Whether an approval outlives a change of the files it was judged by
(agentlib/judgment.py, agentlib/judgment.yml, planner `judgment_moved`)."""

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import config, judgment, markers, planner, repohome  # noqa: E402

REVIEW, VERDICT, PROMPT = "scripts/review.py", "scripts/agentlib/verdict.py", "prompts/review.md"
ROOT = config.repo_root()


def blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def listing(**lines) -> str:
    """A judgment.yml: each file has the text `a...`, `anew`, unless `lines` gives it others ({name: [(text, how), ...]}, `_` for the dot)."""
    out = []
    for name in judgment.FILES:
        out.append(f"{name}:")
        out += [f'  - "{text} {how} #1: a reason long enough to read"' for text, how in lines.get(name.replace(".", "_"), [("a" * 40, "anew")])]
    return "\n".join(out) + "\n"


class TheList(unittest.TestCase):
    """This repository's own judgment.yml."""

    def setUp(self):
        with open(os.path.join(ROOT, judgment.PATH), encoding="utf-8") as handle:
            self.known = judgment.history(handle.read())

    @unittest.skipUnless(os.path.isdir(os.path.join(ROOT, "mergequeue")), "a business's copy may change its files; an approval there is then given again")
    def test_the_newest_text_of_each_file_is_the_last_of_its_list(self):
        for name, path in judgment.FILES.items():
            with self.subTest(path), open(os.path.join(ROOT, path), "rb") as handle:
                now = blob(handle.read())
                self.assertEqual(self.known[path][-1][0], now, f"{path} changed. Did how a change is judged move with it? Add this at the end of `{name}` in {judgment.PATH}, "
                                 f"with `anew` if something else is asked, passes, has to be proven or somebody else judges, or in doubt, with `same` if not, and with "
                                 f"`asked:<check>` if what is new is one of {', '.join(judgment.CHECKS)}:\n"
                                 f'  - "{now} anew|same|asked:<check> #<pull request>: <why>"')

    def test_every_check_it_names_is_known(self):
        words = {line[1] for lines in self.known.values() for line in lines}
        self.assertLessEqual(words, {"anew", "same", *(f"asked:{check}" for check in judgment.CHECKS)})

    def test_the_lists_are_the_contract_without_what_is_asked(self):
        self.assertEqual(set(judgment.FILES.values()) | {"review-rules.yml", "prompts/review*.md"}, set(planner.REVIEW_CONTRACT))


class Judged(unittest.TestCase):
    A, B, C, D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)

    def moved(self, base, now, said, paths=(REVIEW,)):
        return judgment.moved(paths, {REVIEW: base, VERDICT: self.A}, {REVIEW: now, VERDICT: self.A}, said)

    def test_plumbing_stands_and_a_new_judgment_voids(self):
        said = listing(review_py=[(self.A, "anew"), (self.B, "same"), (self.C, "anew"), (self.D, "same")])
        self.assertEqual(self.moved(self.C, self.D, said), ("", "", set()))
        for base in (self.A, self.B):
            self.assertEqual(self.moved(base, self.D, said), (REVIEW, "a change is judged differently since", set()))
        for base, now in (("e" * 40, self.D), (None, self.D), (self.C, "e" * 40)):
            self.assertIn("does not list both", self.moved(base, now, said)[1])

    def test_a_rule_code_can_decide_is_asked_and_one_nobody_knows_voids(self):
        lines = [(self.A, "anew"), (self.B, "asked:second-review"), (self.C, "asked:link-password"), (self.D, "same")]
        said = listing(review_py=lines)
        self.assertEqual(self.moved(self.A, self.D, said), ("", "", {"second-review", "link-password"}))
        self.assertEqual(self.moved(self.B, self.D, said), ("", "", {"link-password"}))
        self.assertEqual(self.moved(self.C, self.D, said), ("", "", set()))
        self.assertEqual(self.moved(self.A, self.D, listing(review_py=[*lines[:2], (self.C, "asked:vibes"), lines[3]]))[1], "a change is judged differently since")

    def test_a_file_put_back_is_judged_by_all_that_lies_between(self):
        back = listing(review_py=[(self.A, "anew"), (self.B, "anew"), (self.A, "same")])
        self.assertEqual(self.moved(self.A, self.A, back)[0], REVIEW)
        self.assertEqual(self.moved(self.B, self.A, back), ("", "", set()))
        self.assertEqual(self.moved(self.B, self.A, listing(review_py=[(self.A, "anew"), (self.B, "anew")]))[0], REVIEW)

    def test_every_moved_file_must_judge_alike(self):
        self.assertEqual(judgment.moved([REVIEW, VERDICT], {REVIEW: self.A, VERDICT: self.B}, {REVIEW: self.A, VERDICT: self.A}, listing())[0], VERDICT)

    def test_what_is_asked_always_voids(self):
        for path in (PROMPT, "review-rules.yml", "Prompts/Review.md", "SCRIPTS/review.py"):
            self.assertEqual(judgment.moved([REVIEW, path], {REVIEW: self.A}, {REVIEW: self.A}, listing())[0], path)

    def test_a_list_in_another_form_says_nothing(self):
        good = listing()
        self.assertEqual(self.moved(self.A, self.A, good), ("", "", set()))
        line = f'  - "{self.A} anew #1: a reason long enough to read"\n'
        for bad in (None, "", "review.py: [", good.replace("review.py:\n" + line, ""), good.replace("review.py:\n" + line, "review.py:\n"),
                    good + "prompts:\n" + line, good.replace(" anew ", " Same ", 1), good.replace(" anew ", " asked: ", 1), good.replace("a reason long enough to read", "why", 1),
                    good.replace(self.A, self.A[:12], 1), good.replace(line, "  - 5\n", 1)):
            with self.subTest(bad):
                self.assertIn("judgment.yml does not say", self.moved(self.A, self.A, bad)[1])

    def test_only_plain_files_have_a_text(self):
        self.assertEqual(judgment.texts(f"100644 blob {self.A}\t{REVIEW}\x00" f"100755 blob {self.B}\t{VERDICT}\x00" f"120000 blob {self.C}\tlink\x00"), {REVIEW: self.A, VERDICT: self.B})
        self.assertEqual(judgment.texts(None), {})


def said_by(engine, model, gate="", **more):
    """One approval as the Reviews ledger has it."""
    line = markers.ReviewEntry("engine", 7, "a" * 40, "approve", "low", engine=engine, model=model, base="b" * 40)
    line.gate_model = gate
    for name, value in more.items():
        setattr(line, name, value)
    return line


class TheChecks(unittest.TestCase):
    CFG = SimpleNamespace(review_second="gateway", review_second_skips_plain=True, high_risk=lambda path: path.startswith("billing/"))

    def test_whose_approval_a_line_is(self):
        for line, families in ((said_by("gate", "gpt-6"), ("gpt",)), (said_by("second", "gemini-4", "gpt-6"), ("gemini", "gpt")), (said_by("second", ""), ("claude",)),
                               (said_by("gate", ""), ("unknown",)), (said_by("gate", "house"), ("lab",))):
            self.assertEqual(judgment.judges(line, {"house": "lab"}), families)

    def test_a_second_review_is_owed_by_the_rule_of_now(self):
        ask = lambda path, by, writer="claude", two="no two", status="modified": judgment.second_review(self.CFG, [(status, "docs/a.md"), (status, path)], by, writer, two)
        self.assertEqual(ask("scripts/plain.py", ["gpt"]), "")
        for path in ("sessions/new.sql", "billing/pay.py", "deploy/secrets.py"):
            self.assertIn(f"needs a second reviewer today (`{path}`)", ask(path, ["gpt"]))
            self.assertIn("needs a second reviewer", ask(path, ["gpt", "gpt"]))
            self.assertIn("needs a second reviewer", ask(path, ["gpt", "claude"]))        # its writer's own word is none
            self.assertIn("needs a second reviewer", ask(path, ["gpt", "unknown"]))
            self.assertIn("does not say which company", ask(path, ["gpt", "gemini"], "unknown"))
            self.assertEqual(ask(path, ["gpt", "gemini"]), "")

    def test_a_protected_file_takes_the_two_of_approvals_py(self):
        for path in ("scripts/agentlib/planner.py", "scripts/review.py", ".github/workflows/x.yml"):
            self.assertIn(f"a protected file, `{path}`, and no two", judgment.second_review(self.CFG, [("modified", path)], ["gpt", "gemini"], "claude", "no two"))

    def test_one_of_two_writers_does_not_judge(self):
        self.assertEqual(judgment.third_company({"claude"}, ("gpt",)), "")
        self.assertEqual(judgment.third_company({"claude", "gpt"}, ("gemini",)), "")
        self.assertEqual(judgment.third_company({"claude", "gpt"}, ("gemini", "gpt")), "claude and gpt wrote it, and gpt judged it")
        for wrote, by in ((set(), ("gemini",)), ({"claude", "unknown"}, ("gemini",)), ({"claude", "gpt"}, ()), ({"claude", "gpt"}, ("unknown",))):
            self.assertIn("the ledger does not say", judgment.third_company(wrote, by))

    def test_a_written_out_password_in_a_link(self):
        link = lambda host: "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1,2 @@\n a\n+url = 'postgres" + "://app:hunter2abc@" + host + "/main'\n"
        found = judgment.link_password(link("db.corp" + ".io"))
        self.assertIn("line 2 of x has a link with its password", found)
        self.assertNotIn("hunter2abc", found)
        self.assertEqual(judgment.link_password(link("localhost")), "")


class AcrossARealMove(unittest.TestCase):
    """The planner's own git against a real repository, whichever server the control repository lives on."""

    FORGE = "https://forge." + "example.invalid"

    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.home, self.checkout = os.path.join(box.name, "home"), os.path.join(box.name, "checkout")
        for folder in (self.home, self.checkout):
            os.mkdir(folder)
            self.git("init", "-q", "-b", "main", at=folder)
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        self.known = {path: [] for path in judgment.FILES.values()}
        self.approved = self.land({**{path: f"{path} v1\n" for path in judgment.FILES.values()}, PROMPT: "find what is wrong\n"}, "anew")

    def git(self, *args, at=None):
        env = {"PATH": os.environ["PATH"], "HOME": self.home, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_COMMITTER_NAME": "t",
               "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        return subprocess.run(["git", "-C", at or self.home, *args], env=env, check=True, capture_output=True, text=True).stdout.strip()

    def land(self, files: dict, how: str = "") -> str:
        """A commit on main with these texts, each listed in judgment.yml as `how` (`` leaves it out)."""
        for path, text in files.items():
            if how and path in self.known:
                self.known[path].append((blob(text.encode()), how))
        said = listing(**{name.replace(".", "_"): self.known[path] for name, path in judgment.FILES.items()})
        for path, text in {**files, judgment.PATH: said}.items():
            os.makedirs(os.path.dirname(os.path.join(self.home, path)), exist_ok=True)
            with open(os.path.join(self.home, path), "w", encoding="utf-8") as handle:
                handle.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def asked(self, tip, contract, base=None, home="github"):
        """The planner's answer; its git really runs, with the server's address taken for the folder that stands in for it."""
        made = planner._Planner.__new__(planner._Planner)
        made.cfg, self.fetched = SimpleNamespace(org="example", control_repo="engine"), []

        def run(argv, timeout):
            if argv[3] == "fetch":
                self.fetched.append(argv[-3])
                argv = [*argv[:-3], self.home, *argv[-2:]]
            return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        made.git_runner = run
        homes = repohome.Homes((repohome.Lives("engine", home),))
        with mock.patch.dict(os.environ, {planner.gitremote.FORGE_ADDRESS: self.FORGE, planner.gitremote.FORGE_TOKEN: "forge-read", "GH_TOKEN": "github-read"}), \
                mock.patch.object(planner.projects_mod, "load_homes", lambda: homes), mock.patch.object(planner.config_mod, "repo_root", lambda: self.checkout):
            return made.judgment_moved("engine", base or self.approved, tip, contract)

    def test_plumbing_between_approval_and_landing_stands_on_either_server(self):
        tip = self.land({REVIEW: "plumbing\n"}, "same")
        for home, server in (("github", planner.gitremote.GITHUB), ("forge", self.FORGE)):
            with self.subTest(home):
                self.assertEqual(self.asked(tip, [REVIEW], home=home), ("", "", set()))
                self.assertEqual(self.fetched, [f"{server}/example/engine.git"])

    def test_a_tightened_prompt_between_approval_and_landing_voids_on_either_server(self):
        tip = self.land({REVIEW: "plumbing\n", PROMPT: "refuse more\n"}, "same")
        for home in ("github", "forge"):
            self.assertEqual(self.asked(tip, [REVIEW, PROMPT], home=home), (PROMPT, "a change of this file always changes how a change is judged", set()))

    def test_later_plumbing_does_not_bring_back_an_approval_a_new_judgment_voided(self):
        strict = self.land({VERDICT: "stricter\n"}, "anew")
        self.assertEqual(self.asked(strict, [VERDICT])[0], VERDICT)
        tip = self.land({VERDICT: "stricter, tidied\n", REVIEW: "plumbing\n"}, "same")
        self.assertEqual(self.asked(tip, [REVIEW, VERDICT])[0], VERDICT)
        self.assertEqual(self.asked(tip, [REVIEW, VERDICT], base=strict), ("", "", set()))

    def test_a_text_nobody_listed_and_a_commit_nobody_has_void(self):
        self.assertEqual(self.asked(self.land({REVIEW: "quiet\n"}), [REVIEW])[0], REVIEW)
        self.assertEqual(self.asked("f" * 40, [REVIEW]), (REVIEW, "the checkout could not fetch them", set()))

    def test_only_main_s_list_counts(self):
        self.git("rm", "-q", judgment.PATH)
        self.git("commit", "-q", "-m", "no list yet")
        base = self.git("rev-parse", "HEAD")
        tip = self.land({REVIEW: "plumbing\n"}, "same")
        self.assertEqual(self.asked(tip, [REVIEW], base=base), ("", "", set()))
        self.assertIn("judgment.yml does not say", self.asked(base, [REVIEW], base=tip)[1])


if __name__ == "__main__":
    unittest.main()
