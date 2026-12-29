"""The lab's vetted skills library in every writer's run (agentlib/skilllibrary.py;
docs/how-it-works.md, "The skills library"): only the shell image's own
library, only the skills for the run's role, linked where each harness looks,
and the writer's uses read from its transcript."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import claims, claude_cli, skilllibrary, transcript

TRUSTED = lambda path, st: True  # noqa: E731  (a test library is the test's own; the image's is root's)


def skill_md(name: str, description: str = "") -> str:
    return f"---\nname: {name}\ndescription: {description or 'Does ' + name + '.'}\nlicense: MIT\n---\n\n# {name}\n"


def make_library(root: str, entries: list, files: dict | None = None) -> str:
    os.makedirs(root, exist_ok=True)
    for entry in entries:
        name = entry["name"]
        os.makedirs(os.path.join(root, name), exist_ok=True)
        with open(os.path.join(root, name, "SKILL.md"), "w", encoding="utf-8") as handle:
            handle.write((files or {}).get(name, skill_md(name)))
    with open(os.path.join(root, "library.json"), "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "skills": entries}, handle)
    return root


ENTRIES = [
    {"name": "test-driven-development", "roles": ["*"], "origin": "https://github.com/obra/superpowers@522986dabe61", "licence": "MIT"},
    {"name": "webapp-testing", "roles": ["tester", "designer"], "origin": "https://github.com/anthropics/skills@c82f95bc9d46", "licence": "Apache-2.0"},
    {"name": "blender-render", "roles": ["designer"], "origin": "lab-infra", "licence": "MIT OR Apache-2.0"},
]


class Loading(unittest.TestCase):
    def test_the_library_and_each_role_s_picks(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = skilllibrary.load(make_library(os.path.join(tmp, "lib"), ENTRIES), trusted=TRUSTED)
            self.assertEqual((library.problem, library.refused), ("", []))
            self.assertEqual(library.names(), ["test-driven-development", "webapp-testing", "blender-render"])
            pick = lambda role: [s.name for s in skilllibrary.pick(library, role)]  # noqa: E731
            self.assertEqual(pick("coder"), ["test-driven-development"])
            self.assertEqual(pick("tester"), ["test-driven-development", "webapp-testing"])
            self.assertEqual(pick("designer"), ["test-driven-development", "webapp-testing", "blender-render"])
            self.assertEqual(pick(""), ["test-driven-development"], "no role is the Builder's")
            self.assertEqual(library.skills[1].description, "Does webapp-testing.")

    def test_no_library_is_no_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = skilllibrary.load(os.path.join(tmp, "none"), trusted=TRUSTED)
            self.assertEqual((library.skills, library.problem), ([], ""))

    def test_a_library_the_run_could_change_is_not_used(self):
        # The test's own folder is the run user's, never root's: the default trust refuses it.
        with tempfile.TemporaryDirectory() as tmp:
            library = skilllibrary.load(make_library(os.path.join(tmp, "lib"), ENTRIES))
            self.assertEqual(library.skills, [])
            self.assertIn("not the image's own", library.problem)

    def test_a_linked_library_folder_is_not_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = make_library(os.path.join(tmp, "real"), ENTRIES)
            os.symlink(real, os.path.join(tmp, "lib"))
            library = skilllibrary.load(os.path.join(tmp, "lib"), trusted=TRUSTED)
            self.assertEqual(library.skills, [])
            self.assertIn("a link", library.problem)

    def test_bad_entries_are_left_out_with_why(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "lib")
            entries = [*ENTRIES,
                       {"name": "Bad_Name", "roles": ["*"]},
                       {"name": "no-roles", "roles": []},
                       {"name": "other-name", "roles": ["*"]},
                       {"name": "linked", "roles": ["*"]},
                       {"name": "test-driven-development", "roles": ["*"]}]
            make_library(root, [e for e in entries if e["name"] not in ("Bad_Name", "linked")], files={"other-name": skill_md("someone-else")})
            outside = os.path.join(tmp, "outside")
            os.makedirs(outside)
            with open(os.path.join(outside, "SKILL.md"), "w", encoding="utf-8") as handle:
                handle.write(skill_md("linked"))
            os.symlink(outside, os.path.join(root, "linked"))
            with open(os.path.join(root, "library.json"), "w", encoding="utf-8") as handle:
                json.dump({"version": 1, "skills": entries}, handle)
            library = skilllibrary.load(root, trusted=TRUSTED)
            self.assertEqual(library.names(), ["test-driven-development", "webapp-testing", "blender-render"])
            why = dict(library.refused)
            self.assertIn("not a skill name", why["Bad_Name"])
            self.assertIn("roles", why["no-roles"])
            self.assertIn("names another skill", why["other-name"])
            self.assertIn("not the image's own", why["linked"], "a skill folder that is a link is never followed")
            self.assertIn("named twice", why["test-driven-development"])

    def test_a_manifest_of_another_shape_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_library(os.path.join(tmp, "lib"), ENTRIES)
            for text in ("{", json.dumps({"version": 2, "skills": []}), json.dumps({"version": 1})):
                with open(os.path.join(root, "library.json"), "w", encoding="utf-8") as handle:
                    handle.write(text)
                library = skilllibrary.load(root, trusted=TRUSTED)
                self.assertEqual(library.skills, [], text)
                self.assertTrue(library.problem, text)


class Mounting(unittest.TestCase):
    def test_links_where_each_harness_looks(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = skilllibrary.load(make_library(os.path.join(tmp, "lib"), ENTRIES), trusted=TRUSTED)
            home, claude_dir = os.path.join(tmp, "home"), os.path.join(tmp, "claude")
            mounted = skilllibrary.mount(skilllibrary.pick(library, "tester"), home, claude_dir)
            self.assertEqual(mounted, {"names": ["test-driven-development", "webapp-testing"], "claude_dir": claude_dir})
            for base in (os.path.join(home, ".agents", "skills"), os.path.join(claude_dir, ".claude", "skills")):
                self.assertEqual(sorted(os.listdir(base)), ["test-driven-development", "webapp-testing"])
                link = os.path.join(base, "webapp-testing")
                self.assertTrue(os.path.islink(link))
                self.assertEqual(os.path.realpath(link), os.path.realpath(os.path.join(tmp, "lib", "webapp-testing")))
            # Mounting again (a fix round in the same job) replaces the links.
            self.assertEqual(skilllibrary.mount(skilllibrary.pick(library, "tester"), home, claude_dir)["names"], ["test-driven-development", "webapp-testing"])

    def test_nothing_to_mount_gives_no_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(skilllibrary.mount([], os.path.join(tmp, "home"), os.path.join(tmp, "claude")), {"names": [], "claude_dir": ""})
            self.assertFalse(os.path.exists(os.path.join(tmp, "home")))

    def test_the_prompt_s_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            skills = skilllibrary.pick(skilllibrary.load(make_library(os.path.join(tmp, "lib"), ENTRIES), trusted=TRUSTED), "tester")
            claude = skilllibrary.words(skills, "claude")
            self.assertIn("Skill tool", claude)
            self.assertIn("- `webapp-testing`: Does webapp-testing.", claude)
            self.assertIn("~/.agents/skills/<name>/", skilllibrary.words(skills, "codex"))
            self.assertIn("win over a skill", claude, "the ticket and the repository's rules come first")
            self.assertEqual(skilllibrary.words([], "claude"), "")


class Uses(unittest.TestCase):
    def test_each_harness_s_way_of_using_a_skill(self):
        uses = skilllibrary.Uses(["test-driven-development", "webapp-testing", "blender-render"])
        tee = claims.Tee(claims.Record(), None, uses)
        lines = transcript.Lines("/w")
        # Claude Code: the Skill tool.
        for line in lines.of({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "a", "name": "Skill", "input": {"skill": "test-driven-development"}}]}}):
            tee.add(line)
        # OpenCode: its skill tool (2.4.3 names the skill `id`, as a real run on the lab's model showed).
        for line in lines.of({"type": "tool_use", "part": {"type": "tool", "tool": "skill", "id": "b", "state": {"status": "completed", "input": {"id": "webapp-testing"}}}}):
            tee.add(line)
        # Codex: SKILL.md read through the shell.
        tee.add({"kind": "run", "tool": "shell", "text": "sed -n 1,80p /tmp/r/agent-home/.agents/skills/blender-render/SKILL.md"})
        # Not the library's: a repository's own skill, a skill not loaded.
        tee.add({"kind": "read", "path": "skills/parse/SKILL.md"})
        tee.add({"kind": "tool", "tool": "Skill", "text": "skill: code-review"})
        self.assertEqual(uses.used, ["test-driven-development", "webapp-testing", "blender-render"])

    def test_the_skill_lines_of_the_transcript(self):
        lines = transcript.Lines("/w")
        (line,) = lines.of({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a", "name": "Skill", "input": {"skill": "webapp-testing"}}]}})
        self.assertEqual((line["kind"], line["tool"], line["text"]), ("tool", "Skill", "skill: webapp-testing"))
        (line,) = lines.of({"type": "tool_use", "part": {"type": "tool", "tool": "skill", "callID": "c", "state": {"status": "running", "input": {"name": "tdd"}}}})
        self.assertEqual((line["kind"], line["tool"], line["text"]), ("tool", "skill", "skill: tdd"))


class TheRun(unittest.TestCase):
    OK = '{"type":"result","subtype":"success","is_error":false,"num_turns":1,"result":"ok"}'

    def test_claude_gets_the_folder_with_add_dir_and_keeps_project_settings_only(self):
        seen = {}

        def fake_execute(args, stdin, cwd, env, timeout):
            seen["args"] = args
            return 0, self.OK.encode()

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(claude_cli, "_execute", fake_execute):
            claude_cli.run_print("/cli/claude", "p", token="t", workdir=os.path.join(tmp, "w"), home=os.path.join(tmp, "h"), max_turns=1,
                                 tools="default", setting_sources="project", add_dirs=["/tmp/r/agent-skill-library"],
                                 mcp_config="/tmp/r/agent-session/mcp.json")
        args = seen["args"]
        self.assertIn("--add-dir=/tmp/r/agent-skill-library", args)
        self.assertEqual(args[args.index("--setting-sources") + 1], "project", "no user settings file is opened")
        self.assertEqual(args[-2:], ["--mcp-config", "/tmp/r/agent-session/mcp.json"])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(claude_cli, "_execute", fake_execute):
            claude_cli.run_print("/cli/claude", "p", token="t", workdir=os.path.join(tmp, "w"), home=os.path.join(tmp, "h"), max_turns=1)
        self.assertFalse([a for a in seen["args"] if a.startswith("--add-dir")])

    def test_the_role_from_the_ticket_s_words(self):
        self.assertEqual(work.skill_role({"title": "Add end-to-end tests for the inbox", "labels": []}, "brodec"), "tester")
        self.assertEqual(work.skill_role({"title": "Fix the crash", "labels": [{"name": "design"}]}, "brodec"), "designer")
        self.assertEqual(work.skill_role({"title": "Fix the crash", "labels": []}, "brodec"), "coder")
        self.assertEqual(work.skill_role({"title": "Fix the crash", "labels": []}, "lab-infra"), "ops")

    def test_the_run_s_picks_linked_and_said(self):
        with tempfile.TemporaryDirectory() as tmp:
            area, temp_dir = os.path.join(tmp, "area"), os.path.join(tmp, "temp")
            os.makedirs(area)
            os.makedirs(temp_dir)
            with open(os.path.join(area, work.TICKET_FILE), "w", encoding="utf-8") as handle:
                json.dump({"title": "t", "text": "x", "role": "tester"}, handle)
            library = skilllibrary.load(make_library(os.path.join(tmp, "lib"), ENTRIES), trusted=TRUSTED)
            with mock.patch.object(work.skilllibrary, "load", lambda: library), mock.patch.dict(os.environ, {"RUNNER_TEMP": temp_dir}):
                record, folder, words = work.library_skills(area, "claude")
                self.assertEqual(record, {"role": "tester", "loaded": ["test-driven-development", "webapp-testing"], "refused": []})
                self.assertEqual(folder, work.temp("agent-skill-library"))
                self.assertTrue(os.path.islink(os.path.join(folder, ".claude", "skills", "webapp-testing")))
                self.assertTrue(os.path.islink(os.path.join(work.temp("agent-home"), ".agents", "skills", "webapp-testing")))
                self.assertIn("webapp-testing", words)
                record, folder, words = work.library_skills(area, "codex")
                self.assertEqual(folder, "", "Codex and OpenCode read the run HOME's .agents/skills")
                self.assertIn("~/.agents/skills", words)

    def test_a_ticket_file_without_a_role_is_the_builder_s(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = os.path.join(tmp, "area")
            os.makedirs(area)
            with open(os.path.join(area, work.TICKET_FILE), "w", encoding="utf-8") as handle:
                json.dump({"title": "t", "text": "x", "role": "../../etc"}, handle)
            library = skilllibrary.load(make_library(os.path.join(tmp, "lib"), ENTRIES), trusted=TRUSTED)
            with mock.patch.object(work.skilllibrary, "load", lambda: library), mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
                record, _folder, _words = work.library_skills(area, "opencode")
            self.assertEqual((record["role"], record["loaded"]), ("coder", ["test-driven-development"]))

    def test_a_shell_without_the_library_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = os.path.join(tmp, "area")
            os.makedirs(area)
            with mock.patch.object(work.skilllibrary, "LIBRARY", os.path.join(tmp, "none")), mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
                record, folder, words = work.library_skills(area, "claude")
            self.assertEqual((record["loaded"], folder, words), ([], "", ""))
            self.assertFalse(os.path.exists(os.path.join(tmp, "agent-skill-library")))


if __name__ == "__main__":
    unittest.main()
