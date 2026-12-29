"""The tick for a business with no GitHub App (the sandbox, the lab's
docs/sandbox.md): with the repository variable AGENT_APP `none` it mints no
App token and its Plan and Act use the workflow's own token, which GitHub
limits to the control repository; with AGENT_TICK_CRON `off` the clock's
ticks are skipped (its heartbeat starts every tick); and a business that has
its own scripts/act_proof.py can ask for its proof act. With neither
variable set, the tick is what it was. An engine take overwrote the
sandbox's own tick on 2026-12-01 and it failed at the App token for a day:
this form is the engine's, so no take can take it away again."""

from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TICK = os.path.join(ROOT, ".github", "workflows", "tick.yml")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from test_way_back import as_a_tick  # noqa: E402
import account_source  # noqa: E402  (scripts/account_source.py: a business's own files)


def tick() -> str:
    """The tick, as it is without the input `way_back` (tests/test_way_back.py has that)."""
    with open(TICK, encoding="utf-8") as handle:
        return as_a_tick(handle.read())


def step(text: str, name: str) -> str:
    start = text.index(f"      - name: {name}\n")
    end = text.find("\n      - name: ", start + 1)
    return text[start:end if end != -1 else len(text)]


def truth(expression: str, **values) -> bool:
    """A GitHub expression of this file's shapes, read in Python: `a == 'b'`,
    `!=`, `&&`, `||`, parentheses; `vars.X` and `github.event_name` from
    `values`, an unset variable being ''."""
    text = expression
    text = re.sub(r"vars\.([A-Z_]+)", lambda m: repr(values.get(m.group(1), "")), text)
    text = text.replace("github.event_name", repr(values.get("event", "workflow_dispatch")))
    text = text.replace("&&", " and ").replace("||", " or ")
    return bool(eval(text, {"__builtins__": {}}, {}))  # noqa: S307 - our own file's expressions only


class NoApp(unittest.TestCase):
    def test_no_app_token_is_minted(self):
        text = tick()
        read, write = step(text, "Mint a read-only token for the organisation"), step(text, "Mint a write token for the repositories in the plan")
        self.assertIn("        if: vars.AGENT_APP != 'none'\n", read)
        self.assertIn("        if: steps.plan.outputs.write_repos != '' && steps.turn.outputs.turn == 'yes' && vars.AGENT_APP != 'none'\n", write)

    def test_plan_and_act_use_the_workflows_own_token_then_and_only_then(self):
        text = tick()
        self.assertIn("          GH_TOKEN: ${{ vars.AGENT_APP == 'none' && github.token || steps.read-token.outputs.token }}\n", step(text, "Plan"))
        self.assertIn("          WRITE_TOKEN: ${{ vars.AGENT_APP == 'none' && github.token || steps.write-token.outputs.token }}\n", step(text, "Act"))
        # A business with an App never falls back to the workflow's token
        # when its mint fails: the fallback is keyed on the variable alone.
        self.assertNotIn("steps.read-token.outputs.token || github.token", text)
        self.assertNotIn("steps.write-token.outputs.token || github.token", text)

    def test_with_no_variable_set_both_tokens_are_minted_as_before(self):
        text = tick()
        for name in ("Mint a read-only token for the organisation",):
            condition = re.search(r"(?m)^        if: (.*)$", step(text, name)).group(1)
            self.assertTrue(truth(condition), name)
            self.assertFalse(truth(condition, AGENT_APP="none"), name)


class Clock(unittest.TestCase):
    def condition(self) -> str:
        return re.search(r"(?m)^    if: (?:false && )?(vars\.AGENTS_ENABLED.*)$", tick()).group(1)

    def test_the_clock_is_skipped_only_when_the_business_says_off(self):
        c = self.condition()
        self.assertTrue(truth(c, AGENTS_ENABLED="true", event="schedule"), "no variable: the clock ticks as before")
        self.assertFalse(truth(c, AGENTS_ENABLED="true", AGENT_TICK_CRON="off", event="schedule"))
        self.assertTrue(truth(c, AGENTS_ENABLED="true", AGENT_TICK_CRON="off", event="workflow_dispatch"), "the heartbeat's ticks still run")
        self.assertFalse(truth(c, event="workflow_dispatch"), "the kill switch is unchanged")


class ProofAct(unittest.TestCase):
    def test_only_where_the_business_has_its_own_script(self):
        text = tick()
        proof = step(text, "Ask for the business's proof act")
        self.assertIn("        if: inputs.act_proof == 'yes' && hashFiles('scripts/act_proof.py') != ''\n", proof)
        self.assertIn("        run: python3 scripts/act_proof.py\n", proof)
        self.assertNotIn("secrets.", proof)
        self.assertIn("      act_proof:\n", text.split("jobs:")[0])
        # The engine has none: where the file exists it is a business's own,
        # listed in its .engine-business (the sandbox's).
        if os.path.exists(os.path.join(ROOT, "scripts", "act_proof.py")):
            self.assertIn("scripts/act_proof.py", account_source.own_files(ROOT), "a business's own file, never the engine's")


if __name__ == "__main__":
    unittest.main()
