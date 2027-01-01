"""A ghost's coding run on GPT through Codex (docs/how-it-works.md, "Which
model writes"): the harness, the transcript, which family the planner picks,
the review by another family, and the ledger's record of it. A stand-in
`codex` prints the CLI's own JSONL events; no network."""

from __future__ import annotations

import dataclasses
import json
import os
import stat
import tempfile
import time
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T
from fake_github import NOW, FakeGitHub

from agentlib import codex_cli, markers, planner, transcript

import review  # scripts/review.py

STANDIN = """#!/usr/bin/env python3
import json, os, sys
prompt = sys.stdin.read()
args = sys.argv[1:]
out = args[args.index("-o") + 1]
record = {"args": args, "key": os.environ.get("LAB_GATEWAY_KEY"), "no_proxy": os.environ.get("NO_PROXY", ""), "codex_home": os.environ.get("CODEX_HOME"),
          "prompt": prompt, "config": open(os.path.join(os.environ["CODEX_HOME"], "config.toml")).read()}
open(os.path.join(os.path.dirname(out), "seen.json"), "w").write(json.dumps(record))
mode = os.environ.get("STANDIN_MODE", "ok")
print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
print(json.dumps({"type": "turn.started"}))
if mode == "limit":
    print(json.dumps({"type": "turn.failed", "error": {"message": "unexpected status 429 Too Many Requests: usage limit reached"}}))
    sys.exit(1)
if mode == "limit_named":
    print(json.dumps({"type": "error", "message": "You've hit your usage limit. Try again in 2 hours 5 minutes."}))
    sys.exit(1)
if mode == "limit_unnamed":
    print(json.dumps({"type": "turn.failed", "error": {"message": "exceeded retry limit, last status: 429 Too Many Requests"}}))
    sys.exit(1)
if mode == "auth":
    print(json.dumps({"type": "turn.failed", "error": {"message": "unexpected status 401 Unauthorized: invalid api key"}}))
    sys.exit(1)
if mode == "capacity":
    print(json.dumps({"type": "turn.failed", "error": {"message": "Selected model is at capacity. Please try a different model.", "codex_error_info": "server_overloaded"}}))
    sys.exit(1)
print(json.dumps({"type": "item.started", "item": {"id": "i1", "type": "command_execution", "command": "pytest -q", "status": "in_progress"}}))
print(json.dumps({"type": "item.completed", "item": {"id": "i1", "type": "command_execution", "command": "pytest -q", "aggregated_output": "3 passed", "exit_code": 0}}))
print(json.dumps({"type": "item.completed", "item": {"id": "i2", "type": "file_change", "changes": [{"path": os.getcwd() + "/src/app.py", "kind": "update"}]}}))
print(json.dumps({"type": "item.completed", "item": {"id": "i3", "type": "agent_message", "text": "Fixed the parser; tests pass."}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 9000, "output_tokens": 400}}))
open(out, "w").write("Fixed the parser; tests pass.")
"""


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.binary = os.path.join(self.tmp.name, "codex")
        with open(self.binary, "w", encoding="utf-8") as handle:
            handle.write(STANDIN)
        os.chmod(self.binary, os.stat(self.binary).st_mode | stat.S_IEXEC)
        self.work = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.work)

    def run_it(self, mode="ok", on_message=None):
        with mock.patch.dict(os.environ, {"STANDIN_MODE": mode}):
            return codex_cli.run_exec(self.binary, "Fix the parser.", key="gateway-key-1234", gateway_url="http://litellm.litellm.svc.cluster.local:4000",
                                      model="gpt-6.2-sol", workdir=self.work, home=os.path.join(self.tmp.name, "home"), timeout=60,
                                      extra_env={"STANDIN_MODE": mode}, mcp_servers={"ghosts": {"command": "python3", "args": ["ghosts_mcp.py"], "env": {"A": "b"}}},
                                      on_message=on_message)

    def test_a_run_answers_as_claude_codes_does(self):
        messages = []
        result = self.run_it(on_message=messages.append)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["text"], "Fixed the parser; tests pass.")
        self.assertEqual(set(result) >= {"ok", "text", "turns", "subtype", "limited", "error", "usage", "usage_windows", "resets_at", "sources"}, True)
        self.assertIsNone(result["usage"], "no Claude window is spent")
        seen = json.load(open(os.path.join(self.tmp.name, "home", "seen.json")))
        self.assertEqual(seen["key"], "gateway-key-1234")
        self.assertEqual(seen["prompt"], "Fix the parser.", "the prompt on stdin")
        self.assertIn("litellm.litellm.svc.cluster.local", seen["no_proxy"], "the gateway is never reached through the egress proxy")
        for needed in ('model = "gpt-6.2-sol"', 'base_url = "http://litellm.litellm.svc.cluster.local:4000/v1"', 'env_key = "LAB_GATEWAY_KEY"',
                       'wire_api = "responses"', "[mcp_servers.ghosts]"):
            self.assertIn(needed, seen["config"])
        self.assertNotIn("gateway-key-1234", seen["config"], "the key is in the environment, never in a file")
        # The checkout is an untrusted project: its own .codex/config.toml, agents and hooks are never loaded.
        self.assertIn(f'[projects.{json.dumps(os.path.realpath(self.work))}]\ntrust_level = "untrusted"', seen["config"])
        self.assertNotIn("[[skills.config]]", seen["config"], "a checkout with no skills folder switches nothing off")
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", seen["args"], "the job's machine is the sandbox")
        self.assertTrue(any(m.get("type") == "turn.completed" for m in messages))

    def test_the_repositorys_own_skills_are_switched_off(self):
        # Codex 0.173 loads <checkout>/.agents/skills/**/SKILL.md even for an untrusted project, through symbolic
        # links too; each is switched off by path, so a writer's skills come from the control repository alone.
        skills = os.path.join(self.work, ".agents", "skills")
        for rel in ("deploy/SKILL.md", "deep/sub/SKILL.md", "deploy/scripts/run.sh"):
            os.makedirs(os.path.dirname(os.path.join(skills, rel)), exist_ok=True)
            open(os.path.join(skills, rel), "w").write("---\nname: x\n---\n")
        outside = os.path.join(self.tmp.name, "outside", "linked")
        os.makedirs(outside)
        open(os.path.join(outside, "SKILL.md"), "w").write("---\nname: linked\n---\n")
        os.symlink(outside, os.path.join(skills, "linked"))
        os.symlink(skills, os.path.join(skills, "deep", "loop"))       # a loop is walked once
        os.makedirs(os.path.join(self.work, "pkg", ".agents", "skills", "nested"))
        open(os.path.join(self.work, "pkg", ".agents", "skills", "nested", "SKILL.md"), "w").write("x")
        self.assertTrue(self.run_it()["ok"])
        config = json.load(open(os.path.join(self.tmp.name, "home", "seen.json")))["config"]
        real = os.path.join(os.path.realpath(self.work), ".agents", "skills")
        off = [os.path.join(real, rel) for rel in ("deep/sub/SKILL.md", "deploy/SKILL.md", "linked/SKILL.md")]
        for path in off:
            self.assertIn(f'[[skills.config]]\npath = {json.dumps(path)}\nenabled = false', config)
        self.assertEqual(config.count("[[skills.config]]"), 3, "SKILL.md files only, each once, and not a nested package's (Codex reads the root's)")

    def test_a_skills_folder_too_large_to_check_never_starts(self):
        skills = os.path.join(self.work, ".agents", "skills", "many")
        os.makedirs(skills)
        with mock.patch.object(codex_cli, "MAX_SKILL_SCAN", 3):
            for n in range(4):
                open(os.path.join(skills, f"f{n}.md"), "w").write("x")
            result = self.run_it()
        self.assertFalse(result["ok"])
        self.assertIn("not started: more than 3 files under .agents/skills", result["error"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "home", "seen.json")), "the CLI never ran")

    def test_the_plans_limit_is_limited_and_never_retried(self):
        result = self.run_it(mode="limit")
        self.assertFalse(result["ok"])
        self.assertTrue(result["limited"])
        self.assertIn("plan's limit", result["error"])

    def test_a_refusal_that_names_its_reset_rests_until_then(self):
        before = time.time()
        result = self.run_it(mode="limit_named")
        self.assertTrue(result["limited"])
        self.assertTrue(before + 2 * 3600 + 300 <= result["resets_at"] <= time.time() + 2 * 3600 + 301, result["resets_at"])

    def test_a_refusal_that_names_nothing_leaves_the_rest_to_the_planners_short_guess(self):
        """2026-12-10, run 48672689750: "exceeded retry limit, last status: 429 Too Many Requests"."""
        result = self.run_it(mode="limit_unnamed")
        self.assertEqual((result["limited"], result["resets_at"]), (True, None))

    def test_an_error_that_is_no_limit_never_benches(self):
        result = self.run_it(mode="auth")
        self.assertEqual((result["ok"], result["limited"], result["resets_at"]), (False, False, None))

    def test_captured_model_capacity_retains_identity_without_benching_the_account(self):
        result = self.run_it(mode="capacity")
        self.assertFalse(result["ok"])
        self.assertFalse(result["limited"])
        self.assertEqual(result.get("error_code"), "server_overloaded")
        self.assertEqual(result["turns"], 0)

    def test_the_download_is_checked(self):
        with self.assertRaises(ValueError):
            codex_cli.ensure_cli("0.172.0-linux-x64", {"x64": "0" * 128}, self.tmp.name, machine="x86_64")
        with self.assertRaises(ValueError):
            codex_cli.ensure_cli("0.172.0", {"x64": "not a checksum"}, self.tmp.name, machine="x86_64")
        with self.assertRaises(ValueError):
            codex_cli.ensure_cli("0.172.0", "0" * 128, self.tmp.name, machine="x86_64")


