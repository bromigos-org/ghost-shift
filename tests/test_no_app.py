"""A business with no GitHub App (the repository variable AGENT_APP is `none`:
the sandbox, the lab's docs/sandbox.md) mints no App token in any workflow.

Every `create-github-app-token` step of every engine workflow, in both forms
(scripts/account_source.py), is either guarded by `vars.AGENT_APP != 'none'`
in its own condition, or sits in a workflow that cannot run without an App
(NEEDS_APP, each with its reason): there the first job is skipped when
AGENT_APP is `none`, and every job that mints runs only after it.

And what the guarded mints handed on: every step that reads such a token
falls back to the workflow's own token when AGENT_APP is `none`, keyed on
the variable alone (a business with an App never falls back because its
mint failed), or goes without it, as NO_TOKEN lists with the reason.

3 Dec 2026: the schedule workflow's mints had no guard, and every scheduled
run of the sandbox failed at its first one ("The 'client-id' (or deprecated
'app-id') input must be set to a non-empty string") from 2 Dec on, while its
tick (tests/test_tick_no_app.py) ran."""

from __future__ import annotations

import os
import re
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import account_source  # noqa: E402

MINT = "actions/create-github-app-token@"
GUARD = "vars.AGENT_APP != 'none'"
FALLBACK = "${{{{ vars.AGENT_APP == 'none' && github.token || steps.{}.outputs.token }}}}"
# The scheduled jobs' reads and writes take their own App's token first, when
# the lab minted one (scripts/schedule_github.py token; docs/schedules.md, "The
# scheduled jobs' own budget"), and the fleet's App's mint only when it did not.
OWN = {"read-token": "own-read", "write-token": "own-write", "rerun-token": "own-rerun"}
# Mints only the fleet's App makes: the scheduled jobs' own App gives no such
# permission (scripts/schedule_github.py PERMISSIONS has no Variables).
FLEET_ONLY = {"variable-token": "Variables: write, for a paid runner's fallback (agentlib/paidbudget.py)"}
OWN_FALLBACK = "${{{{ vars.AGENT_APP == 'none' && github.token || steps.{}.outputs.token || steps.{}.outputs.token }}}}"
OWN_FIRST = "${{{{ steps.{}.outputs.token || steps.{}.outputs.token }}}}"

# The workflows that cannot run without an App, and why. Their first job is
# skipped when AGENT_APP is `none`; its name is given.
NEEDS_APP = {
    "work.yml": ("prepare", "a ghost's work reads and pushes to a target repository, which only the App's token reaches"),
    "review.yml": ("review", "a review reads a target repository's pull request, which only the App's token reaches"),
    "cache.yml": ("prepare", "a cache is built from a target repository's lock files, which only the App's token reaches"),
    "qa-environment.yml": ("publish", "a QA environment reads a target repository's pinned manifests, which only the App's token reaches"),
    "bench.yml": ("prepare", "the bench packs a case's repository at its starting commit, which only the App's token reaches"),
    "public-sync.yml": ("sync", "the public template's sync pushes to the public repository and the catalog's, which only the App's token reaches"),
}

# Steps that take a guarded mint's token as it is, so with no App they have
# none: (workflow, variable) -> why that is right.
NO_TOKEN = {
    ("tick.yml", "READ_TOKEN"): ("the kept answers' fetch falls back to the App only when the workflow's own token is spent, and the Status step reads "
                                 "with it to spare the workflow's own token; with no App both read with the workflow's own token"),
    ("schedule.yml", "WRITE_TOKEN"): "tickets go to target repositories, which the workflow's own token cannot reach; the digest says how many were not filed",
    ("schedule.yml", "RERUN_TOKEN"): "reruns and re-shoots are in target repositories, which the workflow's own token cannot reach; the digest says so",
    ("schedule.yml", "VARIABLE_TOKEN"): ("a paid runner's variable is in a target repository, which the workflow's own token cannot reach (nor set a "
                                         "variable); the digest says so, and Blacksmith's own spend limit still holds"),
}


def workflows() -> dict:
    """The engine's workflows (not a business's own, which its
    .engine-business lists), each in both forms."""
    own = account_source.own_workflows(ROOT)
    found = {}
    for name in sorted(os.listdir(WORKFLOWS)):
        if not name.endswith((".yml", ".yaml")) or name in own:
            continue
        with open(os.path.join(WORKFLOWS, name), encoding="utf-8") as handle:
            text = handle.read()
        for source in ("broker", "github-secrets"):
            found[(name, source)] = account_source.convert(text, name, source)
    return found


def code(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def jobs(text: str) -> dict:
    """{job: its block}, in order."""
    lines = code(text).splitlines()
    start = next(i for i, line in enumerate(lines) if line.rstrip() == "jobs:")
    found, current = {}, None
    for line in lines[start + 1:]:
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            found[current] = []
        elif current:
            found[current].append(line)
    return {name: "\n".join(body) for name, body in found.items()}


def steps(job: str) -> list:
    """Each step of a job's block, as text from its `- ` line."""
    return [piece for piece in re.split(r"(?m)^      - ", job)[1:]]


def condition(block: str, indent: str) -> str:
    match = re.search(rf"(?m)^{indent}if: (.*)$", block)
    if not match:
        return ""
    text = match.group(1).strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2].strip()
    return text


