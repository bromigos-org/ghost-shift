"""room/room.json is what scripts/room_files.py makes, and keeps the rules the lab's Job holds it to."""

import importlib.util
import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "broker"))
import room_files  # noqa: E402
import room_step  # noqa: E402
import room_work  # noqa: E402
import runchain  # noqa: E402

WORKFLOWS = room_files.files()
# the lab repository's own rules, where a checkout is named: its Job applies them in any case.
RULES = os.path.join(os.environ.get("HOMELAB_CHECKOUT", ""), "helm", "forgejo", "files", "room.py")


def strings(value):
    if isinstance(value, dict):
        for inner in value.values():
            yield from strings(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from strings(inner)
    elif isinstance(value, str):
        yield value


LABELS = {"work-lab.yml": "ghost-lab", "scan.yml": "ghost-scan", **{name: "ghost-run-arm64" for name in WORKFLOWS if name.endswith("-arm64.yml")}}


class RoomFiles(unittest.TestCase):
    # A copy for another business has no room of its own; that agents has the file is held in test_this_business.py.
    @unittest.skipUnless(os.path.isdir(os.path.join(ROOT, "room")), "a copy: the room is made from agents alone")
    def test_the_file_is_what_the_script_makes(self):
        self.assertEqual(room_files.main(["--check"]), 0, "run scripts/room_files.py and commit room/room.json")

    def test_each_step_the_broker_starts_in_the_room_has_its_file_and_its_job(self):
        steps = [(name, step) for chain in runchain.CHAINS.values() for name, step in chain.steps.items() if step.place == "room"]
        self.assertTrue(steps)
        steps += [(name, step.on(runchain.ARM64)) for name, step in steps if step.arm64]
        for name, step in steps:
            gate, job = WORKFLOWS[step.workflow]["jobs"]["gate"], WORKFLOWS[step.workflow]["jobs"]["run"]
            self.assertEqual(job["name"], step.job)
            self.assertNotEqual(gate["name"], step.job, "a claim goes by the job's name")
            self.assertIn(f"run_chain.py\" put {name}/out ", job["steps"][-1]["run"])
        self.assertEqual({step.workflow for _name, step in steps}, set(WORKFLOWS), "a file no step starts")

    def test_only_the_gate_may_ask_who_it_is_and_only_the_engine_gets_past_it(self):
        for name, doc in WORKFLOWS.items():
            with self.subTest(name):
                gate, job = doc["jobs"]["gate"], doc["jobs"]["run"]
                self.assertEqual((gate["enable-openid-connect"], gate["if"], len(gate["steps"])), (True, "github.actor == 'forge-engine'", 1))
                self.assertEqual(set(job), {"name", "needs", "runs-on", "timeout-minutes", "steps"})
                self.assertEqual((job["needs"], gate["runs-on"], job["runs-on"]), ("gate", "ghost-gate", LABELS.get(name, "ghost-run")))
                self.assertLess(job["timeout-minutes"], 185 if name == "scan.yml" else 110, "the runner itself stops there")

    def test_the_claim_comes_first_and_the_forges_token_goes_no_further(self):
        for name, doc in WORKFLOWS.items():
            with self.subTest(name):
                first, *rest = doc["jobs"]["run"]["steps"]
                self.assertTrue(first["run"].endswith('/claim.py"\n'))
                self.assertFalse([step for step in rest if "github.token" in json.dumps(step) or "FORGE_TOKEN" in json.dumps(step)])
                self.assertFalse([step for step in rest if "uses" in step], "no action: its download is outside what the pod is given")
        inside = {found.strip() for text in strings(WORKFLOWS) for found in re.findall(r"\$\{\{(.*?)\}\}", text)}
        self.assertEqual({found for found in inside if not found.startswith("github.actor ==")}, {"github.token", "inputs.start", "inputs.step", "inputs.try"})

    def test_the_labs_run_is_the_writers_in_another_pod(self):
        """Nothing in it is more than the writer's file: what its pod may do is its runner's, and who gets it the broker's word."""
        said = json.dumps(WORKFLOWS["work.yml"]).replace('"Work"', '"Work in the lab"').replace('"work $', '"work in the lab $').replace('"Agent"', '"Agent (lab)"')
        self.assertEqual(json.loads(said.replace('"ghost-run"', '"ghost-lab"').replace(" put agent/", " put agent-lab/").replace('.py\\" work\\n', '.py\\" work-lab\\n')), WORKFLOWS["work-lab.yml"])
        self.assertEqual([name for name, doc in WORKFLOWS.items() if doc["jobs"]["run"]["runs-on"] == room_files.LAB_LABEL], ["work-lab.yml"])

    def test_a_file_for_arm64_is_the_other_one_on_another_machine(self):
        """Every file whose label is `ghost-run` gets an amd64 machine; the arm64 ones have a label of their own, and say to the claim what they are for."""
        self.assertEqual({name for name, doc in WORKFLOWS.items() if doc["jobs"]["run"]["runs-on"] == room_files.ARM64_LABEL}, {name for name in WORKFLOWS if name.endswith("-arm64.yml")})
        self.assertEqual(sorted(name for name in WORKFLOWS if name.endswith("-arm64.yml")), ["gate-arm64.yml", "second-review-arm64.yml", "tests-arm64.yml", "work-arm64.yml"])
        for name, doc in WORKFLOWS.items():
            said = doc["jobs"]["run"]["steps"][0]["env"].get("RUN_MACHINE")
            self.assertEqual(said, "arm64" if name.endswith("-arm64.yml") else None, name)
            if said:
                text = json.dumps(doc).replace(', "RUN_MACHINE": "arm64"', "").replace(" on arm64", "").replace("arm64 ", "", 1).replace(" (arm64)", "").replace("ghost-run-arm64", "ghost-run")
                self.assertEqual(json.loads(text), WORKFLOWS[name.replace("-arm64", "")], name)

    def test_what_each_file_runs_is_a_script_that_knows_it(self):
        for name, doc in WORKFLOWS.items():
            ran = re.findall(r'scripts/(room_[a-z]+)\.py" ([a-z-]+)\n', doc["jobs"]["run"]["steps"][1]["run"])
            self.assertEqual(len(ran), 1, name)
            script, file = ran[0]
            self.assertEqual(file + ".yml", name.replace("-arm64", ""))
            known = {command.file for command in room_work.COMMANDS.values()} if script == "room_work" else {f for command in room_step.COMMANDS.values() for f in command.files}
            self.assertIn(file, known)

    @unittest.skipUnless(os.path.isfile(RULES), "HOMELAB_CHECKOUT names no checkout of lab-infra")
    def test_the_labs_own_rules(self):
        spec = importlib.util.spec_from_file_location("room_rules", RULES)
        rules = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rules)
        self.assertEqual((room_files.FIRST, room_files.GROUP, tuple(room_files.INPUTS)), (rules.FIRST, rules.group("forge-engine"), rules.INPUTS))
        for name, doc in WORKFLOWS.items():
            self.assertEqual(rules.workflow_faults(doc, doc["jobs"]["run"]["name"], "forge-engine", "ghost-gate", LABELS.get(name, "ghost-run")), [], name)


if __name__ == "__main__":
    unittest.main()
