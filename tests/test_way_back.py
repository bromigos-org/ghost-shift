"""tick.yml with the input `way_back`: a run that takes a repository's tickets
back to GitHub (scripts/reopen.py `back`; docs/forge-main.md, "The tickets,
before it goes back"), and nothing a tick does. It is the tick's own job, so no
other job gets an identity token or an App's token for it; what keeps it from
planning or starting anything is each step's `if`. Read here step by step."""

import os
import re
import sys
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
from agentlib import config, markers, starts  # noqa: E402
import heartbeat  # noqa: E402
import plan_kept  # noqa: E402
import reopen  # noqa: E402
import ticklimits  # noqa: E402
import wake_tick  # noqa: E402

ROOT = config.repo_root()
OWN = ["Which repository goes back", "Mint a token for the tickets of the repository that goes back", "Take its tickets back to GitHub, or say what that would be"]
SHARED = ["Check out this repository", "Check the runner"]


def tick() -> str:
    with open(os.path.join(ROOT, ".github", "workflows", "tick.yml"), encoding="utf-8") as handle:
        return handle.read()


def as_a_tick(text: str) -> str:
    """The file, or a job of it, as it is without the input: for the tests that hold the tick itself, step by step. What is taken out here is held below."""
    for name in OWN:
        text = re.sub(rf"(?m)^      - name: {re.escape(name)}\n(?:        .*\n|\n)*", "", text)
    text = text.replace("        if: inputs.way_back == ''\n", "").replace("        if: inputs.way_back == '' && ", "        if: ")
    text = text.replace("${{ inputs.way_back && 'agents-way-back' || 'agents-tick' }}", "agents-tick").replace("${{ inputs.way_back && (vars.AGENT_LANE || 'ubuntu-latest') || ", "${{ ")
    text = text.replace("${{ inputs.way_back && 60 || 30 }}", "30").replace("${{ inputs.way_back && 'tickets' || 'tick' }}", "tick")
    return re.sub(r"(?m)^      way_back(?:_do)?:\n(?:        .*\n)*", "", text)


def steps(text: str) -> list:
    """[(name, id, condition)] of every step, in order. One without a name counts too."""
    out = []
    for part in re.split(r"^      - ", text[text.index("\n    steps:\n"):], flags=re.M)[1:]:
        lines = ("        " + part).split("\n")
        said = {key: next((line.split(": ", 1)[1] for line in lines if line.startswith(f"        {key}: ")), "") for key in ("name", "id", "if")}
        out.append((said["name"] or f"no name: {part[:40]!r}", said["id"], said["if"]))
    return out


def runs(text: str, way_back: str) -> list:
    """The steps that may run with this input. Whatever else a condition asks
    (a variable, another input, a file, the event) is taken as given, so only
    the input itself, or a step it skipped, keeps one from running."""
    ran, out = set(), []
    for name, step, condition in steps(text):
        said = re.sub(r"^\$\{\{ (.*) \}\}$", r"\1", condition)
        said = re.sub(r"(?<![\w.])(?:vars|github|inputs)\.(?!way_back\b)\w+ [!=]= '[^']*'|hashFiles\('[^']*'\) [!=]= ''|\((?:!cancelled\(\))\)|always\(\)|success\(\)", "True", said)
        said = re.sub(r"inputs\.way_back\b", repr(way_back), said)
        # What a skipped step gives is empty, and what one gives that ran may be anything.
        said = re.sub(r"steps\.([\w-]+)\.\w+(?:\.\w+)? ([!=]=) ('[^']*')", lambda m: "True" if m[1] in ran else f"({'\"skipped\"' if '.outcome' in m[0] else '\"\"'} {m[2]} {m[3]})", said)
        said = said.replace("&&", " and ").replace("||", " or ")
        if re.search(r"(?<![\w'\"])(?!(?:True|and|or|not)\b)[A-Za-z_]\w*(?=[.(\w\s]|$)(?![^']*'(?:[^']*'[^']*')*[^']*$)", said):
            raise AssertionError(f"{name}: a condition this test can't read: {condition}")
        if not condition or eval(said, {"__builtins__": {}}, {}):  # noqa: S307 - our own file's conditions only
            ran.add(step)
            out.append(name)
    return out


