"""The tick and the session run on the lab's forge against GitHub's, step by step (.forgejo/workflows/tick.yml, sessions-tick.yml;
docs/security.md, "Whose tick counts").

Each side's file is written by hand, and on 25 December 2026 the forge's lacked three steps of GitHub's: nobody had been asked. So
every step of GitHub's file is named here: the forge has it too (`SAME`), or does it another way (`OTHERWISE`), or leaves it out, and
why (`LEFT_OUT`). A step nobody has decided about fails this test. So does a new variable a shared step gets at GitHub alone
(`ENV_LEFT_OUT`), and another command in it."""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HINT = "decide whether the forge's file needs it: add it there, or name it here with the reason"

# {file: {GitHub's step: the forge's that do the same}}, where the name isn't the same.
OTHERWISE = {
    "tick.yml": {
        "Fetch the ready tracker items and the ledgers from the lab": ("Fetch the ready tracker items", "Fetch the ledgers from the lab"),
        "Upload what the session store needs": ("Hand it to the session store",),
    },
    "sessions-tick.yml": {},
}
LEFT_OUT = {
    "tick.yml": {
        "Ask for the business's proof act": "a start on the forge has no input to ask for it, and only a business with scripts/act_proof.py has one (the sandbox)",
        "Mint a read-only token for the organisation": "no App's key is on the forge: the broker lends a token for what still lives at GitHub (scripts/tick_github.py)",
        "Mint a write token for the next starts": "no App's key is on the forge: every write goes through the broker",
        "Mint a write token for the repositories in the plan": "no App's key is on the forge: every write goes through the broker",
        "Fetch what the last Plan kept": "it saves GitHub calls for the control repository's own ledgers and runs, which are the forge's there",
        "Keep what Plan read for the next tick": "the same, and the forge has no API that reads an artifact back",
        "Keep this cycle's plan": "every job of the repository could read an artifact there; the plan goes to the session store (\"Hand it to the session store\")",
        "Upload this cycle's plan": "the same",
        "Start the session store's run": "sessions-tick.yml's own schedule there is every ten minutes",
        "Remove the plan and the feed": "the pod has this one job, and its disk goes with it",
        **dict.fromkeys(("Which repository goes back", "Mint a token for the tickets of the repository that goes back", "Take its tickets back to GitHub, or say what that would be"),
                        "a start on the forge has no input, and no App's key is there: a repository's tickets go back from GitHub's file (docs/forge-main.md)"),
    },
    "sessions-tick.yml": {},
}
# What the forge alone has.
FORGE_ONLY = {"tick.yml": {"Ask whether this side's tick counts"}, "sessions-tick.yml": set()}
# {a variable of a shared step at GitHub alone: why}.
ENV_LEFT_OUT = {
    "tick.yml": {
        "CONTROL_TOKEN": "the control repository is asked through the broker", "READ_TOKEN": "as above", "WRITE_TOKEN": "as above",
        "GH_TOKEN": "the broker lends one to the script that needs it",
        "TICK_BY": "a start on the forge has no input",
        "AGENT_TICK_LANE": "it names GitHub's runner; the forge's is the label `tick`",
        "AGENTS_STATUS_PAGE": "GitHub's outage must not stop what runs on the forge",
    },
    "sessions-tick.yml": {
        "CONTROL_TOKEN": "the control repository is asked through the broker",
        "SESSIONS_TICK": "a start on the forge has no input",
        "SESSIONS_BACKFILL": "it copies two months of GitHub's comments once, and that is done before the engine moves",
        "SESSIONS_WHOLE": "it compares every ledger with GitHub's comments once, and that is done before the engine moves; there the store is the source, and session_tick.py refuses it",
    },
}
# A shared step whose command is another one there.
OWN_COMMAND = {"Check out this repository": "no action from outside runs in a job that can prove it is the tick"}


def read(folder: str, name: str) -> str:
    with open(os.path.join(ROOT, folder, "workflows", name), encoding="utf-8") as handle:
        return handle.read()