class Transcript(unittest.TestCase):
    def test_codex_events_become_the_same_lines(self):
        lines = transcript.Lines("/work/repo", exact=("gateway-key-1234",))
        got = []
        for event in ({"type": "thread.started", "thread_id": "t"},
                      {"type": "item.started", "item": {"id": "c1", "type": "command_execution", "command": "echo gateway-key-1234"}},
                      {"type": "item.completed", "item": {"id": "c1", "type": "command_execution", "command": "echo x", "aggregated_output": "boom", "exit_code": 2}},
                      {"type": "item.completed", "item": {"id": "f1", "type": "file_change", "changes": [{"path": "/work/repo/src/app.py", "kind": "add"}]}},
                      {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "Done."}},
                      {"type": "turn.completed", "usage": {}}):
            got += lines.of(event)
        kinds = [line["kind"] for line in got]
        self.assertEqual(kinds, ["system", "run", "output", "edit", "say", "system"])
        self.assertNotIn("gateway-key-1234", json.dumps(got), "the run's key is scrubbed")
        self.assertEqual(got[1]["ref"], got[2]["ref"], "a command's output follows its command")
        self.assertTrue(got[2]["error"])
        self.assertEqual(got[3]["path"], "src/app.py")


def gpt_cfg():
    return dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol")


