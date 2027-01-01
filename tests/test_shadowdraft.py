"""The shadow replay of cheap drafts on small tickets (control#4356, ticket 2565;
scripts/agentlib/shadowdraft.py, scripts/shadow_draft_replay.py).

The cases are tests/fixtures/shadow_draft/cases.json: made up, not recorded
(its `about` says so). The judge's stand-in is checked against its contract,
draftjudge.judge's adapter (scripts/agentlib/draftjudge.py `judge`): it is
handed the diff and draftjudge.RUBRIC and returns (raw answer, usage), and
draftjudge's own `score` reads the answer. The planner's small rating is
quicktrial.lane_of on this repository's business.yml lanes, the call the
planner makes (scripts/agentlib/planner.py, `quicktrial.lane_of(self.cfg.writers_lanes, item)`).

The lanes, model families and ChatGPT prices it reads are this business's,
copied into tests/fixtures/shadow_draft/business.json and parsed by
config's own parsers: CI also runs this suite in a copy made for another
business (tests/make_copy.py), whose business.yml has no lanes and which has
no data/routing-costs.json. `ThisBusiness` holds the copy to the live files.
"""

import copy
import json
import os
import socket
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agentlib import config, draftjudge, routingcost, shadowdraft  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "shadow_draft" / "cases.json"
SETTINGS = ROOT / "tests" / "fixtures" / "shadow_draft" / "business.json"


def load_cases() -> list:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


def load_settings() -> tuple:
    """(lanes, model families, ChatGPT credits per million) from the copy of
    this business's settings, through the parsers business.yml goes through
    (config.parse_lanes; review.model_families' rule, config.py)."""
    data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    # Any writer model names: they only let a lane name gpt and lab, as this business's do.
    lanes = config.parse_lanes(data["lanes"], "a-gpt-writer", "a-lab-writer")
    families = data["model_families"]
    for model, family in families.items():
        if not config._MODEL_RE.match(model) or family not in ("claude", "gpt", "lab", "gemini"):
            raise config.ConfigError(f"{SETTINGS.name}: {model} -> {family} is not a model family business.yml takes")
    return lanes, dict(families), dict(data["chatgpt_credits_per_million"])


def this_business() -> config.Config | None:
    cfg = config.load(str(ROOT / "business.yml"), need_timezone=False)
    return cfg if cfg.org == "bromigos-org" else None


class ShadowDraftReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lanes, cls.families, cls.credits = load_settings()

    def run_replay(self, cases=None, cap=shadowdraft.CAP):
        return shadowdraft.replay(load_cases() if cases is None else cases, self.lanes, self.families, self.credits, cap=cap)

    def row(self, result, ticket):
        return next(r for r in result["rows"] if r["ticket"] == ticket)

    # --- the sample

    def test_samples_only_tickets_the_planner_rates_small_each_once(self):
        result = self.run_replay()
        self.assertEqual([r["ticket"] for r in result["rows"]],
                         ["app#01", "app#02", "app#03", "app#04", "app#05", "app#07"])
        # The first case of a ticket counts; its repeat (a 1-token draft) does not.
        self.assertEqual(self.row(result, "app#01")["draft"]["tokens"]["input"], 120000)

    def test_a_ticket_in_another_lane_or_too_big_is_not_sampled(self):
        cases = {c["ticket"]: c for c in load_cases()}
        # A backend ticket whose own size is "Medium: about 300 lines".
        self.assertFalse(shadowdraft.small(cases["app#06"]["item"], self.lanes))
        # "README" in the title puts a typo ticket in the docs lane first (business.yml lane order).
        self.assertFalse(shadowdraft.small(cases["app#08"]["item"], self.lanes))
        # Small, but a stated 300 lines is past quicktrial.QUICK_MAX_LINES.
        self.assertFalse(shadowdraft.small({"title": "Tidy the notices", "body": "### Size and risk\nSmall: about 300 lines.\n"}, self.lanes))
        self.assertTrue(shadowdraft.small({"title": "Tidy the notices", "body": "### Size and risk\nSmall: about 30 lines.\n"}, self.lanes))

    def test_the_sample_is_capped(self):
        result = self.run_replay(cap=2)
        self.assertEqual(result["sampled"], 2)
        self.assertEqual([r["ticket"] for r in result["rows"]], ["app#01", "app#02"])
        for bad in (0, -1, shadowdraft.MAX_CAP + 1, True, "5"):
            with self.assertRaises(ValueError):
                self.run_replay(cap=bad)

    # --- each row

    def test_each_row_reports_score_tokens_quota_and_outcome(self):
        result = self.run_replay()
        first = self.row(result, "app#01")
        self.assertEqual((first["score"], first["kept"], first["outcome"]), (4, True, "merged"))
        self.assertEqual(first["draft"]["tokens"], {"input": 120000, "cached": 80000, "output": 4000})
        # gpt-6.1-sol at [50, 2.5, 250] credits a million: 40000*50 + 80000*2.5 + 4000*250 = 3,200,000 / 1e6.
        self.assertEqual(first["draft"]["quota"], {"plan": "ChatGPT plan", "unit": "credits", "used": 3.2})
        self.assertEqual(first["judge"]["family"], "claude")
        self.assertEqual(first["judge"]["tokens"], {"input": 9000, "cached": 0, "output": 300})
        self.assertEqual(first["judge"]["quota"], {"plan": "Claude, account 2", "unit": "seven_day window", "used": 0.002})

        second = self.row(result, "app#02")
        self.assertEqual((second["score"], second["kept"], second["outcome"]), (3, True, "reverted"))
        self.assertEqual(second["draft"]["quota"], {"plan": "Lab", "unit": "none", "used": 0})

        third = self.row(result, "app#03")
        self.assertEqual((third["score"], third["kept"]), (2, False))
        # A Copilot call's quota is the gateway's credits for it, as recorded (docs/copilot.md).
        self.assertEqual(third["judge"]["quota"], {"plan": "Copilot", "unit": "credits", "used": 2.7})
        seventh = self.row(result, "app#07")
        self.assertEqual(seventh["judge"]["quota"], {"plan": "Copilot", "unit": "credits", "used": 0.89})

    def test_an_unreadable_judge_answer_escalates_with_no_score(self):
        row = self.row(self.run_replay(), "app#05")
        self.assertIsNone(row["score"])
        self.assertIs(row["kept"], False)
        self.assertIsNone(row["error"])
        self.assertEqual(draftjudge.score("I think this is fine overall."), None)

    def test_the_table_sets_the_judge_against_real_outcomes(self):
        table = self.run_replay()["table"]
        self.assertEqual(table["kept"], {"merged": 2, "reverted": 1, "not_merged": 0})
        self.assertEqual(table["escalated"], {"merged": 1, "reverted": 0, "not_merged": 1})
        self.assertEqual(table["not_judged"], 1)

    # --- the cross-family rule

    def test_a_same_family_or_unknown_judge_is_not_judged(self):
        row = self.row(self.run_replay(), "app#04")      # GPT drafted, GPT judge
        self.assertIsNone(row["score"])
        self.assertIsNone(row["kept"])
        self.assertIn("another family", row["error"])
        case = copy.deepcopy(load_cases()[0])
        case["judge"]["model"] = "some-model-nobody-names"
        with mock.patch.object(draftjudge, "judge") as judge:
            unknown = shadowdraft.replay_case(case, self.families, self.credits)
        judge.assert_not_called()
        self.assertEqual(unknown["judge"]["family"], "unknown")
        self.assertIn("another family", unknown["error"])

    # --- the stand-in

    def test_the_recorded_judge_answers_only_what_it_was_recorded_for(self):
        recording = load_cases()[0]["judge"]
        adapter = shadowdraft.recorded_judge(recording, "the recorded diff")
        answer, usage = adapter("the recorded diff", draftjudge.RUBRIC)
        self.assertEqual(answer, recording["answer"])
        self.assertEqual(usage, {"model": "claude-sonnet-5-5", "input_tokens": 9000, "output_tokens": 300})
        with self.assertRaises(shadowdraft.StubRefused):
            adapter("another diff", draftjudge.RUBRIC)
        with self.assertRaises(shadowdraft.StubRefused):
            adapter("the recorded diff", draftjudge.RUBRIC[:-1])

    def test_the_recorded_judge_refuses_what_no_real_call_returns(self):
        """A real judge call answers one piece of text (responses.py
        `response_text` raises NoAnswer otherwise) and counts its tokens as
        whole numbers (responses.py `usage_of` keeps only those): a
        recording that holds anything else did not come from one, and is
        refused, not scored."""
        good = load_cases()[0]
        for change in ({"answer": None}, {"answer": ["4"]}, {"answer": 4}, {"model": ""}, {"model": None},
                       {"input_tokens": -1}, {"input_tokens": 9000.0}, {"output_tokens": True}, {"output_tokens": 10 ** 10},
                       {"cached_tokens": 9001}, {"account": "2"}, {"window": [0.41, 0.412]}, {"output_token": 300}):
            case = copy.deepcopy(good)
            case["judge"].update(change)
            missing = copy.deepcopy(good)
            key = next(iter(change))
            missing["judge"].pop(key, None)
            for broken in ((case, missing) if key in good["judge"] and key in ("answer", "model", "input_tokens", "output_tokens") else (case,)):
                with self.subTest(change=change, missing=broken is missing):
                    with self.assertRaises(shadowdraft.StubRefused):
                        shadowdraft.recorded_judge(broken["judge"], broken["draft"]["diff"])(broken["draft"]["diff"], draftjudge.RUBRIC)
                    row = shadowdraft.replay_case(broken, self.families, self.credits)
                    self.assertEqual((row["score"], row["kept"]), (None, None))
                    # A judge with no model is refused first by the cross-family rule (no family to tell).
                    self.assertIn("another family" if key == "model" else "not a recording of a real call", row["error"])
        # Every recording in the fixture is one a real call could have made.
        for case in load_cases():
            self.assertIsNone(shadowdraft.recording_fault(case["judge"]), case["ticket"])

    def test_a_recording_made_under_another_rubric_is_not_shown_as_todays(self):
        self.assertEqual(load_cases()[0]["judge"]["rubric_sha256"], shadowdraft.rubric_id(draftjudge.RUBRIC))
        # The scale as it might have read before a wording change: the same scores, other words.
        earlier = ((5, "complete"),) + draftjudge.RUBRIC[1:]
        for stamp in (shadowdraft.rubric_id(earlier), None, "", 42):
            case = copy.deepcopy(load_cases()[0])
            case["judge"]["rubric_sha256"] = stamp
            row = shadowdraft.replay_case(case, self.families, self.credits)
            self.assertEqual((row["score"], row["kept"]), (None, None), stamp)
            self.assertIn("today's rubric", row["error"])
            self.assertEqual(shadowdraft.table([row])["not_judged"], 1)
        # Today's rubric changing makes every recording stale, with no edit to the recordings.
        with mock.patch.object(draftjudge, "RUBRIC", earlier):
            row = shadowdraft.replay_case(load_cases()[0], self.families, self.credits)
        self.assertIn("today's rubric", row["error"])

    def test_an_empty_draft_is_escalated_without_asking_the_judge(self):
        case = copy.deepcopy(load_cases()[0])
        case["draft"]["diff"] = ""
        row = shadowdraft.replay_case(case, self.families, self.credits)
        self.assertEqual((row["score"], row["kept"]), (None, False))
        self.assertIsNone(row["judge"]["tokens"])       # no call, so no judge usage is reported

    # --- what cannot be read is never guessed

    def test_bad_records_are_reported_not_guessed(self):
        case = copy.deepcopy(load_cases()[0])
        case["outcome"] = "shipped"
        row = shadowdraft.replay_case(case, self.families, self.credits)
        self.assertIn("outcome must be one of", row["error"])
        self.assertEqual(shadowdraft.table([row])["not_judged"], 1)

        self.assertIsNone(shadowdraft.tokens({"input_tokens": -1, "output_tokens": 5}))
        self.assertIsNone(shadowdraft.tokens({"input_tokens": 5}))
        self.assertIsNone(shadowdraft.tokens({"input_tokens": 5, "output_tokens": True}))
        self.assertIsNone(shadowdraft.tokens({"input_tokens": 5, "cached_tokens": 6, "output_tokens": 1}))

        claude = {"model": "claude-haiku-5-5", "account": 1, "input_tokens": 1, "output_tokens": 1}
        self.assertIsNone(shadowdraft.quota(claude, self.families, self.credits)["used"])
        self.assertIsNone(shadowdraft.quota({**claude, "window": {"before": 0.5, "after": 0.4}}, self.families, self.credits)["used"])
        self.assertIsNone(shadowdraft.quota({**claude, "window": {"before": 0.5, "after": float("nan")}}, self.families, self.credits)["used"])
        copilot = {"model": "copilot-gemini-4-neon", "input_tokens": 1, "output_tokens": 1}
        for spent in (None, -1, True, "2.7", float("nan"), float("inf")):
            self.assertEqual(shadowdraft.quota({**copilot, "credits": spent}, self.families, self.credits),
                             {"plan": "Copilot", "unit": "credits", "used": None}, spent)
        self.assertEqual(shadowdraft.quota(copilot, self.families, self.credits)["used"], None)
        unknown_gpt = {"model": "gpt-9-unpriced", "input_tokens": 1, "output_tokens": 1}
        self.assertEqual(shadowdraft.quota(unknown_gpt, self.families, self.credits), {"plan": "ChatGPT plan", "unit": "credits", "used": None})

    # --- it routes nothing and pushes nothing

    def test_it_touches_nothing_outside_the_cases(self):
        code = ("import sys; sys.path.insert(0, 'scripts'); from agentlib import shadowdraft; "
                "print(' '.join(m for m in ('agentlib.planner', 'agentlib.labroute', 'agentlib.actrequests', 'act', 'work', 'review') if m in sys.modules))")
        loaded = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(loaded.stdout.strip(), "")

        def refused(*args, **kwargs):
            raise AssertionError("the replay opened a connection")
        with mock.patch.object(socket, "socket", refused), mock.patch.object(socket, "create_connection", refused):
            result = self.run_replay()
        self.assertEqual(result["sampled"], 6)

    def test_the_command_refuses_a_file_it_cannot_read(self):
        missing = subprocess.run([sys.executable, "scripts/shadow_draft_replay.py", str(FIXTURE) + ".missing"], cwd=ROOT, env=offline_env(),
                                 capture_output=True, text=True)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("cannot read", missing.stderr)


    def test_the_command_runs_without_this_business_prices_and_refuses_broken_ones(self):
        """A business with no data/routing-costs.json (a copy made for another
        business has none) still gets its report, with ChatGPT quota unknown;
        a costs file that is there and not schema 1 stops it (exit 2)."""
        import importlib.util
        import contextlib
        import io
        import shutil
        import tempfile
        spec = importlib.util.spec_from_file_location("shadow_draft_replay", ROOT / "scripts" / "shadow_draft_replay.py")
        command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(command)
        with tempfile.TemporaryDirectory() as folder:
            shutil.copy(ROOT / "business.yml", folder)
            for costs in (None, '{"schema": 2, "rows": []}'):
                if costs is not None:
                    os.makedirs(os.path.join(folder, "data"), exist_ok=True)
                    Path(folder, "data", "routing-costs.json").write_text(costs, encoding="utf-8")
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(command.config, "repo_root", return_value=folder), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = command.main([str(FIXTURE), "--json"])
                if costs is None:
                    self.assertEqual(code, 0, err.getvalue())
                    self.assertIn("not priced", err.getvalue())
                    rows = json.loads(out.getvalue())["rows"]
                    chatgpt = [row[side]["quota"] for row in rows for side in ("draft", "judge")
                               if (row[side]["quota"] or {}).get("plan") == "ChatGPT plan"]
                    for quota in chatgpt:
                        self.assertIsNone(quota["used"])
                    if this_business():         # another business's lanes may sample none of these cases
                        self.assertEqual(len(rows), 6)
                        self.assertTrue(chatgpt, "the fixture has ChatGPT drafts")
                else:
                    self.assertEqual(code, 2)
                    self.assertIn("not schema 1", err.getvalue())
                    self.assertEqual(out.getvalue(), "")

