"""One frozen reviewer against a panel's majority (ticket 2459, the rest of
control#2758; agentlib/panelscore.py, scripts/panel_replay.py): both scored
on the same labeled cases, offline, from a fixture of recorded answers. No
network, no credentials; the live replay is driven against the strict
gateway stand-in of tests/test_first_pass_shadow.py (`StrictGateway`), which
refuses what LiteLLM refuses (an unknown model, a wrong key), so the real
review.py `ask_gate`/`ask_gate_model` run over HTTP."""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import hashlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx

from agentlib import config, panelscore, prompts, responses, runtime
from agentlib.github import GitHubError

import panel_replay
import replay
import review
from test_first_pass_shadow import StrictGateway

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "panel_replay", "answers.json")


def fixture() -> dict:
    with open(FIXTURE, encoding="utf-8") as handle:
        return json.load(handle)


def run_apart(argv) -> tuple[int, str, str]:
    """`panel_replay.py` with `argv`: its exit code, stdout and stderr, apart."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = panel_replay.main(argv)
    return code, out.getvalue(), err.getvalue()


def run(argv) -> tuple[int, str]:
    """`panel_replay.py` with `argv`: its exit code, and stdout then stderr."""
    code, out, err = run_apart(argv)
    return code, out + err


class Majority(unittest.TestCase):
    def test_a_strict_majority_of_the_whole_panel(self):
        self.assertEqual(panelscore.majority(["approve", "approve", "request_changes"], 3), "approve")
        self.assertEqual(panelscore.majority(["request_changes", "request_changes", "unavailable"], 3), "request_changes",
                         "two of three decide though the third did not answer")
        self.assertEqual(panelscore.majority(["approve", "request_changes", "unavailable"], 3), "unavailable", "a tie is no verdict")
        self.assertEqual(panelscore.majority(["approve", "approve", "request_changes", "request_changes"], 4), "unavailable")
        self.assertEqual(panelscore.majority(["approve", "unavailable", "unavailable"], 3), "unavailable", "one answer of three is no majority")


class OfflineScore(unittest.TestCase):
    def test_both_scores_on_the_same_labeled_cases(self):
        data = fixture()
        self.assertEqual(panelscore.check(data), [])
        scored = panelscore.score(data)
        self.assertEqual(scored["left_out"], ["control#106"], "the single reviewer gave no verdict there: left out of both sides")
        self.assertEqual(scored["cases"], 5)
        one, many = scored["single"], scored["panel"]
        self.assertEqual((one["cases"], one["answered"], one["right"]), (5, 5, 3))
        self.assertEqual((many["cases"], many["answered"], many["right"]), (5, 5, 4))
        # Worked out by hand from the fixture: a regression case should be approved, a capability case sent back
        # (replaycases.expected); the second reviewer approved control#101 and #102, and judged no other case.
        self.assertEqual(one, {"cases": 5, "answered": 5, "right": 3, "second": 2, "second_agreed": 1, "wrong": ["control#102", "control#103"]})
        self.assertEqual(many, {"cases": 5, "answered": 5, "right": 4, "second": 2, "second_agreed": 2, "wrong": ["control#105"]})

    def test_the_command_prints_both_accuracy_scores(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in ("REVIEW_GATEWAY_KEY", "GH_TOKEN", "CONTROL_TOKEN"):
                os.environ.pop(name, None)
            code, out = run(["score", "--answers", FIXTURE])
        self.assertEqual(code, 0, out)
        self.assertIn("single reviewer (frozen-a): 3 of 5 right (60%)", out)
        self.assertIn("panel majority (frozen-b, frozen-c, frozen-d): 4 of 5 right (80%)", out)
        self.assertIn("1 left out (no verdict from one side): control#106.", out)
        code, out = run(["score", "--answers", FIXTURE, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual((json.loads(out)["single"]["right"], json.loads(out)["panel"]["right"]), (3, 4))

    def test_a_file_that_cannot_be_scored_is_refused(self):
        for change, words in ((lambda d: d["answers"]["control#101"].update({"frozen-b": "lgtm"}), "frozen-b's answer must be one of"),
                              (lambda d: d["answers"]["control#101"].pop("frozen-a"), "frozen-a's answer must be one of"),
                              (lambda d: d.update(panel=["frozen-b"]), "at least two distinct models"),
                              (lambda d: d.update(panel=["frozen-b", "frozen-b"]), "at least two distinct models"),
                              (lambda d: d["cases"][0].update(set="other"), "a case needs an id and a set"),
                              (lambda d: d["answers"].update({"control#999": {}}), "not a listed case"),
                              (lambda d: d.update(schema=2), "schema must be 1"),
                              (lambda d: d.update(prompt_sha256=["not", "a", "digest"]), "`prompt_sha256` must be"),
                              (lambda d: d.update(prompt_sha256="abc"), "`prompt_sha256` must be")):
            data = fixture()
            change(data)
            with self.subTest(words=words):
                self.assertTrue(any(words in p for p in panelscore.check(data)), panelscore.check(data))
                code, out = run_show(data)
                self.assertEqual(code, 2)
                self.assertIn("cannot be scored", out)


class NoComparison(unittest.TestCase):
    def test_no_case_with_both_verdicts_is_no_comparison(self):
        data = fixture()
        for said in data["answers"].values():
            said["frozen-a"] = "unavailable"
        code, out = run_show(data)
        self.assertEqual(code, 1, out)
        self.assertIn("No comparison: none of the 6 case(s) has a verdict from both", out)
        self.assertNotIn("got the same number of cases right", out)


def run_show(data) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = panel_replay.show(data, False)
    return code, out.getvalue() + err.getvalue()


class StrictGitHub:
    """GitHub in the client's place, serving only what a case's replay
    should read, as the real client reads it: `issue` is a GET of
    repos/{owner}/{repo}/issues/{number} (scripts/agentlib/github.py:1108),
    and the change is GitHub's "Compare two commits", GET
    repos/{owner}/{repo}/compare/{base}...{head}, whose answer lists the
    changed `files` with `filename` and `patch` (REST API version
    2022-11-28). Any other path is refused as the real client refuses a 404:
    GitHubError (scripts/agentlib/github.py:263). So a replay of the wrong
    revision gets nothing."""

    def __init__(self, org, issues: dict, compares: dict):
        self.served = {f"repos/{org}/{repo}/issues/{number}": body for (repo, number), body in issues.items()}
        self.served.update({f"repos/{org}/{repo}/compare/{base}...{head}": {"files": files} for (repo, base, head), files in compares.items()})
        self.asked = []

    def get(self, path, **params):
        self.asked.append(path)
        if params or path not in self.served:
            raise GitHubError(404, "GET", path, "Not Found")
        return copy.deepcopy(self.served[path])

    def issue(self, owner, repo, number):
        return self.get(f"repos/{owner}/{repo}/issues/{int(number)}")


class LiveParts:
    """What the live replay's tests share: the cases, GitHub and the gateway
    stood in, and the `ask` command as a person runs it."""

    CASES = [{"id": "app#7", "repo": "app", "issue": 7, "pr": 30, "set": "regression", "base": "b7", "merged_sha": "m7",
              "first_sha": "m7", "first_base": "b7", "second": "approve"},
             {"id": "app#8", "repo": "app", "issue": 8, "pr": 31, "set": "capability", "base": "b8", "merged_sha": "m8",
              "first_sha": "f8", "first_base": "b8", "second": ""}]

    def setUp(self):
        patch = mock.patch.object(review, "SPENT", responses.SpentRoutes())
        patch.start()
        self.addCleanup(patch.stop)

    def gh(self, issues=True):
        """The two cases' reads: a regression case at its merged commit (b7...m7), a capability case
        at the commit the gate first judged (b8...f8), never its merged one (replaycases.expected)."""
        files = [{"filename": p, "patch": "@@ -1 +1 @@\n-x\n+y"} for p in fx.CHANGED]
        found = {("app", 7): {"title": "Fix it", "body": "Done when it works."}, ("app", 8): {"title": "Fix that", "body": "Done when."}}
        return StrictGitHub(fx.cfg().org, found if issues else {}, {("app", "b7", "m7"): files, ("app", "b8", "f8"): files})

    def served(self, said: dict) -> tuple:
        """A strict gateway serving the models of `said` ({model: {case id: answer text}}), and a cfg pointed at it."""
        gateway = StrictGateway(self, said)

        def answer(route, model, body):
            text = json.dumps(body.get("input") or body.get("messages"))
            return said[model]["app#7" if "Replay of app#7." in text else "app#8"]
        gateway.answer = answer
        return gateway, dataclasses.replace(fx.cfg(), review_gateway_url=gateway.url)

    def ask_command(self, gateway, cfg, out_path, *extra) -> tuple[int, str, str]:
        """`panel_replay.py ask` as a person runs it, with the ledgers' cases, GitHub and the gateway stood in:
        its exit code, stdout and stderr."""
        with mock.patch.object(config, "load", lambda path=None: cfg), \
                mock.patch.object(runtime, "github_from_env", lambda variable, limit_wait=None: self.gh()), \
                mock.patch.object(replay, "read_cases", lambda cfg_, gh, now, days: copy.deepcopy(self.CASES)), \
                mock.patch.dict(os.environ, {"REVIEW_GATEWAY_KEY": gateway.key}):
            return run_apart(["ask", "--single", "one", "--panel", "p1,p2,p3", "--out", out_path, *extra])


class Live(LiveParts, unittest.TestCase):
    """The live replay against `StrictGateway` (tests/test_first_pass_shadow.py),
    the gateway stand-in whose refusals are sourced there: HTTP 400 "Invalid
    model name passed in model=..." for a model it does not serve (LiteLLM's
    answer as recorded in tests/test_review_and_schedule.py), 401 for a
    missing or wrong key, 400 for a body field the route does not take. The
    real `ask_gate`, `ask_gate_model`, `checked_answer` and `verdict.evaluate`
    run, so a model the gateway refuses, or an answer the gate would not
    take, is no verdict here either."""

    def test_each_model_asked_once_per_case_and_scored(self):
        # `p3` is not a model the gateway serves: it refuses it, as LiteLLM does.
        gateway, cfg = self.served({"one": {"app#7": fx.answer("approve"), "app#8": fx.answer("approve")},
                                    "p1": {"app#7": fx.answer("approve"), "app#8": fx.answer("request_changes", reasons=["a test is missing"])},
                                    "p2": {"app#7": fx.answer("approve"), "app#8": "Looks fine to me."}})
        gh = self.gh()
        marked = prompts.load_template("review.md") + "\nPANEL-REPLAY-RUBRIC-MARK\n"
        real = prompts.load_template
        with mock.patch.object(prompts, "load_template", lambda name: marked if name == "review.md" else real(name)):
            data = panel_replay.replay(cfg, gh, copy.deepcopy(self.CASES), "one", ["p1", "p2", "p3", "one"], gateway.key)
        self.assertEqual(sorted(set(gh.asked)), ["repos/acme/app/compare/b7...m7", "repos/acme/app/compare/b8...f8",
                                                 "repos/acme/app/issues/7", "repos/acme/app/issues/8"], "the capability case at its first judged commit")
        self.assertTrue(all("PANEL-REPLAY-RUBRIC-MARK" in json.dumps(call["body"]) for call in gateway.seen), "every request carries the rubric")
        self.assertEqual(data["prompt_sha256"], hashlib.sha256(marked.encode("utf-8")).hexdigest(), "the digest of the rubric that was sent")
        self.assertEqual(sorted(gateway.calls), sorted(("responses", m) for m in ("one", "p1", "p2") for _case in ("app#7", "app#8")),
                         "each served model once per case, `one` too though it sits on the panel")
        self.assertEqual(sorted({(r["status"], r["message"]) for r in gateway.refused}), [(400, "Invalid model name passed in model=p3")])
        self.assertEqual(data["answers"]["app#7"], {"one": "approve", "p1": "approve", "p2": "approve", "p3": "unavailable"},
                         "a model the gateway refuses gives no verdict")
        self.assertEqual(data["answers"]["app#8"], {"one": "approve", "p1": "request_changes", "p2": "unavailable", "p3": "unavailable"},
                         "an answer that is not a verdict object is no verdict")
        self.assertEqual(panelscore.check(data), [])
        scored = panelscore.score(data)
        # A panel of four: app#7 approved by three of four; app#8 one each way, no majority, so no verdict.
        self.assertEqual((scored["single"]["right"], scored["panel"]["right"], scored["cases"], scored["left_out"]), (1, 1, 1, ["app#8"]))

    def test_a_wrong_key_gives_no_verdict(self):
        gateway, cfg = self.served({"one": {"app#7": fx.answer("approve")}, "p1": {"app#7": fx.answer("approve")}})
        data = panel_replay.replay(cfg, self.gh(), copy.deepcopy(self.CASES[:1]), "one", ["p1", "one"], "not-the-key")
        self.assertEqual(data["answers"], {"app#7": {"one": "unavailable", "p1": "unavailable"}})
        self.assertEqual(gateway.calls, [])
        self.assertTrue(gateway.refused and all(r["status"] == 401 for r in gateway.refused))

    def test_a_case_github_cannot_give_is_kept_and_left_out(self):
        gh = self.gh(issues=False)
        gateway, cfg = self.served({"one": {}, "p1": {}, "p2": {}})
        data = panel_replay.replay(cfg, gh, copy.deepcopy(self.CASES[:1]), "one", ["p1", "p2"], gateway.key)
        self.assertEqual(gateway.seen + gateway.refused, [], "nothing is asked of the gateway")
        self.assertEqual(data["answers"], {"app#7": {"one": "unavailable", "p1": "unavailable", "p2": "unavailable"}})
        self.assertEqual(panelscore.score(data)["left_out"], ["app#7"])

    def test_no_gateway_key_asks_nothing(self):
        with mock.patch.dict(os.environ, {"REVIEW_GATEWAY_KEY": ""}), mock.patch.object(review, "ask_gate_model") as gateway:
            code, out = run(["ask", "--single", "one", "--panel", "p1,p2", "--out", os.devnull])
        self.assertEqual(code, 2)
        self.assertIn("REVIEW_GATEWAY_KEY is not set", out)
        gateway.assert_not_called()
        # The real ask_gate, without a key, gives no verdict either.
        self.assertEqual(panel_replay.ask_model(fx.cfg(), self.CASES[0], {"title": "", "body": "", "diff": "", "changed": fx.CHANGED}, "one", ""),
                         "unavailable")

    def test_the_ask_command_writes_a_scored_file(self):
        gateway, cfg = self.served({m: {"app#7": fx.answer("approve"), "app#8": fx.answer("request_changes", reasons=["a test is missing"])}
                                    for m in ("one", "p1", "p2", "p3")})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "replay.json")
            code, out, err = self.ask_command(gateway, cfg, path)
            out += err
            self.assertEqual(code, 0, out)
            with open(path, encoding="utf-8") as handle:
                written = json.load(handle)
            self.assertEqual(os.listdir(folder), ["replay.json"], "no temporary file left behind")
        self.assertIn("single reviewer (one): 2 of 2 right (100%)", out)
        self.assertEqual(written["prompt_sha256"], hashlib.sha256(prompts.load_template("review.md").encode("utf-8")).hexdigest())
        self.assertEqual(panelscore.check(written), [])
        self.assertEqual(written["scores"], panelscore.score(written))
        self.assertEqual(written["scores"]["cases"], 2)

    def test_ask_reports_a_write_error_without_a_success_scorecard(self):
        gateway, cfg = self.served({m: {"app#7": fx.answer("approve"), "app#8": fx.answer("request_changes", reasons=["a test is missing"])}
                                    for m in ("one", "p1", "p2", "p3")})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "missing", "replay.json")
            code, out, err = self.ask_command(gateway, cfg, path, "--json")
            self.assertFalse(os.path.exists(path))
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("cannot write the answers file", err)

    def test_a_replay_with_no_comparison_leaves_the_old_file(self):
        # Every model refused by the gateway: nothing to compare.
        gateway, cfg = self.served({"someone-else": {}})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "replay.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("the earlier results\n")
            code, out, err = self.ask_command(gateway, cfg, path)
            out += err
            with open(path, encoding="utf-8") as handle:
                kept = handle.read()
            self.assertEqual(sorted(os.listdir(folder)), ["replay.json"])
        self.assertEqual(code, 1, out)
        self.assertIn("No comparison", out)
        self.assertIn("was not written", out)
        self.assertEqual(kept, "the earlier results\n")
        self.assertTrue(gateway.refused and all(r["status"] == 400 for r in gateway.refused))

    def test_a_replay_that_cannot_be_scored_leaves_the_old_file(self):
        gateway, cfg = self.served({"one": {}, "p1": {}, "p2": {}, "p3": {}})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "replay.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("the earlier results\n")
            with mock.patch.object(Live, "CASES", []):
                code, out, err = self.ask_command(gateway, cfg, path)
            out += err
            with open(path, encoding="utf-8") as handle:
                kept = handle.read()
        self.assertEqual(code, 2, out)
        self.assertIn("`cases` must list at least one labeled case", out)
        self.assertEqual(kept, "the earlier results\n")


class Hardening(LiveParts, unittest.TestCase):
    """What the reviewer found in the earlier attempt: diagnostics on
    stderr so `--json` stays parseable, one rubric read both sent and
    hashed, and a write that never opens a file already there."""

    def test_score_json_stays_parseable_with_no_comparison(self):
        data = fixture()
        for said in data["answers"].values():
            said["frozen-a"] = "unavailable"
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "answers.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            code, out, err = run_apart(["score", "--answers", path, "--json"])
        self.assertEqual(code, 1, out + err)
        self.assertEqual(json.loads(out)["cases"], 0, "stdout is the JSON alone")
        self.assertIn("::error::no comparison", err)

    def test_ask_json_stays_parseable_with_no_comparison(self):
        gateway, cfg = self.served({"someone-else": {}})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "replay.json")
            code, out, err = self.ask_command(gateway, cfg, path, "--json")
            self.assertEqual(os.listdir(folder), [], "nothing written")
        self.assertEqual(code, 1, out + err)
        self.assertEqual(json.loads(out)["left_out"], ["app#7", "app#8"], "stdout is the JSON alone")
        self.assertIn("was not written", err)
        self.assertIn("::error::no comparison", err)

    def test_the_rubric_is_read_once_and_that_text_is_sent_and_hashed(self):
        gateway, cfg = self.served({m: {"app#7": fx.answer("approve"), "app#8": fx.answer("request_changes", reasons=["a test is missing"])}
                                    for m in ("one", "p1", "p2")})
        today, real, reads = prompts.load_template("review.md"), prompts.load_template, []

        def changing(name):
            # prompts/review.md changes on disk between reads: each read gives a new text.
            if name != "review.md":
                return real(name)
            reads.append(f"{today}\nRUBRIC-READ-{len(reads) + 1}\n")
            return reads[-1]
        with mock.patch.object(prompts, "load_template", changing):
            data = panel_replay.replay(cfg, self.gh(), copy.deepcopy(self.CASES), "one", ["p1", "p2"], gateway.key)
            self.assertIs(prompts.load_template, changing, "the loader is given back after the replay")
        self.assertEqual(len(reads), 1, "the rubric is read once")
        self.assertEqual(len(gateway.seen), 6)
        for call in gateway.seen:
            sent = json.dumps(call["body"])
            self.assertIn("RUBRIC-READ-1", sent)
            self.assertNotIn("RUBRIC-READ-2", sent)
        self.assertEqual(data["prompt_sha256"], hashlib.sha256(reads[0].encode("utf-8")).hexdigest(), "the digest of the text that was sent")

    def test_the_write_never_opens_a_file_already_there(self):
        with tempfile.TemporaryDirectory() as folder:
            path, victim = os.path.join(folder, "replay.json"), os.path.join(folder, "victim.txt")
            with open(victim, "w", encoding="utf-8") as handle:
                handle.write("not ours\n")
            # A link planted where a predictable temporary name would be (the earlier `<out>.tmp-<pid>`).
            planted = f"{path}.tmp-{os.getpid()}"
            os.symlink(victim, planted)
            panel_replay.write_answers(path, {"schema": 1})
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"schema": 1})
            with open(victim, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "not ours\n", "the file behind the link is not touched")
            self.assertTrue(os.path.islink(planted), "the planted link is not removed either")
            # A write that fails leaves the old file, removes only its own temporary file.
            with mock.patch.object(panel_replay.json, "dump", side_effect=OSError("disk full")), self.assertRaises(OSError):
                panel_replay.write_answers(path, {"schema": 2})
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"schema": 1})
            self.assertEqual(sorted(os.listdir(folder)), sorted(["replay.json", "victim.txt", os.path.basename(planted)]))


if __name__ == "__main__":
    unittest.main()