class TheWayBackInTheTick(unittest.TestCase):
    def test_with_the_input_only_its_own_steps_run(self):
        self.assertEqual(runs(tick(), "acme/app"), SHARED + OWN, "a step of the tick needs `inputs.way_back == ''` in its `if`, or has to wait for a step that has it")

    def test_a_tick_runs_none_of_them(self):
        ordinary = runs(tick(), "")
        self.assertEqual(ordinary, [name for name, _id, _if in steps(tick()) if name not in OWN], "and every one of its own may run as before")

    def test_a_step_that_forgets_it_is_told(self):
        """This test itself, on changed copies."""
        text, plan = tick(), "      - name: Plan\n"
        self.assertIn(plan, text)
        for label, new in {"no condition": "", "a variable's": "        if: vars.AGENT_BROKER_URL != ''\n", "whatever happened": "        if: (!cancelled())\n", "always": "        if: always()\n",
                           "what a step that runs gives": "        if: steps.back.outputs.repo != ''\n", "another input's": "        if: inputs.by == ''\n",
                           "what a skipped step doesn't give": "        if: steps.plan.outputs.actions != '0'\n", "either": "        if: inputs.way_back == '' || vars.X == 'y'\n"}.items():
            with self.subTest(label):
                changed = text.replace(plan, f"      - name: A new step\n{new}        run: 'true'\n\n{plan}", 1)
                self.assertIn("A new step", runs(changed, "acme/app"))
        without = text.replace("        if: inputs.way_back == ''\n", "", 1)
        self.assertNotEqual(runs(without, "acme/app"), SHARED + OWN)
        with self.assertRaisesRegex(AssertionError, "can't read"):
            runs(text.replace(plan, f"      - name: A new step\n        if: fromJSON(x)\n        run: 'true'\n\n{plan}", 1), "acme/app")

    def test_its_queue_and_its_runner(self):
        """The ticks are stopped then: one waits for a runner that never comes. It must not hold this run, nor lose its place to it."""
        text = tick()
        self.assertIn("\nconcurrency:\n  group: ${{ inputs.way_back && 'agents-way-back' || 'agents-tick' }}\n  cancel-in-progress: false\n", text)
        self.assertIn("\n    runs-on: ${{ inputs.way_back && (vars.AGENT_LANE || 'ubuntu-latest') || vars.AGENT_TICK_LANE || ", text)

    def test_its_token_is_one_repositorys_tickets(self):
        text = tick()
        mint = text[text.index(f"      - name: {OWN[1]}\n"):text.index(f"      - name: {OWN[2]}\n")]
        self.assertEqual(re.findall(r"(?m)^          (repositories|permission-.*): (.*)$", mint),
                         [("repositories", "${{ steps.back.outputs.repo }}"), ("permission-issues", "${{ inputs.way_back_do == 'yes' && 'write' || 'read' }}"), ("permission-pull-requests", "read")])
        self.assertEqual(text.count("steps.back-token."), 1, "for one step")
        self.assertEqual(text.count("inputs.way_back }}"), 1, "the input's own words reach the step that checks them, and no other")

    def test_the_other_way_round_is_only_longer(self):
        """`over`: what each tick does by itself, for one repository and up to 50 minutes. It writes nothing at GitHub."""
        text = tick()
        step = text[text.index(f"      - name: {OWN[2]}\n"):text.index("      - name: Preflight\n")]
        self.assertIn('        run: python3 scripts/reopen.py "${OVER:-back}" "$REPO" ${DO:+do}\n', step)
        self.assertEqual(text.count("          OVER: ${{ inputs.way_back_do == 'over' && 'over' || '' }}\n"), 2)
        ticks, tickets = ticklimits.of_file()
        self.assertEqual((ticks, tickets), (30, 60))
        self.assertLess(reopen.OVER_SECONDS, (tickets - 5) * 60, "its App token ends after an hour, and the job")
        for other in (25, "25", "${{ inputs.way_back && 60 || inputs.minutes }}", "${{ inputs.by && 60 || 25 }}"):
            with self.subTest(other), self.assertRaisesRegex(AssertionError, "in a form this doesn't know"):
                ticklimits.limits(str(other))

    def test_what_looks_for_a_tick_looks_past_it(self):
        """By the run's name: else no tick would start in that hour, and the session store would wait for its file."""
        self.assertIn("\nrun-name: ${{ inputs.way_back && '" + starts.TICKETS + "' || 'tick' }}\n", tick())
        self.assertEqual([starts.a_tick(run) for run in ({"display_title": "tickets"}, {"display_title": "tick"}, {}, {"display_title": None})], [False, True, True, True])
        going = {"id": 5, "status": "in_progress", "display_title": "tickets", "path": ".github/workflows/tick.yml", "head_branch": "main", "event": "workflow_dispatch",
                 "created_at": "2026-12-28T20:00:00Z"}
        for run, there in ((going, False), ({**going, "display_title": "tick"}, True)):
            gh = types.SimpleNamespace(workflow_runs=lambda *_a, run=run, **_k: [run], repo=lambda *_a: {"default_branch": "main"}, dispatch=lambda *a: None)
            self.assertEqual(heartbeat.tick_on_its_way(gh, "acme", "agents") is not None, there)
            cfg = types.SimpleNamespace(org="acme", control_repo="agents")
            self.assertEqual(bool(plan_kept.candidates(gh, cfg, "main", 9, markers.parse_time("2026-12-28T20:30:00Z"))), there)
            self.assertEqual(reopen.under_way(cfg, gh), not there)
            waiting = types.SimpleNamespace(workflow_runs=lambda *_a, run=run: [{**run, "status": "queued"}], dispatch=lambda *a: None)
            self.assertEqual("None was started" in wake_tick.wake(waiting, "acme", "agents", "main", "review"), there)

    def test_no_script_gives_the_input(self):
        """A person does, by hand; the script refuses the rest (tests/test_reopen.py)."""
        found = []
        for folder in ("scripts", "broker", "lead", "sessions", "mergequeue", "controller"):
            for at, folders, files in os.walk(os.path.join(ROOT, folder)):
                folders[:] = [name for name in folders if name not in ("tests", "__pycache__")]
                for name in files:
                    if name.endswith((".py", ".sh")):
                        with open(os.path.join(at, name), encoding="utf-8") as handle:
                            text = handle.read()
                        # The converter has the steps of the tick themselves, each with its condition.
                        if re.search(r"way_back", text.replace("inputs.way_back == ''", "")):
                            found.append(name)
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
