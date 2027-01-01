"""The loop guard's bench (docs/bench.md): its case list, who may start it,
the rows held to their shape, the table, and the broker ticket it asks for.

The engine's: every value here is a fixture. The business's own frozen list
is held in tests/test_this_business.py (a copy of the engine has none)."""

from __future__ import annotations

import io
import json
import os
import tarfile
import tempfile
import unittest
import zipfile
from unittest import mock

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import benchcases  # noqa: E402
import account_ticket  # noqa: E402
import bench  # noqa: E402

SHA = "a" * 40
BOT = "github-actions[bot]"


def case(repo="tools", issue=7, set_="regression", **extra):
    return {"id": f"{repo}#{issue}", "repo": repo, "issue": issue, "set": set_, "base": SHA, "task": "b" * 32,
            "title": "Make it so", "body": "The ticket's words.", "checks": [{"n": 1, "check": "true", "pass": "exit 0"}], **extra}


def listing(**extra):
    data = {"schema": 1, "frozen": "2026-12-06", "model": "hive", "minutes": 30, "steps": 60,
            "harness": {"repository": "example-org/harness", "commit": "c" * 40}, "started_by": ["builder-account"],
            "cases": [case(), case("site", 3, "capability")]}
    data.update(extra)
    return data


class CaseList(unittest.TestCase):
    def test_a_good_list_parses_whole(self):
        data = benchcases.parse(json.dumps(listing()))
        self.assertEqual([c["id"] for c in data["cases"]], ["tools#7", "site#3"])
        self.assertEqual((data["model"], data["minutes"], data["steps"], data["started_by"]), ("hive", 30, 60, ["builder-account"]))
        self.assertEqual(benchcases.find(data, "site#3")["set"], "capability")
        with self.assertRaises(benchcases.BenchError):
            benchcases.find(data, "site#4")

    def test_a_list_out_of_shape_is_refused(self):
        bad = {
            "not JSON": "{",
            "another schema": json.dumps(listing(schema=2)),
            "a short base": json.dumps(listing(cases=[case(base="abc")])),
            "a case twice": json.dumps(listing(cases=[case(), case()])),
            "an id that is not repo#issue": json.dumps(listing(cases=[case(id="tools#8")])),
            "a set it does not know": json.dumps(listing(cases=[case(set_="other")])),
            "a check without a command": json.dumps(listing(cases=[case(checks=[{"n": 1, "check": " ", "pass": "exit 0"}])])),
            "a check with more fields": json.dumps(listing(cases=[case(checks=[{"n": 1, "check": "true", "pass": "exit 0", "x": 1}])])),
            "too long a run": json.dumps(listing(minutes=61)),
            "a login that is not one": json.dumps(listing(started_by=["no spaces allowed"])),
            "a harness without its commit": json.dumps(listing(harness={"repository": "example-org/harness", "commit": "main"})),
            "no cases": json.dumps(listing(cases=[])),
            "a repository name with a path": json.dumps(listing(cases=[case(repo="../x", id="../x#7")])),
        }
        for label, text in bad.items():
            with self.assertRaises(benchcases.BenchError, msg=label):
                benchcases.parse(text)

    def test_a_copy_without_the_file_says_so(self):
        with tempfile.TemporaryDirectory() as root, self.assertRaisesRegex(benchcases.BenchError, "frozen no case list"):
            benchcases.load(root)

    def test_the_task_is_the_ticket_and_where_it_is(self):
        text = benchcases.task_text(case(body="Line one\r\nLine two"), "example-org")
        self.assertTrue(text.startswith("Ticket example-org/tools#7: Make it so\n\nLine one\nLine two\n\n"))
        self.assertIn("nothing needs pushing", text)


