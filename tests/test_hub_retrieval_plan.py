"""docs/hub-retrieval-test-plan.md (control#4067): the plan for testing the
hub's live-source retrieval names a CI command the Unit tests job really runs, defines the
successful-retrieval and source-failure checks, and names ticket 3015 as the prerequisite
for choosing the widget path and first source. No network."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLAN = ROOT / "docs" / "hub-retrieval-test-plan.md"
CI = ROOT / ".github" / "workflows" / "ci.yml"


def sections(text):
    """Each `## ` heading of the plan, with the text under it."""
    out, name = {}, None
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            out[name] = ""
        elif name:
            out[name] += line + "\n"
    return out


def job_runs(workflow, job_name):
    """The `run:` value of each step of the job whose `name:` is job_name, one entry per
    step: a plain value as written, a block (`run: |` or `>`) as its whole body, its lines
    joined by newlines. A line inside a longer script is not an entry of its own, so a
    command counts only when it is a step's entire script: a line that is heredoc data,
    continues an `echo` or is folded into another line never matches. Only a key of a step
    under the job's own `steps:` counts: a `run` key in the job's or a step's `env:` or
    `with:` is not executed, nor are comments or other jobs."""
    lines = workflow.splitlines()
    starts = [i for i, line in enumerate(lines) if re.match(r"^  [A-Za-z0-9_-]+:\s*$", line)
              and i > lines.index("jobs:")]
    for start, end in zip(starts, starts[1:] + [len(lines)]):
        block = lines[start:end]
        if not any(re.match(rf"^    name: {re.escape(job_name)}\s*$", line) for line in block):
            continue
        if "    steps:" not in block:
            return []
        first = block.index("    steps:") + 1
        steps = []
        for line in block[first:]:
            if line.strip() and len(line) - len(line.lstrip()) <= 4:
                break
            steps.append(line)
        items = [line for line in steps if re.match(r"^\s+- ", line)]
        if not items:
            return []
        item = len(items[0]) - len(items[0].lstrip())
        run_key = re.compile(rf"^(?:{' ' * item}- |{' ' * (item + 2)})run: (.*)$")
        commands = []
        for i, line in enumerate(steps):
            m = run_key.match(line)
            if not m:
                continue
            value = m.group(1).strip()
            if value not in ("|", ">", "|-", ">-"):
                commands.append(value)
                continue
            body = []
            for more in steps[i + 1:]:
                if more.strip() and len(more) - len(more.lstrip()) <= item + 2:
                    break
                if more.strip():
                    body.append(more.strip())
            commands.append("\n".join(body))
        return commands
    return []


def flat(text):
    return " ".join(text.split())


class Plan(unittest.TestCase):
    def setUp(self):
        self.text = PLAN.read_text()
        self.parts = sections(self.text)

    def test_names_a_command_the_unit_tests_job_runs(self):
        commands = re.findall(r"`([^`]+)`", self.parts.get("CI command", ""))
        ran = job_runs(CI.read_text(), "Unit tests")
        self.assertIn("bash tests/run_suite.sh tests", ran, "the Unit tests job's run steps, as parsed here")
        named = [c for c in commands if c in ran]
        self.assertTrue(named, f"no command of the plan's CI section is a run step of the Unit tests job: {commands}")
        for c in named:
            if c.startswith("bash "):
                self.assertTrue((ROOT / c.split()[1]).is_file(), c)

    def test_a_command_elsewhere_in_the_workflow_does_not_count(self):
        workflow = ("jobs:\n  test:\n    name: Unit tests\n    steps:\n      # run: bash a.sh\n"
                    "      - name: x\n        run: |\n          echo one\n          bash b.sh\n"
                    "  copy:\n    name: Other\n    steps:\n      - run: bash c.sh\n")
        self.assertEqual(job_runs(workflow, "Unit tests"), ["echo one\nbash b.sh"])
        self.assertEqual(job_runs(workflow, "Missing"), [])

    def test_a_run_key_in_an_env_or_with_mapping_does_not_count(self):
        workflow = ("jobs:\n  test:\n    name: Unit tests\n    env:\n      run: bash job-env.sh\n"
                    "    steps:\n      - name: x\n        env:\n          run: bash step-env.sh\n"
                    "        with:\n          run: bash step-with.sh\n        run: echo real\n"
                    "      - run: bash also-real.sh\n")
        self.assertEqual(job_runs(workflow, "Unit tests"), ["echo real", "bash also-real.sh"])

    def test_a_line_inside_a_longer_script_does_not_count(self):
        command = "bash tests/run_suite.sh tests"
        steps = {
            "heredoc data": f"run: |\n          cat > notes.txt <<'EOF'\n          {command}\n          EOF",
            "an echo's continuation": f"run: |\n          echo \\\n          {command}",
            "a folded line": f"run: >\n          echo\n          {command}",
        }
        for why, step in steps.items():
            workflow = f"jobs:\n  test:\n    name: Unit tests\n    steps:\n      - name: x\n        {step}\n"
            self.assertNotIn(command, job_runs(workflow, "Unit tests"), why)
        for step in (f"run: {command}", f"run: |\n          {command}"):
            workflow = f"jobs:\n  test:\n    name: Unit tests\n    steps:\n      - {step}\n"
            self.assertIn(command, job_runs(workflow, "Unit tests"), step)

    def test_defines_success_and_failure_checks(self):
        success = flat(self.parts.get("Successful retrieval", ""))
        failure = flat(self.parts.get("Source failure", ""))
        for check in ("Assert that the expected request reaches the selected source",
                      "the widget receives the returned item with the expected field mapping",
                      "a healthy source state",
                      "Assert that the replaced placeholder item is absent"):
            self.assertIn(check, success)
        for check in ("marks that source as failed with the corresponding safe reason",
                      "does not count it as a successful empty source",
                      "Compare against a valid empty response",
                      "should produce a healthy source with zero items",
                      "assert that a healthy source's items still reach the widget"):
            self.assertIn(check, failure)

    def test_links_bromi_3015_as_the_prerequisite(self):
        before_first_section = self.text.split("\n## ", 1)[0]
        self.assertRegex(before_first_section, r"\[ticket 3015\]\(https://github\.com/example-org/control/issues/3677\)")
        self.assertIn("prerequisite", before_first_section)
        self.assertIn("widget path", before_first_section)
        self.assertIn("first live source", before_first_section)

    def test_links_resolve(self):
        self.assertIn("](hub.md#summary-generator)", self.text, "the link to the hub summary fixture test")
        for target in re.findall(r"\]\(([^)#:]+\.md)(?:#([^)]+))?\)", self.text):
            path, anchor = target
            doc = PLAN.parent / path
            self.assertTrue(doc.is_file(), path)
            if anchor:
                headings = [re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-")
                            for h in re.findall(r"^#+ (.+)$", doc.read_text(), re.M)]
                self.assertIn(anchor, headings, f"{path}#{anchor}")


if __name__ == "__main__":
    unittest.main()