def parts(text: str) -> set[str]:
    """Atoms required on every branch: AND unions them, OR intersects them."""
    text = text.strip()
    if not text:
        return set()
    depth, quoted = 0, False
    operators = {"&&": [], "||": []}
    outer_end = None
    for index, char in enumerate(text):
        if char == "'":
            quoted = not quoted
        elif not quoted:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                assert depth >= 0, f"unbalanced condition: {text}"
                if depth == 0 and outer_end is None:
                    outer_end = index
            elif depth == 0 and text[index:index + 2] in operators:
                operators[text[index:index + 2]].append(index)
    assert not quoted and depth == 0, f"unbalanced condition: {text}"
    for operator in ("||", "&&"):
        if operators[operator]:
            boundaries = [-2, *operators[operator], len(text)]
            branches = [parts(text[left + 2:right]) for left, right in zip(boundaries, boundaries[1:])]
            return set.intersection(*branches) if operator == "||" else set.union(*branches)
    if text.startswith("(") and outer_end == len(text) - 1:
        return parts(text[1:-1])
    return {text}


def truth(expression: str, unset: tuple = (), **values) -> bool:
    """A step's condition read in Python: `vars.X` from `values` ('' when
    unset), any step's output as set but those of the steps in `unset`."""
    text = re.sub(r"vars\.([A-Z_]+)", lambda m: repr(values.get(m.group(1), "")), expression)
    for ident in unset:
        text = re.sub(rf"steps\.{re.escape(ident)}\.outputs\.[a-z_]+", "''", text)
    text = re.sub(r"steps\.[a-z_-]+\.outputs\.[a-z_]+", "'set'", text)
    text = text.replace("&&", " and ").replace("||", " or ").replace("!=", " != ").replace("==", " == ")
    return bool(eval(text, {"__builtins__": {}}, {}))  # noqa: S307 - our own files' expressions only


def mints(text: str):
    """(job, step id, the step's text) for every App token mint."""
    for job, block in jobs(text).items():
        for step in steps(block):
            if MINT in step:
                ident = re.search(r"(?m)^        id: ([A-Za-z0-9_-]+)$", step)
                yield job, ident.group(1) if ident else "", step


class EveryMint(unittest.TestCase):
    def test_every_mint_is_guarded_or_its_workflow_needs_an_app(self):
        for (name, source), text in workflows().items():
            where = f"{name} ({source})"
            for job, ident, step in mints(text):
                guarded = GUARD in parts(condition(step, "        "))
                if name in NEEDS_APP:
                    self.assertFalse(guarded, f"{where}: {job}/{ident}: its workflow needs an App; the job's gate says so, not the step")
                else:
                    self.assertTrue(guarded, f"{where}: {job}/{ident} mints an App token with no `if: ... {GUARD}`")

    def test_a_workflow_that_needs_an_app_runs_nothing_without_one(self):
        for (name, source), text in workflows().items():
            if name not in NEEDS_APP:
                continue
            first, why = NEEDS_APP[name]
            self.assertTrue(why, name)
            found = jobs(text)
            where = f"{name} ({source})"
            self.assertIn(GUARD, parts(condition(found[first], "    ")), f"{where}: job {first} must be skipped with no App")
            # Every other job runs only after that one: it needs its success,
            # or its start check's output (empty when it was skipped), or the
            # success of a job that does.
            after = {first}
            for _ in range(len(found)):
                for job, block in found.items():
                    held = parts(condition(block, "    "))
                    if any(f"needs.{other}.result == 'success'" in held or f"needs.{other}.outputs.start != ''" in held for other in after):
                        after.add(job)
            minting = {job for job, _ident, _step in mints(text)}
            self.assertTrue(minting, f"{where}: it mints nothing; take it off NEEDS_APP")
            self.assertLessEqual(minting, after, f"{where}: jobs that would mint without an App: {sorted(minting - after)}")

    def test_needs_app_lists_only_workflows_that_are_here(self):
        names = {name for name, _source in workflows()}
        own = account_source.own_workflows(ROOT)
        for name in NEEDS_APP:
            self.assertTrue(name in names or name in own, name)