class WhoMayStart(unittest.TestCase):
    def test_a_person_on_either_list_and_never_a_workflow(self):
        data = listing()
        self.assertTrue(benchcases.may_start(["owner"], data, ("owner", "owner"), BOT))
        self.assertTrue(benchcases.may_start(["owner"], data, ("builder-account", ""), BOT))
        self.assertFalse(benchcases.may_start(["owner"], data, ("someone", "someone"), BOT))
        self.assertFalse(benchcases.may_start(["owner"], data, ("owner", "someone"), BOT), "whoever re-ran it counts too")
        self.assertFalse(benchcases.may_start(["owner", BOT], data, (BOT, BOT), BOT), "never a workflow's own token")
        self.assertFalse(benchcases.may_start(["owner"], data, ("", ""), BOT))

    def test_the_ticket_job_holds_a_bench_ticket_to_the_same_rule(self):
        cfg = mock.Mock(allowed_actors=["owner"])
        with mock.patch.object(benchcases, "load", return_value=listing()):
            for actor, ok in (("builder-account", True), ("owner", True), ("someone", False), (BOT, False)):
                with mock.patch.dict(os.environ, {"GITHUB_ACTOR": actor, "GITHUB_TRIGGERING_ACTOR": actor}):
                    if ok:
                        account_ticket.require_bench_actor(cfg)
                    else:
                        with self.assertRaises(SystemExit, msg=actor):
                            account_ticket.require_bench_actor(cfg)
        with mock.patch.object(benchcases, "load", side_effect=benchcases.BenchError("none")), \
                mock.patch.dict(os.environ, {"GITHUB_ACTOR": "owner", "GITHUB_TRIGGERING_ACTOR": "owner"}), self.assertRaises(SystemExit):
            account_ticket.require_bench_actor(cfg)

    def test_only_the_bench_purpose_reads_the_list(self):
        source = open(account_ticket.__file__, encoding="utf-8").read()
        # Every other purpose: who started the run, as ever, but for the desk the broker started with the events App
        # (desk_from_app: the desk's purpose only, with the start request the broker spends once).
        # A run on the lab's own forge asks neither: the broker takes only what the engine's own account started there.
        self.assertIn("    if forge:\n        pass    # the broker takes only what the engine's own account started\n"
                      '    elif runtime.env("TICKET_PURPOSE") == BENCH_PURPOSE:\n        require_bench_actor(cfg)\n    elif not desk_from_app(cfg):\n'
                      '        runtime.require_actor(cfg)\n', source)
        self.assertIn("    account, forge = 0, brokerclient.on_forge()\n", source)
        self.assertEqual(account_ticket.BENCH_PURPOSE, "bench")


class Pick(unittest.TestCase):
    def run_pick(self, actor, asked="tools#7", batch="b1"):
        cfg = fake_github.own_business()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            env = {"AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": f"{cfg.org}/{cfg.control_repo}", "GITHUB_ACTOR": actor, "GITHUB_TRIGGERING_ACTOR": actor,
                   "BENCH_CASE": asked, "BENCH_BATCH": batch, "GITHUB_OUTPUT": out, "GITHUB_STEP_SUMMARY": os.path.join(tmp, "summary")}
            with mock.patch.dict(os.environ, env), mock.patch.object(bench, "load_cases", return_value=benchcases.parse(json.dumps(listing()))):
                try:
                    code = bench.pick()
                except SystemExit as stop:
                    return int(stop.code or 1), {}
            with open(out, encoding="utf-8") as handle:
                outputs = dict(line.split("=", 1) for line in handle.read().splitlines() if "=" in line)
            return code, outputs

    def test_a_case_a_table_and_what_is_refused(self):
        code, outputs = self.run_pick("builder-account")
        self.assertEqual((code, outputs["mode"], outputs["repo"]), (0, "case", "tools"))
        self.assertRegex(outputs["suffix"], r"^[0-9a-f]{16}$")
        code, outputs = self.run_pick("builder-account", asked="table")
        self.assertEqual((code, outputs["mode"]), (0, "table"))
        self.assertNotIn("repo", outputs)
        for actor, asked, batch in ((BOT, "tools#7", "b1"), ("someone", "tools#7", "b1"), ("builder-account", "tools#8", "b1"),
                                    ("builder-account", "tools#7", "with space"), ("builder-account", "tools#7", "")):
            self.assertEqual(self.run_pick(actor, asked, batch)[0], 1, (actor, asked, batch))


