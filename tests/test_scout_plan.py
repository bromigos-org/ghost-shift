"""The scout's plan (ticket 1881; agentlib/scout.py, scripts/scout.py,
docs/how-it-works.md "The scout's brief"): before a Claude writer starts, the
lab's model names the file:line ranges to change and the repositories the
ticket needs, as a pointer: until 2026-12-22 a second repository, or more than
three areas, stopped the attempt before its writer; now nothing does. A lead
prints the plan with `scripts/scout.py plan --ticket <ref>`.

The gateway is the repository's strict stand-in for the lab's gateway
(LiteLLM, business.yml `review.gateway_url`): `StrictGateway` in
tests/test_first_pass_shadow.py, whose comment cites its sources field by
field (OpenAI's Chat Completions reference, POST /v1/chat/completions, API
v1, which LiteLLM's proxy serves; LiteLLM's `no-log` flag and virtual keys;
LiteLLM's recorded answer to an unknown model in
tests/test_review_and_schedule.py). It refuses what the real one refuses: an
unserved route or verb (404, 405), a missing or wrong key (401), an unknown
model or request field, a malformed message (400). It answers a served
request in the real shape (`object: chat.completion`, `finish_reason`
`stop`). The scout's own request passes it unchanged (`Plan.test_the_real_
request_is_served`), and a refusal from it is no plan."""

import contextlib
import dataclasses
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import fake_github as fx  # noqa: E402
import test_act_and_work as W  # noqa: E402
from test_first_pass_shadow import StrictGateway  # noqa: E402
import work  # noqa: E402
from agentlib import scout, trackerread  # noqa: E402

_SPEC = importlib.util.spec_from_file_location("scout_cli", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "scout.py"))
scout_cli = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(scout_cli)

FILES = {
    "scripts/work.py": "".join(f"line {n}\n" for n in range(1, 1201)),
    "scripts/agentlib/scout.py": "".join(f"line {n}\n" for n in range(1, 41)),
    "lead/sizing.py": "a\nb\nc\n",
    "broker/broker.py": "x\n",
    "shell/run.sh": "y\n",
    "tests/test_scout.py": "t\n",
    "docs/how.md": "d\n",
}


def checkout(case) -> str:
    folder = tempfile.mkdtemp()
    case.addCleanup(subprocess.run, ["rm", "-rf", folder])
    for path, text in FILES.items():
        os.makedirs(os.path.dirname(os.path.join(folder, path)), exist_ok=True)
        Path(folder, path).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    return folder


MODEL = "hive"


def Gateway(case, reply) -> StrictGateway:
    """The strict stand-in serving MODEL, answering every served request with
    `reply`: the assistant's text (wrapped in the real chat.completion
    shape), or (status, body) as it is."""
    gateway = StrictGateway(case, {MODEL})
    gateway.answer = lambda route, model, body: reply
    return gateway


def answer(content, finish="stop"):
    """The model's text; with another `finish_reason` (a cut-off answer), the
    whole chat.completion body in the shape the stand-in serves."""
    if finish == "stop":
        return content
    return 200, {"id": "chatcmpl-scout", "object": "chat.completion", "model": MODEL,
                 "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": content}}]}


def ask(case, reply, repo, title="t", body="b"):
    """(the scout's brief through the stand-in, the stand-in)."""
    gateway = Gateway(case, reply)
    return scout.brief(gateway.url, MODEL, gateway.key, repo, title, body, repo="agents", repos=KNOWN), gateway


def plan_answer(ranges, repos=("agents",), changes=None, files=None, facts=None, creates=()):
    paths = [r["path"] for r in ranges if isinstance(r, dict) and isinstance(r.get("path"), str)]
    return json.dumps({"files": paths if files is None else files, "facts": ["The scout runs before the writer."] if facts is None else facts,
                       "test": "python3 -m unittest", "ranges": ranges, "repos": list(repos), "changes": paths if changes is None else changes,
                       "creates": list(creates)})