def block(text: str, key: str, indent: int) -> str:
    """What stands under `key:` at this indent, as the lines deeper than it."""
    found = re.search(rf"^ {{{indent}}}{key}:[ ]*\|?[ ]*(\S.*)?\n((?:(?: {{{indent + 1}}}.*|[ ]*)\n)*)", text + "\n", re.M)
    return "" if found is None else (found.group(1) or "") + "\n" + found.group(2)


def names(text: str) -> list:
    """The variables of an `env:` block."""
    return re.findall(r"^\s+([A-Z][A-Z0-9_]*):", text, re.M)


def steps(text: str) -> dict:
    """{a step's name: its text}, in order. A step without a name would be out of this test's sight: refused."""
    body = text[text.index("\n    steps:\n"):]
    parts = re.split(r"^      - ", body, flags=re.M)[1:]
    found = {}
    for part in parts:
        named = re.match(r"name: (.+)\n", part)
        if named is None or named.group(1) in found:
            raise AssertionError(f"a step without a name of its own: {part[:80]!r}")
        found[named.group(1)] = "        " + part
    return found


def whole_env(text: str) -> set:
    return set(names(block(text, "env", 0))) | set(names(block(text, "env", 4)))


def told(github: str, forge: str, file: str) -> list:
    """What nobody has decided about, in words; [] when the two files agree with the tables above."""
    here, there = steps(github), steps(forge)
    otherwise, left_out, env_out = OTHERWISE[file], LEFT_OUT[file], ENV_LEFT_OUT[file]
    out = []
    for name, text in here.items():
        if name in left_out:
            if name in there:
                out.append(f"both files have {name!r}, and it is named as left out")
            continue
        others = otherwise.get(name, (name,))
        missing = [other for other in others if other not in there]
        if missing:
            out.append(f"GitHub's {file} has the step {name!r} and the forge's lacks {missing}: {HINT}")
            continue
        if name in otherwise:
            continue
        mine = set(names(block(text, "env", 8))) - set(names(block(there[name], "env", 8))) - whole_env(forge)
        out += [f"the step {name!r} has {variable} at GitHub alone: {HINT}" for variable in sorted(mine - set(env_out))]
        if name not in OWN_COMMAND and block(text, "run", 8).split() != block(there[name], "run", 8).split():
            out.append(f"the step {name!r} runs another command there")
    out += [f"{name!r} is in this test and no longer in GitHub's {file}" for name in (*otherwise, *left_out) if name not in here]
    known = {other for name in here for other in otherwise.get(name, (name,))} | FORGE_ONLY[file]
    out += [f"the forge's {file} has the step {name!r}, which GitHub's lacks: name it in FORGE_ONLY, or give it to GitHub's" for name in there if name not in known]
    order = [there_at for name in here if name not in left_out for other in otherwise.get(name, (name,)) for there_at in [list(there).index(other)] if other in there] \
        if not out else []
    if order != sorted(order):
        out.append("the shared steps come in another order")
    return out