class Shell(unittest.TestCase):
    """bench_shell: the set both arms and the score run on (2026-12-07)."""

    def sets(self):
        from agentlib.config import ShellSet
        return (ShellSet(label="acme-agents-shell", arch="amd64", runners=4), ShellSet(label="acme-agents-shell-spark", arch="arm64", runners=6))

    def shell_for(self, arch_any, sets):
        cfg = mock.Mock(shell_sets=sets)
        lanes = mock.Mock()
        lanes.arch.return_value = "any" if arch_any else "amd64"
        with mock.patch.object(bench.lanes_mod, "load", return_value=lanes):
            return bench.bench_shell(cfg, "tools", {})

    def test_an_any_repository_still_goes_to_amd64_where_the_bench_tools_run(self):
        # 2026-12-11, batch b2: the `arch: any` cases went to the arm64 set, where run() refuses to start.
        self.assertEqual(self.shell_for(True, self.sets()), "acme-agents-shell")

    def test_any_other_repository_stays_on_amd64(self):
        self.assertEqual(self.shell_for(False, self.sets()), "acme-agents-shell")

    def test_without_sets_the_workflow_label_as_before(self):
        self.assertEqual(self.shell_for(True, ()), "")

    def test_the_workflow_runs_both_shell_jobs_on_the_pick(self):
        flow = open(os.path.join(os.path.dirname(bench.__file__), "..", ".github", "workflows", "bench.yml"), encoding="utf-8").read()
        self.assertEqual(flow.count("runs-on: ${{ needs.prepare.outputs.shell || vars.AGENT_SHELL || vars.AGENT_LANE }}"), 2)
        self.assertNotIn("runs-on: ${{ vars.AGENT_SHELL", flow)
        self.assertIn("shell: ${{ steps.pick.outputs.shell }}", flow)


def row(arm, case_id="tools#7", set_="regression", tokens=(100, 10), steps=5, stuck=(), guarded=(), passed=None, error=""):
    return {"case": case_id, "set": set_, "arm": arm, "seconds": 12.5, "tokens": {"input": tokens[0], "output": tokens[1], "reasoning": 0, "cache": {"read": 50}},
            "steps": steps, "loops": 0, "stuck": list(stuck), "guarded": list(guarded), "changed_files": 1, "limit_hit": False, "error": error, "pass": passed}