ONE_AREA = [{"path": "scripts/agentlib/scout.py", "start": 10, "end": 30}, {"path": "tests/test_scout.py", "start": 1, "end": 1}]
TWO_REPOS = [{"path": "scripts/work.py", "start": 1100, "end": 1150}, {"path": "scripts/agentlib/scout.py", "start": 1, "end": 20}]
FOUR_AREAS = [{"path": "scripts/work.py", "start": 1, "end": 5}, {"path": "scripts/agentlib/scout.py", "start": 1, "end": 5},
              {"path": "lead/sizing.py", "start": 1, "end": 3}, {"path": "broker/broker.py", "start": 1, "end": 1},
              {"path": "tests/test_scout.py", "start": 1, "end": 1}, {"path": "docs/how.md", "start": 1, "end": 1}]
KNOWN = ["agents", "bromigOS", "lab-infra"]


class Plan(unittest.TestCase):
    def test_ranges_are_held_to_the_index_and_the_files_lengths(self):
        repo = checkout(self)
        ranges = [{"path": "./scripts/work.py", "start": 1190, "end": 5000}, {"path": "scripts/missing.py", "start": 1, "end": 2},
                  {"path": "lead/sizing.py", "start": 9, "end": 12}, {"path": "lead/sizing.py", "start": 3, "end": 1},
                  {"path": "lead/sizing.py", "start": True, "end": 2}, {"path": "lead/sizing.py", "start": "1", "end": 2}, "nope",
                  {"path": "scripts/agentlib/scout.py", "start": 2, "end": 4}, {"path": "scripts/agentlib/scout.py", "start": 2, "end": 4}]
        found, gateway = ask(self, answer(plan_answer(ranges)), repo)
        self.assertEqual(gateway.refused, [])
        self.assertEqual([(r["path"], r["start"], r["end"]) for r in found["ranges"]],
                         [("scripts/work.py", 1190, 1200), ("scripts/agentlib/scout.py", 2, 4)],
                         "the end cut to the file's last line; unknown paths, ranges past the end, reversed or non-integer lines dropped; repeats once")

    def test_more_than_one_repository_is_the_writers_to_settle(self):
        repo = checkout(self)
        reply = answer(plan_answer(TWO_REPOS, repos=["agents", "bromigos-org/bromigOS", "no-such-repo"]))
        found, _ = ask(self, reply, repo)
        self.assertEqual(found["repos"], ["agents", "bromigOS"], "only the business's known repositories, as the registry writes them")
        self.assertIn("Repositories that may need changes: agents, bromigOS", scout.section(found, "abc123"))

    def test_an_unknown_repository_is_left_out(self):
        repo = checkout(self)
        found, _ = ask(self, answer(plan_answer(ONE_AREA, repos=["agents", "made-up"])), repo)
        self.assertEqual(found["repos"], ["agents"])
        self.assertEqual(found["areas"], ["scripts/agentlib"], "tests are not an area of their own")

    def test_the_areas_are_named_for_the_writer(self):
        repo = checkout(self)
        found, _ = ask(self, answer(plan_answer(FOUR_AREAS)), repo)
        self.assertEqual(found["areas"], ["broker", "lead", "scripts", "scripts/agentlib"], "tests and docs are not counted")
        self.assertIn("Folders the change likely touches: `broker`, `lead`, `scripts`, `scripts/agentlib`", scout.section(found, "t"), "a pointer for the writer")

    def test_no_answer_is_no_plan(self):
        repo = checkout(self)
        for reply in ((500, {"error": "down"}), answer(plan_answer(TWO_REPOS), finish="length"), answer("not json")):
            with self.subTest(reply=reply):
                self.assertIsNone(ask(self, reply, repo)[0])

    def test_the_real_request_is_served(self):
        """The scout's request as it is sent: route, key, model and every
        field are ones the gateway serves (nothing refused)."""
        repo = checkout(self)
        found, gateway = ask(self, answer(plan_answer(ONE_AREA)), repo)
        self.assertIsNotNone(found)
        self.assertEqual((gateway.refused, gateway.calls), ([], [("chat", MODEL)]))
        self.assertEqual(gateway.seen[0]["body"]["user"], "scout")

    def test_what_the_gateway_refuses_is_no_plan(self):
        """A wrong key, an unknown model or an unserved route: the gateway
        refuses (401, 400, 404) and the scout gives no plan."""
        repo = checkout(self)
        gateway = Gateway(self, answer(plan_answer(TWO_REPOS)))
        cases = [(gateway.url, MODEL, "not-the-issued-key", 401), (gateway.url, "no-such-model", gateway.key, 400),
                 (gateway.url + "/nowhere", MODEL, gateway.key, 404)]
        for url, model, key, status in cases:
            with self.subTest(status=status):
                self.assertIsNone(scout.brief(url, model, key, repo, "t", "b", repo="agents", repos=KNOWN))
                self.assertEqual(gateway.refused[-1]["status"], status)
        self.assertEqual(gateway.seen, [], "nothing was served")

    def test_an_area_counts_without_a_line_range(self):
        """A new file, or a file the model gave no usable range for, is still
        a changed area, though only three have ranges."""
        repo = checkout(self)
        three = FOUR_AREAS[:3]
        changes = [r["path"] for r in three] + ["made/up/folder.py", "../outside.py"]
        found = scout.parse(plan_answer(three, changes=changes, creates=["shell/new_helper.sh"]), set(FILES), repo, "agents", KNOWN)
        self.assertEqual(len({scout.area_of(r["path"]) for r in found["ranges"]}), 3, "three areas have line ranges")
        self.assertEqual(found["creates"], ["shell/new_helper.sh"], "a new file in a folder of the index")
        self.assertNotIn("made/up/folder.py", found["changes"], "a change names an existing path; this one is not in the index")
        self.assertNotIn("../outside.py", found["changes"])
        self.assertEqual(found["areas"], ["lead", "scripts", "scripts/agentlib", "shell"])

    def test_a_new_file_in_a_new_folder_is_an_area(self):
        """A new file whose folder does not exist yet is a new area: three
        areas with ranges and one new folder are four.
        Creations are held apart from existing paths."""
        repo = checkout(self)
        three = FOUR_AREAS[:3]
        creates = ["scripts/agentlib/planning/hold.py", "lead/sizing.py", "lead/sizing.py/x.py", "scripts", "../out/new.py", "/abs/new.py"]
        found = scout.parse(plan_answer(three, creates=creates), set(FILES), repo, "agents", KNOWN)
        self.assertEqual(found["creates"], ["scripts/agentlib/planning/hold.py"],
                         "an existing file, a path under a file, an existing folder, `..` and absolute paths are not creations")
        self.assertEqual(found["areas"], ["lead", "scripts", "scripts/agentlib", "scripts/agentlib/planning"])

    def test_a_dot_alias_is_no_new_area(self):
        """`scripts/./work.py` is `scripts/work.py`, not a new file in a
        folder `scripts/.`: an alias with a `.` part is refused, as a
        creation and as a change, so a three-area plan stays three areas."""
        repo = checkout(self)
        three = FOUR_AREAS[:3]
        aliases = ["scripts/./work.py", "lead/./new.py", "./scripts/agentlib/./x.py", "scripts/agentlib/.", "."]
        found = scout.parse(plan_answer(three, changes=[r["path"] for r in three] + aliases, creates=aliases), set(FILES), repo, "agents", KNOWN)
        self.assertEqual(found["creates"], [])
        self.assertEqual(found["changes"], [r["path"] for r in three])
        self.assertEqual(found["areas"], ["lead", "scripts", "scripts/agentlib"])

    def test_the_prompt_tells_existing_paths_from_new_files(self):
        self.assertIn('"creates"', scout.SYSTEM)
        self.assertIn("in creates name only paths that are not in it", scout.SYSTEM)
        self.assertIn("folders that do not exist yet", scout.SYSTEM)

    def test_where_the_work_is_stands_without_any_pointer(self):
        """An answer that names another repository, with no usable file, fact
        or range, is still a plan: the writer's brief says where to look."""
        repo = checkout(self)
        answer_text = plan_answer([{"path": "nope.py", "start": 1, "end": 2}], repos=["agents", "bromigOS"], changes=[], files=[], facts=[])
        found = scout.parse(answer_text, set(FILES), repo, "agents", KNOWN)
        self.assertIsNotNone(found)
        self.assertEqual((found["ranges"], found["repos"]), ([], ["agents", "bromigOS"]))
        nothing = scout.parse(plan_answer([], repos=["agents"], changes=[], files=[], facts=[]), set(FILES), repo, "agents", KNOWN)
        self.assertIsNone(nothing, "nothing usable and no other repository: no plan")

    def test_the_checkout_is_not_counted_unless_it_changes(self):
        """A ticket whose only changes are in one other repository is one
        repository, not two; the checkout counts when it has changes."""
        repo = checkout(self)
        elsewhere = scout.parse(plan_answer([], repos=["bromigOS"], changes=[], facts=["The work is in bromigOS."]), set(FILES), repo, "agents", KNOWN)
        self.assertEqual(elsewhere["repos"], ["bromigOS"])
        both = scout.parse(plan_answer(ONE_AREA, repos=["bromigOS"]), set(FILES), repo, "agents", KNOWN)
        self.assertEqual(both["repos"], ["agents", "bromigOS"], "changes here and there")
        self.assertIn("Repositories that may need changes: bromigOS", scout.section(elsewhere, "abc123"))

    def test_line_counts_stay_inside_the_checkout_and_regular_files(self):
        repo = checkout(self)
        outside = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", outside])
        Path(outside, "secret.txt").write_text("a\nb\nc\n")
        os.symlink(os.path.join(outside, "secret.txt"), os.path.join(repo, "scripts", "link.py"))
        os.symlink(os.path.join(repo, "lead", "sizing.py"), os.path.join(repo, "scripts", "inside_link.py"))
        os.mkfifo(os.path.join(repo, "scripts", "pipe.py"))
        Path(repo, "scripts", "huge.py").write_bytes(b"x\n" * (scout.MAX_LINE_COUNT_BYTES // 2 + 1))
        self.assertEqual(scout.line_count(repo, "lead/sizing.py"), 3)
        for path in ("scripts/link.py", "scripts/inside_link.py", "scripts/pipe.py", "scripts/huge.py", "../" + os.path.basename(outside) + "/secret.txt",
                     "scripts", "scripts/missing.py"):
            with self.subTest(path=path):
                self.assertEqual(scout.line_count(repo, path), 0)
        known = set(FILES) | {"scripts/link.py", "scripts/pipe.py"}
        ranges = [{"path": "scripts/link.py", "start": 1, "end": 2}, {"path": "scripts/pipe.py", "start": 1, "end": 1}]
        self.assertEqual(scout.held_ranges(ranges, known, lambda path: scout.line_count(repo, path)), [])

    def test_the_prompt_asks_for_ranges_and_repositories(self):
        self.assertIn('"ranges"', scout.SYSTEM)
        self.assertIn('"repos"', scout.SYSTEM)
        self.assertIn('"changes"', scout.SYSTEM)


class Section(unittest.TestCase):
    def test_section_gives_line_pointers_and_says_read_big_files_by_range(self):
        repo = checkout(self)
        found = scout.parse(plan_answer(TWO_REPOS), set(FILES), repo, "agents", KNOWN)
        text = scout.section(found, "abc123")
        self.assertIn("- `scripts/work.py:1100-1150`", text.replace(" (the file has 1200 lines: read it by range, not whole)", ""))
        self.assertIn("`scripts/work.py:1100-1150` (the file has 1200 lines: read it by range, not whole)", text)
        self.assertIn("- `scripts/agentlib/scout.py:1-20`\n", text, "a small file carries no note")
        self.assertIn("read a big file by range", text)


class RunStepPaths(W.WorkBase):
    """The real run step on a Claude writer, with the scout on."""
    WIDE = ("web/new.py", "api/new.py", "jobs/new.py")          # three new folders beside the changed one: four areas

    def start(self, ranges, repos, family="claude", creates=()):
        self.remote()
        self.clone(checkout=False)
        root = Path(self.tmp.name)
        (root / "agent-area" / "prompt.md").write_text("Repair the file.")
        (root / "agent-area" / work.TICKET_FILE).write_text(json.dumps({"title": "Plan first", "text": "Change src/file0.py and the shell.",
                                                                                  "other_repos": ["app", "lab-infra"]}))
        key = root / "agent-scout" / "key"
        key.parent.mkdir()
        gateway = Gateway(self, answer(plan_answer(ranges, repos, creates=creates)))
        key.write_text(gateway.key)
        # The environment is cleared for the run step: the stand-in on this machine is reached directly, never through a proxy.
        proxy = {"no_proxy": "127.0.0.1,localhost", "NO_PROXY": "127.0.0.1,localhost"}
        if family == "gpt":
            # A GPT run's scout uses the run's own gateway key (work.scout_key).
            self.env(IN_FAMILY="gpt", WORK_GATEWAY_KEY=gateway.key, **proxy)
        else:
            self.env(CLAUDE_CODE_OAUTH_TOKEN="fixture-token", **proxy)
        cfg = dataclasses.replace(fx.cfg(), work_scout_model=MODEL, review_gateway_url=gateway.url, work_gpt_model="gpt-6.2-sol")
        cli = work.codex_cli if family == "gpt" else work.claude_cli
        with mock.patch.object(work.config, "load", return_value=cfg), mock.patch.object(work, "scout_repos", return_value=["app", "lab-infra"]), \
                mock.patch.object(cli, "ensure_cli", side_effect=RuntimeError("the writer would start here")) as writer, \
                mock.patch.object(work.runtime, "summary"):
            code = work.run()
        return code, writer, root, gateway

    def goes_on(self, family):
        """The two rules that kept a writer from starting are both gone: four
        areas and a second repository together stop nothing."""
        code, writer, root, gateway = self.start([{"path": "src/file0.py", "start": 1, "end": 1}], ["app", "lab-infra"], family=family, creates=self.WIDE)
        self.assertEqual((len(gateway.seen), gateway.refused), (1, []), "the scout was asked")
        self.assertEqual(code, 1, "the stand-in writer refuses to start: the run went on to it")
        writer.assert_called_once()
        self.assertFalse((root / "agent-out" / "blocked.md").exists())
        self.assertFalse((root / "agent-scout" / "key").exists())

    def test_a_claude_writer_starts_whatever_the_plan_names(self):
        self.goes_on("claude")

    def test_a_gpt_writer_starts_whatever_the_plan_names(self):
        self.goes_on("gpt")


class Cli(unittest.TestCase):
    def snapshot(self, ref="ticket 1881") -> str:
        data = {"schema": 1, "could_not_fetch": [], "trackers": [{
            "kind": "plane", "web": "https://plane.example", "workspace": "bromigos", "documents": [], "documents_note": "",
            "projects": [{"identifier": "BROMI", "found": True, "more": 0, "items": [{
                "ref": ref, "title": "Plan and size each ticket on the lab's model", "text": "Change scripts/work.py and bromigOS.",
                "state": "Todo", "group": "unstarted", "labels": [], "assignees": [], "truncated": False, "updated_at": None, "url": None}]}]}]}
        path = os.path.join(tempfile.mkdtemp(), "snap.txt")
        self.addCleanup(subprocess.run, ["rm", "-rf", os.path.dirname(path)])
        Path(path).write_text(trackerread.pack(data), encoding="ascii")
        return path

    def run_cli(self, argv, reply, key=None):
        gateway = Gateway(self, reply)
        key = gateway.key if key is None else key
        cfg = SimpleNamespace(work_scout_model=MODEL, review_gateway_url=gateway.url, control_repo="agents")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(scout_cli.config, "load", return_value=cfg), mock.patch.object(scout_cli, "known_repos", return_value=KNOWN), \
                mock.patch.dict(os.environ, {"SCOUT_GATEWAY_KEY": key}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = scout_cli.main(argv)
        return code, out.getvalue(), err.getvalue(), gateway

    def test_cli_plan_prints_ranges_and_the_repositories(self):
        repo = checkout(self)
        reply = answer(plan_answer(TWO_REPOS, repos=["agents", "bromigOS"]))
        code, out, err, gateway = self.run_cli(["plan", "--ticket", "ticket 1881", "--snapshot", self.snapshot(), "--checkout", repo], reply)
        self.assertEqual(code, 0, err)
        self.assertIn("ticket 1881: 2 repositories, 2 areas.", out)
        self.assertIn("Repositories: agents, bromigOS", out)
        self.assertIn("scripts/work.py:1100-1150 (the file has 1200 lines: read it by range, not whole)", out)
        self.assertIn("scripts/agentlib/scout.py:1-20", out)
        self.assertNotIn(gateway.key, out + err)
        self.assertEqual(gateway.refused, [])
        self.assertIn("Change scripts/work.py and bromigOS.", gateway.seen[0]["body"]["messages"][1]["content"], "the ticket's text from the snapshot")

    def test_cli_plan_counts_one_area(self):
        repo = checkout(self)
        code, out, _, _ = self.run_cli(["plan", "--ticket", "ticket 1881", "--snapshot", self.snapshot(), "--checkout", repo], answer(plan_answer(ONE_AREA)))
        self.assertEqual(code, 0)
        self.assertIn("ticket 1881: 1 repository, 1 area.", out)

    def test_cli_plan_reads_a_text_file(self):
        repo = checkout(self)
        text = os.path.join(repo, "ticket.txt")
        Path(text).write_text("A title\nThe text.\n")
        code, out, _, gateway = self.run_cli(["plan", "--ticket", "X-1", "--text-file", text, "--checkout", repo], answer(plan_answer(FOUR_AREAS)))
        self.assertEqual(code, 0)
        self.assertIn("X-1: 1 repository, 4 areas.", out)
        self.assertIn("TICKET TITLE: A title", gateway.seen[0]["body"]["messages"][1]["content"])

    def test_cli_plan_unknown_ticket_no_key_or_no_answer(self):
        repo = checkout(self)
        code, out, err, gateway = self.run_cli(["plan", "--ticket", "ticket 9", "--snapshot", self.snapshot(), "--checkout", repo], answer("{}"))
        self.assertEqual((code, out, gateway.seen), (2, "", []))
        self.assertIn("not in the tracker snapshot", err)
        code, _, err, gateway = self.run_cli(["plan", "--ticket", "ticket 1881", "--snapshot", self.snapshot(), "--checkout", repo], answer("{}"), key="")
        self.assertEqual((code, gateway.seen), (1, []))
        code, out, _, _ = self.run_cli(["plan", "--ticket", "ticket 1881", "--snapshot", self.snapshot(), "--checkout", repo], (500, {"error": "down"}))
        self.assertEqual(code, 1)
        self.assertIn("the scout gave no plan", out)


if __name__ == "__main__":
    unittest.main()