@unittest.skipUnless(os.path.exists(os.path.join(ROOT, ".forgejo", "workflows", "tick.yml")), "a business whose tick has no file for the forge")
class ForgeTickSteps(unittest.TestCase):
    def test_every_step_at_github_is_decided_for_the_forge(self):
        for file in LEFT_OUT:
            with self.subTest(file=file):
                self.assertEqual(told(read(".github", file), read(".forgejo", file), file), [])

    def test_what_nobody_decided_is_told(self):
        """The test itself, on changed copies: each change is told by its name."""
        github, forge = read(".github", "tick.yml"), read(".forgejo", "tick.yml")
        new = "      - name: A new step\n        env:\n          X: y\n        run: python3 scripts/new.py\n\n"
        act = "      - name: Act\n        id: act\n"
        self.assertIn(act, github)
        self.assertIn(act, forge)
        moved = "      - name: Open the tickets of a repository that moved\n"
        for change, here, there in (("GitHub's gets a step", github.replace(act, new + act), forge),
                                    ("the forge's loses one", github, forge.replace(moved, "      - name: Something else\n")),
                                    ("the forge's gets one", github, forge.replace(act, new + act)),
                                    ("a variable at GitHub alone", re.sub(r"(      - name: Act\n(?:        .*\n)*?        env:\n)", r"\1          NEW_WORD: x\n", github), forge),
                                    ("another command", github.replace("run: python3 scripts/reopen.py", "run: python3 scripts/reopen.py --all"), forge),
                                    ("a step goes at GitHub", github.replace("- name: Remove the plan and the feed", "- name: Remove the files"), forge)):
            with self.subTest(change=change):
                self.assertNotEqual((here, there), (github, forge), "the change took")
                self.assertNotEqual(told(here, there, "tick.yml"), [])
        with self.assertRaises(AssertionError):
            steps(github.replace(act, "      - run: true\n" + act))

    def test_a_step_that_changes_something_waits_for_the_brokers_yes(self):
        """On the forge nothing after Plan runs in a tick that doesn't count, but the lines about itself."""
        found = steps(read(".forgejo", "tick.yml"))
        after = list(found)[list(found).index("Ask whether this tick still counts") + 1:]
        own = {"Write down what this run spent of GitHub's allowances": "steps.first.outputs.turn == 'yes'", "Say that the session store is away": "steps.plan.outputs.store_away != ''"}
        for name in after:
            with self.subTest(step=name):
                self.assertIn(own.get(name, "steps.turn.outputs.turn == 'yes'"), block(found[name], "if", 8))
        self.assertEqual(after[-2:], ["Open the tickets of a repository that moved", "Say that the session store is away"], "a long part, then the red end")



FORGE_FILES = os.path.join(ROOT, ".forgejo", "workflows")


@unittest.skipUnless(os.path.isdir(FORGE_FILES), "a business without workflows for the forge")
class SchedulesNobodyRuns(unittest.TestCase):
    """Forgejo makes a scheduled job wherever the file is, the working copies too, and asks the job's `if` only when a runner takes it. On
    26 December 2026 626 such jobs waited there for a runner that never comes; each ends after 24 to 30 hours."""

    ON = "(vars.AGENT_FORGE_TICK == 'forge' || vars.AGENT_FORGE_TICK == 'shadow')"

    def test_the_shadow_s_plan_is_told_what_runs_on_the_forge(self):
        flow = read(".forgejo", "tick-shadow.yml")
        self.assertIn('run: python3 scripts/lead_tick.py runs "$RUNNER_TEMP/lead.json"', flow)
        self.assertIn('--lead "$RUNNER_TEMP/lead.json"', flow)
        self.assertNotIn("lead_tick.py fetch", flow, "that takes the real tick's turn at the lead's requests")

    def test_a_schedule_leaves_no_pile_where_it_is_off(self):
        """Off is every other word too (`off`), and none. Off, each start ends the one before it and asks for the label no runner has, which the
        lab counts as waiting for nobody (lab-infra helm/forgejo actions_exporter.py). On, none is cut short, and a shadow or a session run
        never ends a tick: each file has its own group."""
        groups = {}
        for name in sorted(os.listdir(FORGE_FILES)):
            text = read(".forgejo", name)
            if not re.search(r"^  schedule:", text, re.M):
                continue
            with self.subTest(file=name):
                found = re.fullmatch(r"\n  group: \$\{\{ " + re.escape(self.ON) + r" && '([a-z-]+)' \|\| 'agents-tick-off' \}\}\n"
                                     r"  cancel-in-progress: \$\{\{ vars\.AGENT_FORGE_TICK != 'forge' && vars\.AGENT_FORGE_TICK != 'shadow' \}\}\n\s*", block(text, "concurrency", 0))
                self.assertIsNotNone(found, block(text, "concurrency", 0))
                groups[name] = found.group(1)
                self.assertEqual(re.findall(r"^    runs-on: (.*)$", text, re.M), ["${{ " + self.ON + " && 'tick' || 'tick-off' }}"])
        self.assertEqual(groups, {"tick.yml": "agents-tick", "sessions-tick.yml": "agents-sessions", "tick-shadow.yml": "agents-tick-shadow"},
                         "a new schedule on the forge: decide here what keeps it from piling up where nobody runs it")


if __name__ == "__main__":
    unittest.main()