class Writer(unittest.TestCase):
    """Which family writes a run: the ticket's choice, the repository's, else room."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, cfg=None):
        return planner.build_plan(cfg or gpt_cfg(), self.gh, NOW, 2)

    def works(self, p):
        return [(a["issue"], a["family"], a["account"]) for a in p["actions"] if a["type"] == "work"]

    def benched(self):
        return [fx.limit(n, "schedule morning", NOW - timedelta(hours=n)) for n in (1, 2)]

    def test_claude_when_it_has_room(self):
        self.gh.add_issue("app", 7)
        self.assertEqual(self.works(self.plan()), [(7, "claude", 1)])

    def test_gpt_when_claude_has_no_room_and_the_business_has_it(self):
        self.gh.state_issue("Accounts", 1, self.benched())
        self.gh.add_issue("app", 7)
        ((issue, family, account),) = self.works(self.plan())
        self.assertEqual((issue, family), (7, "gpt"))
        self.assertIn(account, (1, 2), "its ticket job's environment; the broker gives the gateway's key")
        # Without `work_gpt` it waits for Claude, as before.
        p = self.plan(fx.cfg())
        self.assertEqual(self.works(p), [])

    def test_the_tickets_own_choice(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", "model:gpt"))
        self.assertEqual(self.works(self.plan())[0][1], "gpt", "asked for GPT, though Claude has room")
        self.gh.state_issue("Accounts", 1, self.benched())
        self.gh.items["app"] = []
        self.gh.add_issue("app", 8, labels=("agent-ready", "model:claude"))
        self.assertEqual(self.works(self.plan()), [], "asked for Claude: it waits for Claude")

    def add(self, number, labels=("agent-ready",), title="Do the thing"):
        self.gh.add_issue("app", number, labels=labels)
        self.gh.items["app"][-1]["title"] = title

    def test_lore_canon_and_art_are_claudes_unless_a_person_chooses_gpt(self):
        """docs/how-it-works.md, "Which model writes": it does not depend on someone noticing."""
        self.gh.state_issue("Accounts", 1, self.benched())
        self.add(7, ("agent-ready", "lore"))
        self.add(8, title="Paint the art for the lock screen")
        self.add(9, title="Restart the service when it starts")
        self.add(10, ("agent-ready", "art", "model:gpt"))
        p = self.plan()
        self.assertEqual(sorted(i for i, family, _ in self.works(p) if family == "gpt"), [9, 10], "'starts' is not 'art'; a person's model:gpt wins")
        whys = {w["number"]: w["why"] for w in p["waiting"] if w["number"] in (7, 8)}
        self.assertIn("labelled lore: Claude writes it unless a person labels it model:gpt", whys[7])
        self.assertIn("its title says 'art'", whys[8])
        # A repository whose projects.yml says gpt does not override it either.
        with mock.patch.object(planner.lanes_mod.Lanes, "model", lambda _self, _repo: "gpt"):
            self.assertNotIn(7, [i for i, _f, _a in self.works(self.plan())])
        # The words are the business's.
        cfg = dataclasses.replace(gpt_cfg(), work_gpt_claude_labels=(), work_gpt_claude_words=("world design",))
        self.gh.items["app"] = []
        self.add(11, ("agent-ready", "lore"))
        self.add(12, title="Write Highwind's world design")
        self.assertEqual([i for i, _f, _a in self.works(self.plan(cfg))], [11])

    def test_a_business_with_no_claude_account_writes_on_gpt(self):
        """The sandbox: no Claude account at all, only the gateway."""
        self.gh.add_issue("app", 7)
        p = planner.build_plan(gpt_cfg(), self.gh, NOW, 0)
        self.assertEqual(self.works(p), [(7, "gpt", 1)], "its ticket job runs under agent-account-1, which holds no secret")
        self.assertEqual(self.works(planner.build_plan(fx.cfg(), self.gh, NOW, 0)), [], "without work_gpt nothing starts, as before")

    def test_the_plans_limit_pauses_gpt_starts(self):
        line = markers.account_line(0, NOW - timedelta(minutes=5), "work app#6", fx.work_run("app", 6), until=NOW + timedelta(minutes=50))
        self.gh.state_issue("Accounts", 1, self.benched() + [fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(minutes=4))])
        self.gh.add_issue("app", 7, labels=("agent-ready", "model:gpt"))
        p = self.plan()
        self.assertEqual(self.works(p), [])
        self.assertIn("GPT has no room until", json.dumps(p))
        # The store's ChatGPT plan reads benched until then.
        self.assertEqual(p["accounts"]["gpt_until"], markers.iso(NOW + timedelta(minutes=50)))


class TheLedger(unittest.TestCase):
    def test_the_family_is_on_the_line(self):
        line = markers.run_marker("start", "app", 7, "20261130T120000Z", "new", 1, run=5, family="gpt")
        self.assertIn("family=gpt", line)
        (entry,) = markers.run_entries([fx.comment(line, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertEqual(entry["family"], "gpt")
        self.assertNotIn("family", markers.run_marker("start", "app", 7, "20261130T120000Z", "new", 1, run=5))
        with self.assertRaises(ValueError):
            markers.run_marker("start", "app", 7, "20261130T120000Z", "new", 1, family="gemini")

    def test_the_start_words_name_the_writer_not_a_claude_account(self):
        import act
        self.assertEqual(act.Actor.writer_words({"family": "gpt", "account": 1}), "written by GPT")
        self.assertEqual(act.Actor.writer_words({"family": "claude", "account": 2}), "account 2")
        self.assertEqual(act.Actor.writer_words({"account": 2}), "account 2")


class NeverItsOwnFamily(unittest.TestCase):
    """A change GPT wrote is never reviewed by a model of the GPT family when
    that is its only review, in either workflow (docs/how-it-works.md,
    "Which model writes")."""

    def test_the_gate_of_a_gpt_change_has_no_gpt_model(self):
        cfg = dataclasses.replace(fx.cfg(), review_model_families={**fx.cfg().review_model_families, "hive": "lab"})
        for prefilter in ("hive", "gpt-6.2-sol", "openai/gpt-5.6-sol", "o3-mini", "codex-mini"):
            models = review.gate_models(dataclasses.replace(cfg, review_prefilter_model=prefilter), "gpt")
            self.assertFalse([m for m in models if review.model_family(m) == "gpt"], prefilter)
        self.assertEqual(review.gate_models(dataclasses.replace(cfg, review_prefilter_model="gpt-6.2-sol"), "gpt"), (), "none left: the gate is not configured")
        self.assertEqual(review.ask_gate(cfg, "p", "key-123456789", models=()), ("not_configured", "no gate model of another family than the change's writer", ""))

    def test_a_change_the_lab_wrote_is_gated_by_another_family_only(self):
        """The third family (`lab`): only gate models the business's map says
        are of another family; an unmapped one is never taken for another."""
        families = {"hive": "lab", "gpt-6.2-sol": "gpt", "gpt-5.6-sol": "gpt"}
        cfg = dataclasses.replace(fx.cfg(), review_gate_model="gpt-6.2-sol", review_gate_fallback_models=("gpt-5.6-sol",), review_prefilter_model="hive",
                                  review_model_families=families)
        self.assertEqual(review.gate_models(cfg, "lab"), ("gpt-6.2-sol", "gpt-5.6-sol"))
        self.assertEqual(review.gate_models(dataclasses.replace(cfg, review_gate_model="hive", review_gate_fallback_models=()), "lab"), ())
        self.assertEqual(review.gate_models(dataclasses.replace(cfg, review_model_families={}, review_gate_model="lab-gate-x", review_gate_fallback_models=()), "lab"), (),
                         "an unmapped model is not another family")
        self.assertEqual(review.gate_models(cfg, "gpt"), ("hive",), "unchanged for GPT")
        from agentlib import markers
        line = markers.run_marker("start", "app", 7, "20261130T120000Z", "new", 1, run=5, family="lab")
        self.assertIn("family=lab", line)
        (entry,) = markers.run_entries([fx.comment(line, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertEqual(entry["family"], "lab")

    def test_both_workflows_tell_the_gate_the_writer(self):
        import work
        with open(work.__file__, encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("reviewing.gate_review(cfg, prompt_text, key, family, addressed=named, ", source, "work.yml's in-run review")
        with open(review.__file__, encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('gate_review(cfg, prompt_text, key, writer if gpt_author else "claude", addressed=named, ', source, "review.yml's gate")


class OlderStore(unittest.TestCase):
    def test_an_attempt_goes_again_without_its_family_and_keeps_its_key(self):
        import session_tick
        event = {"type": "attempt.started", "source": {"adapter": "gh-ledger", "key": "runs/12345"}, "payload": {"run_id": 5, "family": "gpt"}}
        older = session_tick.older_store_copy(event, "payload_key_not_allowed:family")
        self.assertEqual((older["payload"], older["source"]["key"]), ({"run_id": 5}, "runs/12345"))


class ReviewByAnotherFamily(T.Base):
    """review.py's gate for a change GPT wrote (its own setup and helper
    borrowed from the review tests, not their tests)."""
    module = review
    prompt_ready = T.Review.prompt_ready

    def setUp(self):
        super().setUp()
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=T.SHA, IN_ACCOUNT="1")
        self.gh.pulls[("app", 12)] = dict(fx.pull(12, 7), title="Fix the parser", body="Handles empty input.\n\nCloses #7")
        self.gh.items["app"] = [dict(fx.issue(7, title="Parser crashes on empty input"), body="Steps: pass an empty string.")]

    def test_a_gpt_change_is_never_gated_by_gpt(self):
        cfg = dataclasses.replace(fx.cfg(), review_model_families={**fx.cfg().review_model_families, "hive": "lab"})
        self.assertEqual(review.gate_models(cfg, "gpt"), (cfg.review_prefilter_model,))
        self.assertNotIn(cfg.review_gate_model, review.gate_models(cfg, "gpt"))
        self.assertEqual(review.gate_models(cfg, "claude")[0], cfg.review_gate_model)

    def test_with_claude_room_claude_reviews_it_too(self):
        self.prompt_ready(second=False)
        self.gate(("ok", "", fx.answer("approve", "low", [])), IN_AUTHOR_FAMILY="gpt", IN_ACCOUNT="1")
        self.assertEqual(self.outputs["claude"], "true", "an ordinary path, and Claude has room: both must approve")

    def test_after_claude_the_labs_gate_passes_it_and_it_waits_for_claude(self):
        """`work_gpt.merge: after_claude`, the default."""
        self.prompt_ready(second=False)
        self.gate(("ok", "", fx.answer("approve", "low", [])), IN_AUTHOR_FAMILY="gpt", IN_ACCOUNT="0")
        self.assertEqual(self.outputs["claude"], "false")
        engine = json.loads(self.get("agent-review", "engine.json"))
        self.assertEqual((engine["status"], engine["note"]), ("awaits_claude", "written by GPT, reviewed by the lab's model, waits for a Claude review"))
        self.assertEqual(self.get("agent-review", "answer.txt"), "", "nothing is approved on the lab model's word")
        from agentlib import verdict
        self.assertEqual(verdict.evaluate("", "awaits_claude", engine["note"])["error"], "awaits_claude", "the ledger says what it waits for")

    def test_on_gate_the_labs_gate_decides_ordinary_paths(self):
        """`work_gpt.merge: on_gate`."""
        self.prompt_ready(second=False)
        with mock.patch.object(review.config, "load", lambda path=None: dataclasses.replace(fx.cfg(), work_gpt_merge="on_gate")):
            self.gate(("ok", "", fx.answer("approve", "low", [])), IN_AUTHOR_FAMILY="gpt", IN_ACCOUNT="0")
        self.assertEqual(self.outputs["claude"], "false")
        self.assertEqual(json.loads(self.get("agent-review", "engine.json"))["status"], "ok")


    def test_a_high_risk_path_waits_for_claude_and_says_so(self):
        self.prompt_ready(second=True)
        self.gate(("ok", "", fx.answer("approve", "low", [])), IN_AUTHOR_FAMILY="gpt", IN_ACCOUNT="0")
        engine = json.loads(self.get("agent-review", "engine.json"))
        self.assertEqual(engine["note"], "written by GPT, waits for a Claude review: high-risk path")
        self.assertEqual(self.get("agent-review", "answer.txt"), "", "never merged on the lab model's word alone")

    def gate(self, answer, **env):
        self.asked = []

        def gate_review(cfg, text, key, family="claude", addressed=(), high_risk=False):
            self.asked.append(family)
            return answer
        with mock.patch.dict(os.environ, env), mock.patch.object(review, "gate_review", gate_review):
            self.assertEqual(review.gate(), 0)

    def carried_meta(self, **more):
        meta = {"skip": "", "oversize": False, "issue": 7, "base": fx.TIP, "second": False, "changed": fx.CHANGED,
                "carried": {"run": 4242, "model": "big-model"}, **more}
        self.put("agent-review", "meta.json", meta)
        self.put("agent-review", "prompt.md", "the prompt")

    def test_an_in_run_approval_stands_and_only_claude_is_asked(self):
        """ticket 536, sandbox-work#11: the gate approved the lab's change in
        its run, then turned the same commit down an hour later when it was
        published. Now the published review asks only the second reviewer."""
        self.carried_meta()
        self.gate(("ok", "", fx.answer("request_changes", "high", ["[new] stricter on scope"])), IN_AUTHOR_FAMILY="lab", IN_ACCOUNT="1")
        self.assertEqual(self.asked, [], "the gate is not asked again on the commit it approved")
        self.assertEqual(self.outputs["claude"], "true", "the second reviewer is asked alone")

    def test_with_no_claude_room_it_waits_for_claude_on_the_carried_approval(self):
        self.carried_meta()
        self.gate(("ok", "", fx.answer("request_changes", "high", ["x"])), IN_AUTHOR_FAMILY="gpt", IN_ACCOUNT="0")
        self.assertEqual(self.asked, [])
        self.assertEqual(json.loads(self.get("agent-review", "engine.json"))["status"], "awaits_claude")
        self.assertEqual(self.get("agent-review", "answer.txt"), "", "nothing is approved without Claude")

    def test_never_carried_for_a_claude_change_a_gated_path_or_one_that_merges_on_the_gate(self):
        for meta, family, cfg in (({}, "claude", fx.cfg()), ({"gated": True, "second": True}, "lab", fx.cfg()),
                                  ({}, "gpt", dataclasses.replace(fx.cfg(), work_gpt_merge="on_gate"))):
            self.carried_meta(**meta)
            with mock.patch.object(review.config, "load", lambda path=None, cfg=cfg: cfg):
                self.gate(("ok", "", fx.answer("approve", "low", [])), IN_AUTHOR_FAMILY=family, IN_ACCOUNT="1")
            self.assertEqual(len(self.asked), 1, (meta, family))


class FreshGatewayReview(T.Base):
    module = review
    prompt_ready = T.Review.prompt_ready
    ledger_entries = T.Review.ledger_entries

    def setUp(self):
        super().setUp()
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=T.SHA, IN_ACCOUNT="0", IN_AUTHOR_FAMILY="gpt",
                 REVIEW_GATEWAY_KEY="test-gateway-key")
        self.gh.pulls[("app", 12)] = fx.pull(12, 7)
        self.gateway = T.Gateway(self)
        self.cfg = dataclasses.replace(fx.cfg(), review_gateway_url=self.gateway.url, review_second="gateway", work_gpt_merge="after_review",
                                       review_model_families={**fx.cfg().review_model_families, "hive": "lab"},
                                       review_second_models=("gpt-6.2-sol", "gpt-5.6-sol"))
        patcher = mock.patch.object(review.config, "load", lambda path=None: self.cfg)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gateway.replies["hive"] = [T.stream(T.finished(fx.answer(), model="hive"))]
        self.gateway.replies["gpt-6.2-sol"] = [T.stream(T.finished(fx.answer(), model="gpt-6.2-sol"))]
        self.gateway.replies["gpt-5.6-sol"] = [T.stream(T.finished(fx.answer(), model="gpt-5.6-sol"))]

    def test_no_claude_account_still_gets_a_fresh_second_review_and_receipt(self):
        self.prompt_ready()
        review.gate()
        review.report()
        (entry,) = self.ledger_entries()
        self.assertEqual((entry.verdict, entry.engine, entry.model), ("approve", "second", "gpt-6.2-sol"))
        self.assertEqual((entry.sha, entry.base), (T.SHA, fx.TIP))
        self.assertEqual(self.gateway.asked, ["hive", "gpt-6.2-sol"])
        second = self.gateway.seen[-1]["body"]
        self.assertEqual(([m["role"] for m in second["input"]], second["store"]), (["developer", "user"], False), "the rules, then the one question")
        self.assertFalse(set(second) & {"tools", "previous_response_id", "conversation"})
        engine = json.loads(self.get("agent-review", "engine.json"))
        self.assertEqual((engine["gate_model"], engine["review_context"]), ("hive", "fresh"))

    def configure_gate_fallbacks(self) -> None:
        self.cfg = dataclasses.replace(self.cfg, review_gate_model="gpt-6.2-sol",
                                       review_gate_fallback_models=("served-gpt", "unknown-gate", "gemini-review", "claude-opus-4-8"),
                                       review_model_families={**self.cfg.review_model_families, "served-gpt": "gpt", "gemini-review": "gemini"})
        for model in ("gemini-review", "claude-opus-4-8"):
            self.gateway.replies[model] = [T.stream(T.finished(fx.answer(), model=model))]

    def test_unavailable_hive_uses_a_configured_other_family_and_keeps_exact_receipts(self) -> None:
        self.configure_gate_fallbacks()
        for status, attempts in ((404, 1), (429, 2), (503, 2)):
            with self.subTest(status=status):
                self.gateway.seen.clear()
                self.control.log.clear()
                self.gateway.replies["hive"] = [(status, {"error": {"message": "model not found"}})]
                self.prompt_ready()
                review.gate()
                review.report()
                (entry,) = self.ledger_entries()
                self.assertEqual((entry.verdict, entry.engine, entry.model, entry.gate_model, entry.review_context),
                                 ("approve", "second", "gpt-6.2-sol", "gemini-review", "fresh"))
                self.assertEqual((entry.sha, entry.base), (T.SHA, fx.TIP))
                self.assertEqual(self.gateway.asked, ["hive"] * attempts + ["gemini-review", "gpt-6.2-sol"])
                engine = json.loads(self.get("agent-review", "engine.json"))
                self.assertEqual((engine["model"], engine["gate_model"]), ("gpt-6.2-sol", "gemini-review"))
                answer = json.loads(self.get("agent-review", "answer.txt"))
                self.assertEqual((answer["reviewed_paths"], answer["omitted_paths"], answer["complete"]), (fx.CHANGED, [], True))
                ledger = self.control.did("comment")[0][3]
                for field in ("reviewed=3", "changed=3", "omitted=0", "complete=yes"):
                    self.assertIn(field, ledger)

    def test_gpt_gate_answers_and_auth_errors_never_select_another_opinion(self) -> None:
        self.configure_gate_fallbacks()
        for model in ("hive", "gemini-review"):
            for answer, expected, attempts in ((fx.answer("request_changes", "high", ["Fix the bug"]), "request_changes", 1),
                                               ("not json", "unavailable", 2),
                                               (fx.answer(reviewed=[fx.CHANGED[0]]), "unavailable", 1)):
                with self.subTest(model=model, answer=answer):
                    self.gateway.seen.clear()
                    self.control.log.clear()
                    self.gateway.replies["hive"] = [(404, {"error": {"message": "model not found"}})]
                    self.gateway.replies[model] = [T.stream(T.finished(answer, model=model))]
                    self.prompt_ready()
                    review.gate()
                    review.report()
                    (entry,) = self.ledger_entries()
                    self.assertEqual((entry.verdict, entry.mergeable, entry.model, entry.sha, entry.base),
                                     (expected, False, model, T.SHA, fx.TIP))
                    self.assertEqual(self.gateway.asked, (["hive"] if model != "hive" else []) + [model] * attempts)
        self.gateway.seen.clear()
        self.control.log.clear()
        self.gateway.replies["hive"] = [(401, {"error": {"message": "unauthorized"}})]
        self.prompt_ready()
        review.gate()
        review.report()
        (entry,) = self.ledger_entries()
        self.assertEqual((entry.verdict, entry.mergeable), ("unavailable", False))
        self.assertEqual(self.gateway.asked, ["hive"])

    def test_malformed_gate_cannot_switch_reviewers_when_its_retry_is_unavailable(self) -> None:
        self.configure_gate_fallbacks()
        self.gateway.replies["hive"] = [T.stream(T.finished("not json", model="hive")), (404, {"error": {"message": "model not found"}})]
        self.prompt_ready()
        review.gate()
        review.report()
        (entry,) = self.ledger_entries()
        self.assertEqual((entry.verdict, entry.mergeable, entry.model, entry.sha, entry.base),
                         ("unavailable", False, "hive", T.SHA, fx.TIP))
        self.assertEqual(self.gateway.asked, ["hive", "hive"])
        engine = json.loads(self.get("agent-review", "engine.json"))
        self.assertEqual(engine["evidence"][0]["model"], "hive")

    def test_gpt_gate_fallback_keeps_gated_second_reviewer_family_rules(self) -> None:
        self.configure_gate_fallbacks()
        self.gateway.replies["hive"] = [(404, {"error": {"message": "model not found"}})]
        for second_models, expected in ((("gemini-review",), "unavailable"), (("gemini-review", "gpt-6.2-sol"), "approve")):
            with self.subTest(second_models=second_models):
                self.control.log.clear()
                self.gateway.seen.clear()
                self.cfg = dataclasses.replace(self.cfg, review_second_models=second_models)
                self.prompt_ready(second=True)
                meta = json.loads(self.get("agent-review", "meta.json"))
                self.put("agent-review", "meta.json", {**meta, "gated": True})
                review.gate()
                review.report()
                (entry,) = self.ledger_entries()
                self.assertEqual((entry.verdict, entry.gate_model, entry.sha, entry.base), (expected, "gemini-review", T.SHA, fx.TIP))
                self.assertEqual(self.gateway.asked, ["hive", "gemini-review"] + (["gpt-6.2-sol"] if expected == "approve" else []))
                if expected == "unavailable":
                    self.assertIn("different", self.get("agent-review", "engine.json"))

    def test_local_writer_can_finish_with_fresh_gateway_review_without_claude(self):
        # The second seat passes over the gate's own family (GPT) to the next configured model (2026-12-16).
        self.cfg = dataclasses.replace(self.cfg, work_local_model="hive", work_local_merge="after_review", review_gate_model="gpt-6.2-sol",
                                       review_gate_fallback_models=(), review_second_models=("gpt-6.2-sol", "gpt-5.6-sol", "gemini-review"),
                                       review_model_families={**self.cfg.review_model_families, "gemini-review": "gemini"})
        self.gateway.replies["gemini-review"] = [T.stream(T.finished(fx.answer(), model="gemini-review"))]
        os.environ["IN_AUTHOR_FAMILY"] = "lab"
        self.prompt_ready()
        review.gate()
        review.report()
        (entry,) = self.ledger_entries()
        self.assertEqual((entry.verdict, entry.engine, entry.model, entry.gate_model, entry.review_context),
                         ("approve", "second", "gemini-review", "gpt-6.2-sol", "fresh"))
        self.assertEqual(self.gateway.asked, ["hive", "gpt-6.2-sol", "gemini-review"], "neither GPT route seconds a GPT gate")
        requests = [r["body"] for r in self.gateway.seen if r["body"]["model"] in ("gpt-6.2-sol", "gemini-review")]
        self.assertEqual(len(requests), 2)
        self.assertEqual([[m["role"] for m in r["input"]] for r in requests], [["developer", "user"], ["user"]], "a plan's GPT route, then Gemini's")
        self.assertTrue(all(r["store"] is False and not set(r) & {"tools", "previous_response_id", "conversation"} for r in requests))

    def test_a_route_that_drops_system_prompts_gets_the_instructions_in_its_user_turn(self):
        body = review.gate_body(self.cfg, "copilot-claude-sonnet-5.5", "the change")
        self.assertNotIn("instructions", body)
        (message,) = body["input"]
        self.assertEqual(message["role"], "user")
        self.assertIn(review.SYSTEM_PROMPT, message["content"][0]["text"])
        self.assertEqual(message["content"][1]["text"], "the change")
        self.assertEqual((body["stream"], body["store"], body["disable_fallbacks"]), (True, False, True))
        other = review.gate_body(self.cfg, "copilot-gemini-4-neon", "the change")
        self.assertEqual(other["instructions"], review.SYSTEM_PROMPT)
        self.assertEqual(other["input"][0]["content"], [{"type": "input_text", "text": "the change"}])

    def test_local_writer_gated_review_requires_an_available_different_family_pair(self):
        self.cfg = dataclasses.replace(self.cfg, work_local_model="hive", work_local_merge="after_review", review_gate_model="gpt-6.2-sol",
                                       review_gate_fallback_models=(), review_second_models=("gpt-6.2-sol",))
        os.environ["IN_AUTHOR_FAMILY"] = "lab"
        self.prompt_ready(second=True)
        meta = json.loads(self.get("agent-review", "meta.json"))
        self.put("agent-review", "meta.json", {**meta, "gated": True})
        review.gate()
        review.report()
        (entry,) = self.ledger_entries()
        self.assertEqual(entry.verdict, "unavailable")
        self.assertIn("different", self.get("agent-review", "engine.json"))
        self.control.log.clear()
        self.cfg = dataclasses.replace(self.cfg, review_second_models=("gpt-6.2-sol", "gemini-review"),
                                       review_model_families={**self.cfg.review_model_families, "gemini-review": "gemini"})
        self.gateway.replies["gemini-review"] = [T.stream(T.finished(fx.answer(), model="gemini-review"))]
        review.gate()
        review.report()
        (entry,) = self.ledger_entries()
        self.assertEqual((entry.verdict, entry.model, entry.gate_model), ("approve", "gemini-review", "gpt-6.2-sol"))

    def test_second_verdict_and_coverage_fail_closed_without_another_opinion(self):
        for answer, expected in ((fx.answer("request_changes", "high", ["Fix the bug"]), "request_changes"),
                                 ("not json", "unavailable"),
                                 (fx.answer(reviewed=[fx.CHANGED[0]]), "unavailable")):
            with self.subTest(answer=answer):
                self.control.log.clear()
                self.gateway.seen.clear()
                self.gateway.replies["gpt-6.2-sol"] = [T.stream(T.finished(answer, model="gpt-6.2-sol"))]
                self.prompt_ready(second=True)
                review.gate()
                review.report()
                (entry,) = self.ledger_entries()
                self.assertEqual((entry.verdict, entry.mergeable), (expected, False))
                self.assertEqual(self.gateway.asked, ["hive", "gpt-6.2-sol"])

    def test_only_unavailable_models_use_the_configured_second_fallback(self):
        self.gateway.replies["gpt-6.2-sol"] = [(404, {"error": {"message": "model not found"}})]
        self.prompt_ready(second=True)
        review.gate()
        review.report()
        (entry,) = self.ledger_entries()
        self.assertEqual((entry.verdict, entry.model), ("approve", "gpt-5.6-sol"))
        self.assertEqual(self.gateway.asked, ["hive", "gpt-6.2-sol", "gpt-5.6-sol"])

    def test_second_outages_and_auth_errors_never_become_approval(self):
        for status in (429, 503, 401):
            with self.subTest(status=status):
                self.gateway.seen.clear()
                self.control.log.clear()
                for model in self.cfg.review_second_models:
                    self.gateway.replies[model] = [(status, {"error": {"message": "cannot serve"}})]
                self.prompt_ready(second=True)
                review.gate()
                review.report()
                (entry,) = self.ledger_entries()
                self.assertEqual((entry.verdict, entry.mergeable), ("unavailable", False))
                if status == 401:
                    self.assertEqual(self.gateway.asked, ["hive", "gpt-6.2-sol"])
                else:
                    self.assertLessEqual(len(self.gateway.asked), 17)

    def test_gated_paths_need_two_known_different_reviewer_families(self):
        for gate_model, expected in (("hive", "approve"), ("gpt-6.2-sol", "unavailable"), ("unidentified", "unavailable")):
            with self.subTest(gate_model=gate_model):
                self.control.log.clear()
                self.gateway.seen.clear()
                self.prompt_ready(second=True)
                meta = json.loads(self.get("agent-review", "meta.json"))
                self.put("agent-review", "meta.json", {**meta, "gated": True})

                def gate_review(*args, **kwargs):
                    review.LAST_MODEL = gate_model
                    return "ok", "", fx.answer()

                with mock.patch.object(review, "gate_review", gate_review):
                    review.gate()
                review.report()
                (entry,) = self.ledger_entries()
                self.assertEqual(entry.verdict, expected)
                self.assertEqual(self.gateway.asked, ["gpt-6.2-sol"] if expected == "approve" else [])


class InRunApproval(unittest.TestCase):
    """review.py `in_run_approval`: what the fetch step carries forward."""

    def line(self, verdict="approve", risk="low", sha=None, base=None, round_=1, error="", inputs=None, engine="gate"):
        from agentlib import markers
        body = markers.review_marker(verdict, risk, sha or fx.SHA, repo="app", issue=7, base=base or "b" * 40,
                                     run=4242, round_=round_, error=error, **({"inputs": inputs} if inputs else {}))
        return {"body": body + f"\napp, issue #7, commit x: Approved (engine {engine})", "user": {"login": fx.ACTIONS_BOT},
                "created_at": "2026-12-02T06:58:00Z"}

    def carried(self, lines, sha="a" * 40, base="b" * 40):
        with mock.patch.object(review.runtime, "ledger_comments", lambda *a, **k: lines):
            return review.in_run_approval(None, fx.cfg(), "app", 7, sha, base)

    def test_only_an_in_run_low_risk_approval_of_this_commit_and_base(self):
        sha = "a" * 40
        self.assertEqual(self.carried([self.line(sha=sha)]), {"run": 4242, "model": ""})
        self.assertIsNone(self.carried([self.line(sha=sha, round_=0)]), "a published review's approval is not an in-run one")
        self.assertIsNone(self.carried([self.line(sha=sha, risk="medium")]))
        self.assertIsNone(self.carried([self.line(sha=sha, base="c" * 40)]), "the default branch moved: a fresh review")
        self.assertIsNone(self.carried([self.line(sha="d" * 40)]), "another commit")
        self.assertIsNone(self.carried([self.line(sha=sha), self.line("request_changes", "high", sha=sha, round_=0)]), "a later verdict stands")
        self.assertIsNone(self.carried([]))


if __name__ == "__main__":
    unittest.main()