class RequiredConditions(unittest.TestCase):
    def test_boolean_precedence_and_shared_guards(self):
        cases = {
            "a && (b || c)": {"a"},
            "a && b || c": set(),
            "(a && b) || (a && c)": {"a"},
            "((a && (b || c)))": {"a"},
            "always() && contains('a && (b || c)', 'b')": {"always()", "contains('a && (b || c)', 'b')"},
            "x == 'it''s || safe' && a": {"x == 'it''s || safe'", "a"},
        }
        for expression, required in cases.items():
            with self.subTest(expression=expression):
                self.assertEqual(parts(expression), required)

    def test_real_workflow_missing_app_guard_is_rejected_in_both_forms(self):
        for (name, source), text in workflows().items():
            if name not in NEEDS_APP:
                continue
            for replacement in ("true", f"({GUARD} || true)"):
                with self.subTest(source=source, replacement=replacement):
                    self.assertIn(GUARD, text)
                    mutated = text.replace(GUARD, replacement)
                    with patch(__name__ + ".workflows", return_value={(name, source): mutated}):
                        with self.assertRaisesRegex(AssertionError, "must be skipped with no App"):
                            EveryMint().test_a_workflow_that_needs_an_app_runs_nothing_without_one()

    def test_real_workflow_or_branch_cannot_escape_prepare(self):
        for (name, source), text in workflows().items():
            if name != "work.yml":
                continue
            with self.subTest(source=source):
                check = condition(jobs(text)["verify"], "    ")
                self.assertIn("needs.prepare.result == 'success'", parts(check))
                mutated = text.replace(check, f"({check}) || needs.prepare.outputs.review_only == 'true'")
                with patch(__name__ + ".workflows", return_value={(name, source): mutated}):
                    with self.assertRaisesRegex(AssertionError, "jobs that would mint without an App"):
                        EveryMint().test_a_workflow_that_needs_an_app_runs_nothing_without_one()


class TheTokens(unittest.TestCase):
    def test_every_reader_of_a_guarded_token_falls_back_or_goes_without(self):
        for (name, source), text in workflows().items():
            if name in NEEDS_APP:
                continue
            idents = {ident for _job, ident, _step in mints(text)}
            plain = code(text)
            for ident in idents:
                self.assertNotIn(f"steps.{ident}.outputs.token || github.token", plain,
                                 f"{name}: a failed mint never falls back; only the variable decides")
            for line in plain.splitlines():
                match = re.match(r"^\s+([A-Z_]+): (.*steps\.([a-z_-]+)\.outputs\.token.*)$", line)
                if not match or match.group(3) not in idents:
                    continue
                variable, value, ident = match.groups()
                if value == FALLBACK.format(ident) or (name == "schedule.yml" and value == OWN_FALLBACK.format(OWN.get(ident), ident)):
                    continue
                if name == "schedule.yml" and value == OWN_FIRST.format(OWN.get(ident), ident):
                    value = f"${{{{ steps.{ident}.outputs.token }}}}"
                self.assertEqual(value, f"${{{{ steps.{ident}.outputs.token }}}}", f"{name}: {variable}")
                self.assertIn((name, variable), NO_TOKEN, f"{name}: {variable} gets no token with no App and is not listed")

    def test_no_token_lists_only_what_is_there(self):
        texts = {name: text for (name, source), text in workflows().items() if source == "broker"}
        for (name, variable), why in NO_TOKEN.items():
            self.assertTrue(why)
            self.assertRegex(texts[name], rf"(?m)^\s+{variable}: \$\{{\{{ (?:steps\.own-[a-z]+\.outputs\.token \|\| )?steps\.[a-z_-]+\.outputs\.token \}}\}}$",
                             f"{name}: {variable}")


class Schedule(unittest.TestCase):
    """The scheduled job's own no-App form: its prepare and file jobs read
    with the workflow's own token, and nothing is minted."""

    def text(self) -> str:
        with open(os.path.join(WORKFLOWS, "schedule.yml"), encoding="utf-8") as handle:
            return handle.read()

    def test_no_mint_runs_with_no_app_and_the_reads_are_minted_as_before_with_one(self):
        found = list(mints(self.text()))
        self.assertEqual([(job, ident) for job, ident, _step in found],
                         [("prepare", "read-token"), ("file", "read-token"), ("file", "write-token"), ("file", "rerun-token"), ("file", "variable-token")])
        for job, ident, step in found:
            check = condition(step, "        ")
            if ident in FLEET_ONLY:
                self.assertFalse(truth(check, AGENT_APP="none"), f"{job}/{ident}")
                self.assertTrue(truth(check), f"{job}/{ident}: with no variable set")
                self.assertTrue(truth(check, AGENT_APP="sandbox-agent"), f"{job}/{ident}")
                continue
            own = (OWN[ident],)
            self.assertFalse(truth(check, unset=own, AGENT_APP="none"), f"{job}/{ident}")
            self.assertTrue(truth(check, unset=own), f"{job}/{ident}: with no variable set, as before")
            self.assertTrue(truth(check, unset=own, AGENT_APP="sandbox-agent"), f"{job}/{ident}")
            # With a token from the scheduled jobs' own App, the fleet's App mints nothing.
            self.assertFalse(truth(check), f"{job}/{ident}: minted although the own App's token came")

    def test_the_reads_use_the_workflows_own_token_with_no_app(self):
        found = jobs(self.text())
        for job, name in (("prepare", "Take the snapshot and build the prompt"), ("file", "Decide which tickets to file")):
            step = next(s for s in steps(found[job]) if s.startswith(f"name: {name}\n"))
            self.assertIn(f"          GH_TOKEN: {OWN_FALLBACK.format('own-read', 'read-token')}\n", step, f"{job}: {name}")


if __name__ == "__main__":
    unittest.main()