def offline_env() -> dict:
    return {k: v for k, v in os.environ.items() if not k.endswith(("TOKEN", "KEY"))}


class ThisBusiness(unittest.TestCase):
    """What only holds in this business: the settings the replay test reads
    are business.yml's and data/routing-costs.json's as they are now, and the
    command, which reads the live files, prints this business's report."""

    def setUp(self):
        self.cfg = this_business()
        if self.cfg is None:
            self.skipTest("another business's files")

    def test_the_tests_settings_are_this_business_files(self):
        lanes, families, credits = load_settings()
        self.assertEqual(lanes, self.cfg.writers_lanes, "copy business.yml writers.lanes into " + SETTINGS.name)
        self.assertEqual(families, self.cfg.review_model_families, "copy business.yml review.model_families into " + SETTINGS.name)
        self.assertEqual(credits, routingcost.load(str(ROOT))["chatgpt_credits_per_million"],
                         "copy data/routing-costs.json chatgpt_credits_per_million into " + SETTINGS.name)

    def test_the_command_prints_the_report_offline(self):
        out = subprocess.run([sys.executable, "scripts/shadow_draft_replay.py", str(FIXTURE)], cwd=ROOT, env=offline_env(),
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("6 sampled (cap 20)", out.stdout)
        self.assertIn("| Kept | 2 | 1 | 0 |", out.stdout)
        self.assertIn("app#05 | no readable score | escalated", out.stdout)

if __name__ == "__main__":
    unittest.main()