class Rows(unittest.TestCase):
    def test_a_row_is_held_to_its_shape(self):
        self.assertIsNone(benchcases.clean_row({"arm": "other"}))
        self.assertIsNone(benchcases.clean_row("text"))
        cleaned = benchcases.clean_row({"arm": "guard", "tokens": {"input": -5, "output": "many"}, "steps": True, "stuck": ["limit", "made-up"],
                                        "guarded": ["redirect", 7], "pass": "yes", "case": "x" * 500})
        self.assertEqual(cleaned["tokens"], {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0})
        self.assertEqual((cleaned["steps"], cleaned["stuck"], cleaned["guarded"], cleaned["pass"], cleaned["case"]), (0, ["limit"], ["redirect"], None, ""))
        # The case's own id and set win over what the row says.
        self.assertEqual(benchcases.clean_row(row("guard", case_id="other#1"), {"id": "tools#7", "set": "capability"})["case"], "tools#7")

    def test_a_run_the_guard_stopped_is_a_guard_stop_not_stuck(self):
        # As the harness's measure.js counts it since ghost #8; a row from an older harness, by its guard's acts.
        older = benchcases.clean_row(row("guard", stuck=["repeat_call"], guarded=["redirect", "stop"]))
        self.assertEqual((older["stuck"], older["guard_stop"]), ([], True))
        newer = benchcases.clean_row(dict(row("guard", stuck=[]), guard_stop=True))
        self.assertTrue(newer["guard_stop"])
        # A limit hit with no change still counts; without a stop, the same ending is stuck.
        self.assertEqual(benchcases.clean_row(row("guard", stuck=["limit", "no_answer"], guarded=["stop"]))["stuck"], ["limit"])
        plain = benchcases.clean_row(row("guard", stuck=["repeat_call"], guarded=["redirect"]))
        self.assertEqual((plain["stuck"], plain["guard_stop"]), (["repeat_call"], False))

    def test_the_table_counts_per_arm(self):
        rows = [benchcases.clean_row(r) for r in (
            row("baseline", tokens=(1000, 100), steps=60, stuck=["limit", "repeat_call"], passed=False),
            row("baseline", "site#3", "capability", tokens=(200, 20), steps=8, passed=True),
            row("guard", tokens=(400, 40), steps=20, guarded=["redirect", "redirect", "stop"], passed=True),
            row("guard", "site#3", "capability", tokens=(200, 20), steps=8, passed=None),
            row("guard", "site#4", "capability", error="timed out"),
        )]
        base, guard = benchcases.summarize(rows)
        self.assertEqual((base["arm"], base["runs"], base["stuck"], base["stuck_by_kind"]["limit"], base["tokens_total"], base["tokens_median"]),
                         ("baseline", 2, 1, 1, 1320, 660))
        self.assertEqual((base["passed"], base["scored"]), (1, 2))
        self.assertEqual((guard["runs"], guard["errors"], guard["stuck"], guard["tokens_total"], guard["guard_actions"], guard["guard_by_action"], guard["guard_stops"]),
                         (3, 1, 0, 660, 3, {"redirect": 2, "stop": 1}, 1))
        self.assertEqual((guard["passed"], guard["scored"]), (1, 1), "an unscored run is not a failure")
        text = benchcases.table_markdown(rows, "Batch b1")
        self.assertIn("### Batch b1", text)
        self.assertIn("| baseline | 2 | 1 | limit 1, repeat_call 1 | 0 | 660 | 1,320 |", text)
        self.assertIn("| guard | 3 (1 did not run) | 0 | none | 1 |", text)
        self.assertIn("Regression cases (1):", text)
        self.assertIn("Capability cases (2):", text)

    def test_stop_first_against_each_other_arm_case_by_case(self):
        # ghost#26: per-arm passes, the passes stop_first loses against each existing arm, and token totals.
        rows = [benchcases.clean_row(r) for r in (
            row("baseline", "a#1", tokens=(1000, 0), passed=True), row("guard", "a#1", tokens=(800, 0), passed=True), row("stop_first", "a#1", tokens=(500, 0), passed=False),
            row("baseline", "b#2", tokens=(1000, 0), passed=False), row("guard", "b#2", tokens=(900, 0), passed=True), row("stop_first", "b#2", tokens=(600, 0), passed=False),
            row("baseline", "c#3", tokens=(400, 0), passed=False), row("guard", "c#3", tokens=(400, 0), passed=False), row("stop_first", "c#3", tokens=(300, 0), passed=True),
            row("baseline", "d#4", tokens=(100, 0), passed=True), row("guard", "d#4", tokens=(100, 0), passed=True), row("stop_first", "d#4", error="timed out"),
        )]
        against_base, against_guard = benchcases.compare(rows)
        self.assertEqual((against_base["arm"], against_base["lost"], against_base["gained"], against_base["unmeasured"]), ("baseline", ["a#1"], ["c#3"], ["d#4"]))
        self.assertEqual((against_guard["arm"], against_guard["lost"], against_guard["gained"], against_guard["unmeasured"]), ("guard", ["a#1", "b#2"], ["c#3"], ["d#4"]))
        # Tokens on the cases both arms ran: the run that did not finish is left out of both sides.
        self.assertEqual((against_base["paired"], against_base["tokens_new"], against_base["tokens_other"]), (3, 1400, 2400))
        text = benchcases.table_markdown(rows, "Batch b2")
        self.assertIn("stop_first against each other arm, case by case:", text)
        self.assertIn("| guard | a#1, b#2 | c#3 | d#4 | 1,400 | 2,100 | -700 (-33.3%) on the 3 cases both ran |", text)
        # Without the new arm, no comparison; with nothing lost, it says none.
        self.assertNotIn("case by case", benchcases.table_markdown([r for r in rows if r["arm"] != "stop_first"]))
        self.assertEqual(benchcases.compare([benchcases.clean_row(row("guard", passed=True)), benchcases.clean_row(row("stop_first", passed=True))])[0]["lost"], [])

    def test_each_arm_goes_first_in_a_third_of_the_cases(self):
        self.assertEqual(benchcases.ARMS, ("baseline", "guard", "stop_first"))
        orders = [benchcases.order_for(i) for i in range(30)]
        self.assertTrue(all(sorted(o) == sorted(benchcases.ARMS) for o in orders))
        self.assertEqual({arm: sum(1 for o in orders if o[0] == arm) for arm in benchcases.ARMS}, {"baseline": 10, "guard": 10, "stop_first": 10})

    def test_rows_from_a_tar_are_read_by_name_and_size_only(self):
        def tar_of(files):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w") as tar:
                for name, data in files.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            return buffer.getvalue()

        good = tar_of({"rows.json": json.dumps([row("guard"), {"arm": "x"}]).encode(), "other": b"ignored"})
        self.assertEqual([r["arm"] for r in bench.rows_from_tar(good)], ["guard"])
        self.assertEqual(bench.rows_from_tar(tar_of({"other.json": b"[]"})), [])
        self.assertEqual(bench.rows_from_tar(b"not a tar"), [])
        self.assertEqual(bench.rows_from_tar(tar_of({"rows.json": b"x" * (bench.MAX_ROWS_BYTES + 1)})), [])

    def test_a_rerun_case_counts_its_newest_rows(self):
        # control#1302 in b2: its scoring was re-run, so the run holds the first attempt's empty rows and the second's
        # scored rows under one name; the API lists them in no set order, and the newest counts.
        def zipped(rows):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as handle:
                handle.writestr("rows.json", json.dumps(rows))
            return buffer.getvalue()

        artifacts = {7: [{"id": 2, "name": "bench-rows-x", "created_at": "2026-12-11T22:44:17Z"},
                         {"id": 1, "name": "bench-rows-x", "created_at": "2026-12-11T23:11:31Z"},
                         {"id": 3, "name": "bench-out-x", "created_at": "2026-12-11T23:12:00Z"}]}
        zips = {1: zipped([row("guard", "control#1302", passed=False)]), 2: zipped([]), 3: b"not rows"}

        class FakeGitHub:
            def __init__(self, *_args, **_kwargs):
                pass

            def paginate(self, *_args, **_kwargs):
                return [{"id": 7, "display_title": "bench control#1302 b2", "status": "completed", "conclusion": "success",
                         "path": ".github/workflows/bench.yml"}]

            def run_artifacts(self, _owner, _repo, run_id):
                return artifacts[run_id]

            def artifact_zip(self, _owner, _repo, artifact_id, _max_bytes):
                return zips[artifact_id]

        env = {"GH_TOKEN": "t", "GITHUB_REPOSITORY": "o/agents"}
        with mock.patch.dict(os.environ, env), mock.patch("agentlib.github.GitHub", FakeGitHub):
            rows = bench.batch_rows("b2")
        self.assertEqual([(r["case"], r["arm"], r["pass"]) for r in rows], [("control#1302", "guard", False)])


class Pins(unittest.TestCase):
    def test_node_and_opencode_are_pinned_by_hash(self):
        self.assertRegex(bench.NODE_SHA256, r"^[0-9a-f]{64}$")
        self.assertRegex(bench.OPENCODE_SHA512, r"^[0-9a-f]{128}$")
        self.assertRegex(bench.OPENCODE_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertIn(bench.NODE_VERSION, bench.NODE_URL.format(version=bench.NODE_VERSION))
        self.assertTrue(bench.OPENCODE_URL.startswith("https://registry.npmjs.org/") and "{version}" in bench.OPENCODE_URL)

    def test_a_download_that_does_not_match_its_hash_is_refused(self):
        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        with mock.patch.object(bench.urllib.request, "urlopen", return_value=Answer(b"something else")), self.assertRaises(SystemExit):
            bench.download("https://example.org/x", "sha256", "0" * 64)


if __name__ == "__main__":
    unittest.main()
