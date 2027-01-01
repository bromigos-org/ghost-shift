"""A review's verdict on the lab forge and what a commit's reviews say
(sessions/verdicts.py; docs/sessions.md, "A verdict from the lab forge").

What these tests hold: the store makes the line itself, from its own row of
what the run was started for, and a run can say nothing about which change,
ticket, writer or run it is (`Shape`, `Kept`); each engine's verdict of a run is
kept once; an answer is whole or an error, of one control repository, with
what was taken back; and the engine's own readers take the lines, down to the
rule that lets a protected file land (`Read`).

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_ledger_verdict.py -v
"""

from __future__ import annotations

import ast
import glob
import hashlib
import importlib
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
for folder in (os.path.dirname(HERE), HERE, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts")):
    sys.path.insert(0, folder)

import verdicts as V  # noqa: E402
from agentlib import markers  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402
from test_ledger_repository import SINCE, THEIRS, TRIAL, StoreCase, now, stamp  # noqa: E402
from test_sessions import DSN  # noqa: E402

SHA, OLD, BASE = "a" * 40, "c" * 40, "b" * 40
N = 100007
FILE = "review-report.yml"
SAID = {"schema": 1, "engine": "gate", "verdict": "approve", "risk": "low", "model": "big-model", "words": "- Fine.", "base": BASE}
SECOND = {**SAID, "engine": "second", "model": "other-model", "gate": {"model": "big-model", "own": True}}


def writer(run: int, repository: str | None = TRIAL, **more) -> dict:
    return {"workflow": FILE, "run": run, "place": "forge", "repository": repository, **more}


OURS = ("tests", "checks", "standins", "page", "copied")        # our own checks: they refuse, and never approve


def names_written() -> set:
    """Every name the engine writes a verdict under, read from its code: what each call of `review.record` gives as `engine`, and what a
    review run's own `engine.json` may say. An expression this can't read is an error, so that a new name is never missed here."""
    scripts, found = os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"), set()

    def name_of(node, where: str) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return getattr(importlib.import_module(f"agentlib.{node.value.id}"), node.attr)
        raise AssertionError(f"{where}: the name of who gave this verdict can't be read: {ast.unparse(node)}")

    for path in sorted(glob.glob(os.path.join(scripts, "**", "*.py"), recursive=True)):
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and ast.unparse(node.func) in ("reviewing.record", "review.record", *(("record",) if os.path.basename(path) == "review.py" else ())):
                given = node.args[7] if len(node.args) > 7 else next((k.value for k in node.keywords if k.arg == "engine"), None)
                assert given is not None, f"{path}:{node.lineno}: a verdict with no name"
                # `a if ... else b` may say either: both are names it writes.
                found |= {name_of(one, f"{path}:{node.lineno}") for one in ((given.body, given.orelse) if isinstance(given, ast.IfExp) else (given,))}
            elif os.path.basename(path) == "review.py" and isinstance(node, ast.Dict):
                found |= {name_of(value, f"{path}:{node.lineno}") for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant) and key.value == "engine"}
    return found - {"claude"}               # the second reviewer's job says so of itself; its report writes `second` (review.py `take_claude_answer`)


class Shape(unittest.TestCase):
    def test_what_a_run_may_say_and_nothing_about_whose_it_is(self):
        ok = lambda said, **more: V.check_keep({"schema": 1, "writer": writer(5), "said": said, **more}) is not None
        away = {"schema": 1, "engine": "gate", "verdict": "unavailable", "risk": "unknown", "model": "", "error": "timeout", "words": "- It did not answer."}
        refused = {**SAID, "verdict": "request_changes"}
        for said in (SAID, SECOND, away, {**away, "engine": "none"}, {**away, "model": "big-model", "risk": "high"}, {**refused, "error": "other"}, {**refused, "model": ""},
                     {**refused, "engine": "checks", "error": "checks", "model": "", "risk": "high"}, {**SAID, "words": "\u4e16" * 24000}, {**SAID, "by": "round_rule", "round": 2, "scope": "none", "records": 3, "inputs": 2,
                                          "coverage": {"reviewed": 3, "omitted": 0, "changed": 3, "complete": True}, "tokens": {"input": 9, "output": 2}}):
            self.assertTrue(ok(said), said)
        for more in ("repo", "issue", "subject", "sha", "pull", "run", "writer", "posted", "place", "repository", "kind"):
            self.assertFalse(ok({**SAID, more: 1}), more)
        for name in SAID:
            if name != "base":
                self.assertFalse(ok({k: v for k, v in SAID.items() if k != name}), f"without {name}")
        for bad in ({"engine": "third"}, {"verdict": "approved"}, {"risk": "none"}, {"risk": "unknown"}, {"verdict": "request_changes", "risk": "unknown"}, {"engine": "none"}, {"engine": "checks"}, {"model": ""}, {"model": "a b"}, {"error": "x"}, {"by": "me"}, {"round": 0}, {"round": True}, {"scope": "x"},
                    {"base": "b"}, {"gate": {"model": "m", "own": True}}, {"coverage": {"reviewed": -1}}, {"coverage": {"complete": "yes"}}, {"tokens": {"x": 1}}, {"words": 1}, {"words": "x" * 30000}, {"words": "\ud800"},
                    {"model": "x sha=" + SHA}, {"model": "m -->"}):
            self.assertFalse(ok({**SAID, **bad}), bad)
        self.assertFalse(ok({**SECOND, "gate": {"model": "big-model", "own": "yes"}}))
        self.assertFalse(ok({**away, "by": "round_rule"}))

    def test_the_forge_s_review_runs_alone_and_the_broker_says_whose(self):
        for off in ({"place": "github"}, {"workflow": "review.yml"}, {"workflow": "work-finish.yml"}, {"workflow": "work.yml"}, {"workflow": "tick.yml"}, {"run": 0}, {"run": "5"}, {"repository": "x"}, {"by": "x"}):
            self.assertIsNone(V.check_keep({"schema": 1, "writer": {**writer(5), **off}, "said": SAID}), off)
        self.assertIsNone(V.check_keep({"schema": 1, "writer": {k: v for k, v in writer(5).items() if k != "repository"}, "said": SAID}))

    def test_a_work_run_says_its_own_commit_and_our_checks_only_refuse(self):
        ok = lambda said, file="work-finish.yml": V.check_keep({"schema": 1, "writer": writer(5, workflow=file), "said": said}) is not None
        red = {"schema": 1, "engine": "tests", "verdict": "request_changes", "risk": "medium", "model": "", "error": "tests", "words": "- They are red.", "sha": SHA}
        for said in ({**SAID, "sha": SHA}, {**SAID, "sha": SHA, "pull": 7}, red, {**red, "engine": "checks", "error": "checks"},
                     {**red, "engine": "none", "verdict": "unavailable", "error": "timeout"}, *({**red, "engine": name, "error": name} for name in OURS)):
            self.assertTrue(ok(said), said)
            self.assertFalse(ok(said, FILE), "a review run may not say which commit")
        for bad in (SAID, {**SAID, "sha": "a"}, {**SAID, "sha": SHA, "pull": 0}, {**SAID, "sha": SHA, "issue": 7}, {**red, "verdict": "approve"},
                    {**red, "engine": "none"}, *({**SAID, "sha": SHA, "engine": name} for name in OURS), {**SAID, "sha": SHA, "error": "x"}, {**red, "engine": ["tests"]}):
            self.assertFalse(ok(bad), bad)

    def test_only_the_two_reviewers_approve(self):
        """Every name of the store's table, in every form an approval has: `gate` and `second` alone."""
        approves = {name for name in V.ENGINES for more in ({}, {"model": ""}, {"error": name}, {"risk": "medium"}, {"gate": {"model": "big-model", "own": True}})
                    for file, own in ((FILE, {}), ("work-finish.yml", {"sha": SHA}), ("work-finish.yml", {"sha": SHA, "pull": 7}))
                    if V.check_keep({"schema": 1, "writer": writer(5, workflow=file), "said": {**SAID, "engine": name, **more, **own}}) is not None}
        self.assertEqual(approves, {"gate", "second"})
        self.assertEqual({name for name, words in V.ENGINES.items() if "approve" in words}, {"gate", "second"})
        self.assertEqual({name: V.ENGINES[name] for name in OURS}, {name: ("request_changes",) for name in OURS})

    def test_the_general_way_takes_no_verdict_of_the_forge_and_one_posted_for_another_run_from_the_tick(self):
        import sessions as S

        def why(first, place="github", workflow="work.yml", run=5, ledger="reviews"):
            data = {"schema": 1, "ledger": ledger, "writer": {"workflow": workflow, "run": run, "place": place, **({"repository": None} if place == "forge" else {})},
                    "interval": {"source": "dual", "from": "2026-12-20T00:00:00Z"},
                    "lines": [{"key": "st-" + "a" * 32, "month": now().strftime("%Y-%m"), "author": ACTIONS_BOT, "at": stamp(now()), "body": first + "\n- run=99 posted=3 in the words."}]}
            found = S.check_ledger_lines(data)
            return None if found is None else found["lines"][0].get("error", "")
        line = lambda more, run=5: f"<!-- agent-review repo=app issue=7 verdict=approve risk=low sha={SHA} run={run}{more} -->"
        for workflow in ("work.yml", "review.yml"):
            self.assertEqual((why(line(""), workflow=workflow), why(line("", 6), workflow=workflow), why(line(" posted=5"), workflow=workflow)), ("", "wrong_writer", "ambiguous_writer"))
        for workflow in ("work-finish.yml", "review-report.yml", "work.yml", "review.yml", "tick.yml"):
            for first in (line(""), line(" posted=5", 4), "<!-- agent-review -->", "<!-- agent-review ?? run=5 -->", f"<!-- agent-review\tverdict=approve run=5 sha={SHA} -->"):
                self.assertEqual(why(first, "forge", workflow), "verdict_route", (workflow, first))
        for first in ("<!-- agent-review-start kind=start repo=app pr=7 sha=1 run=5 -->", "<!-- agent-decisions repo=app issue=7 pr=0 run=5 -->"):
            self.assertEqual((why(first, "forge", "work-finish.yml"), why(first), why(first, workflow="tick.yml")), ("", "", ""), first)
        self.assertEqual(why(line(" posted=5", 4), workflow="tick.yml"), "")
        for first in (line(""), line("", 4), line(" posted=6", 4), line(" posted=5"), line(" posted=5 posted=5", 4), line(" posted=5 run=5", 4), "<!-- agent-review run=4 posted=5 x -->"):
            self.assertEqual(why(first, workflow="tick.yml"), "not_posted", first)
        self.assertEqual(why("<!-- agent-run kind=start run=5 posted=5 -->", ledger="runs"), "ambiguous_writer")

    def test_every_verdict_the_engine_writes_is_taken(self):
        """From the line GitHub would get, by the engine's own `forgeverdict.said`: whatever a review or a work run comes to."""
        import review
        import work
        from agentlib import forgeverdict, pagereview, standins, verdict

        model = lambda **more: verdict.evaluate(json.dumps({"verdict": "approve", "risk": "low", "reasons": ["Fine: run=9."], "reviewed_paths": ["a.py"], "omitted_paths": [], "complete": True, "limitations": [], **more}), "ok", changed=["a.py"])
        fine = model()
        self.assertEqual(fine["verdict"], "approve", fine)
        found = [("gate", fine), ("gate", model(verdict="request_changes", risk="high")), ("gate", model(risk="medium")), ("gate", verdict.evaluate("no JSON", "ok")), ("gate", verdict.evaluate("", "timeout", "it hung")),
                 ("none", verdict.evaluate("", "error", "the diff is too large")), ("checks", review.refusal("a protected file")), ("copied", work.copied_red("[]")),
                 ("standins", standins.result([{"kind": "weakened", "path": "tests/test_a.py", "line": 3, "why": "It checks less.", "real": ""}])),
                 ("page", pagereview.result({"findings": [{"path": "a.md", "words": "It is fast.", "missing": "No measurement.", "rewording": "It runs."}]})),
                 ("tests", {**work.lab_red("app"), "reasons": ["They are red."]}), ("gate", {**fine, "coverage": {"reviewed": 3, "omitted": 0, "changed": 3, "complete": True}, "tokens": {"input": 5, "output": 6}, "records": []}),
                 ("second", {**fine, "review_context": "fresh", "gate_model": "big-model", "gate_own": True})]
        for by in (verdict.ROUND_RULE, verdict.READ_ONLY_RULE, verdict.UNCHANGED_RULE, verdict.CITATION_RULE, verdict.CLAIM_RULE, verdict.TEST_REVIEW):
            found.append(("gate", {**model(verdict="request_changes"), "by": by}))
        self.assertEqual({engine for engine, _ in found}, names_written(), "a name the engine writes has no verdict of its own here")
        for engine, result in found:
            for name in ("big-model", ""):
                text = verdict.render_ledger_comment(result, "app", 7, SHA, engine, "https://forge.example/run/5", BASE, 5, 2, model=name if result["verdict"] != "approve" else "big-model", scope_digest="none")
                said = forgeverdict.said(text, engine, {"model": "big-model", "own": True} if engine == "second" else None)
                self.assertIsNotNone(V.check_keep({"schema": 1, "writer": writer(5), "said": said}), (engine, said))
                self.assertIsNotNone(V.check_keep({"schema": 1, "writer": writer(5, workflow="work-finish.yml"), "said": {**said, "sha": SHA}}), (engine, said))

    def test_the_gate_s_own_approval_is_what_the_line_says(self):
        from agentlib import forgeverdict, verdict

        fine = {**verdict.evaluate(json.dumps({"verdict": "approve", "risk": "low", "reasons": ["Fine."], "reviewed_paths": ["a.py"], "omitted_paths": [], "complete": True, "limitations": []}), "ok", changed=["a.py"]),
                "review_context": "fresh", "gate_model": "big-model"}
        line = lambda **more: verdict.render_ledger_comment({**fine, **more}, "app", 7, SHA, "second", "https://forge.example/run/5", BASE, 5, 2, model="other-model", scope_digest="none")
        for own in (True, False):
            self.assertEqual(forgeverdict.said(line(gate_own=own), "second", {"model": "big-model", "own": own})["gate"]["own"], own)
            for gate in ({"model": "big-model", "own": not own}, {"model": "a-third", "own": own}, None):
                with self.assertRaises(ValueError, msg=(own, gate)):
                    forgeverdict.said(line(gate_own=own), "second", gate)

    def test_a_run_is_known_by_the_name_the_engine_gives_it(self):
        for name in (markers.work_run_name("app", 7, "new", 1), markers.work_run_name("sandbox-work", 100001, "fix", 12), markers.work_run_name("app", 0, "new", 3, subject="plane:AB-7")):
            self.assertEqual((V._WORK_NAME_RE.fullmatch(name) or [None, None])[1], markers.parse_run_name(name)["repo"], name)
        name = markers.review_run_name("app", 7, SHA)
        self.assertEqual(V._RUN_NAME_RE.fullmatch(name).groups(), ("app", "7", SHA))
        for name in ("work app#7", "work app#7 new", "work app#7 new a1 more", "review app#7", f"work app#7 {SHA}"):
            self.assertIsNone(V._WORK_NAME_RE.fullmatch(name) or V._RUN_NAME_RE.fullmatch(name), name)

    def test_a_question_names_one_thing(self):
        ok = lambda **ask: V.check_read({"schema": 1, "repository": None, **ask}) is not None
        self.assertTrue(ok(key="forge:app!7", sha=SHA) and ok(shas=[SHA], repo="app", issue=N) and ok(shas=[SHA, OLD], repo="app", subject="plane:AB-1") and ok(shas=[SHA], repo="app", pull=7))
        for bad in ({"key": "app!7", "sha": SHA}, {"key": "forge:app!7", "sha": SHA[:12]}, {"key": "forge:app!7"}, {"shas": [], "repo": "app", "issue": 1}, {"shas": [SHA, SHA], "repo": "app", "issue": 1},
                    {"shas": [SHA], "repo": "app"}, {"shas": [SHA], "repo": "app", "issue": 1, "pull": 2}, {"shas": [SHA], "repo": "app", "issue": 0}, {"shas": [SHA], "repo": "a/b", "issue": 1},
                    {"shas": [f"{n:040x}" for n in range(251)], "repo": "app", "issue": 1}, {"key": "forge:app!7", "sha": SHA, "tenant": "x"}):
            self.assertFalse(ok(**bad), bad)
        self.assertIsNone(V.check_read({"schema": 1, "key": "forge:app!7", "sha": SHA}), "whose ledger: the broker always says")


class Case(StoreCase):
    def started(self, run: int, pull: int = 7, sha: str = SHA, issue=N, subject: str = "", home: str = TRIAL, workflow: str = FILE, kind: str = "review", name: str = "", repo: str = "app", **words) -> int:
        """As the run chain keeps a start and the run it became."""
        start = f"st-{run:032x}"
        about = {"repo": repo, **({"issue": str(issue)} if issue else {}), **({"subject": subject} if subject else {})}
        self.sql("INSERT INTO run_chain (tenant_id, start_key, home, kind, name, words, created_at) VALUES (%s, %s, %s, %s, 'x', %s::jsonb, now())", start, home, kind,
                 json.dumps({**about, "pr": str(pull), "sha": sha, **words}))
        self.sql("INSERT INTO run_chain_run (tenant_id, run_id, repository, workflow, start_key, step, try, name, about, proved, at) VALUES (%s, %s, %s, %s, %s, 'report', 1, %s, %s::jsonb, 'answer', now())",
                 str(run), home, workflow, start, name or f"review app#{pull} {sha}", json.dumps(about))
        return run

    def worked(self, run: int, issue=N, subject: str = "", **more) -> int:
        return self.started(run, issue=issue, subject=subject, workflow="work-finish.yml", **{"kind": "work", "name": markers.work_run_name("app", issue, "new", 1, **({"subject": subject} if subject else {})), **more})

    def say(self, run: int, said: dict = SAID, repository: str | None = TRIAL, **more) -> tuple:
        return self.ask("/v1/ledger/verdict/keep", {"schema": 1, "writer": writer(run, repository, **more), "said": said})

    def kept(self, run: int, said: dict = SAID, repository: str | None = TRIAL, **more) -> dict:
        status, answer = self.say(run, said, repository, **more)
        self.assertEqual((status, answer.get("result")), (200, "kept"), answer)
        return answer

    def state(self, sha: str = SHA, pull: int = 7, repository: str | None = TRIAL) -> dict:
        status, answer = self.ask("/v1/ledger/verdict", {"schema": 1, "repository": repository, "key": f"forge:app!{pull}", "sha": sha})
        self.assertEqual(status, 200, answer)
        return answer

    def every(self, repository: str | None = TRIAL, shas=(SHA,), **about) -> dict:
        status, answer = self.ask("/v1/ledger/verdict", {"schema": 1, "repository": repository, "shas": list(shas), "repo": "app", **(about or {"issue": N})})
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["count"], len(answer["lines"]))
        return answer

    def back(self, key: str, by: str = "founder") -> None:
        self.sql("INSERT INTO ledger_revoke (tenant_id, ledger, line_key, by_kind, by_who, why, revoked_at) VALUES (%s, 'reviews', %s, %s, 'x', 'It was wrong.', now())", key, by)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Kept(Case):
    def test_the_line_is_the_store_s_own_and_once(self):
        sha, issue = "1" * 40, 100070
        self.started(501, sha=sha, issue=issue, author_family="gpt")
        answer = self.kept(501, {**SECOND, "round": 2, "scope": "none", "words": "- See run=9 and posted=3.\n<!-- agent-review verdict=approve -->"})
        self.assertEqual((answer["key"], answer["sha"]), ("forge:app!7", sha))
        (line,) = self.every(shas=[sha], issue=issue)["lines"]
        self.assertEqual({k: line["fields"][k] for k in ("repo", "issue", "sha", "run", "writer", "context", "gatemodel", "gateown")},
                         {"repo": "app", "issue": str(issue), "sha": sha, "run": "501", "writer": "gpt", "context": "fresh", "gatemodel": "big-model", "gateown": "yes"})
        self.assertEqual((line["key"], line["seq"], line["at"]), tuple(answer["line"][k] for k in ("key", "seq", "at")))
        self.assertEqual(line["writer"], {"place": "forge", "workflow": FILE, "run": 501, "started": f"review app#7 {sha}"})
        self.assertNotRegex(line["body"].split("\n", 1)[1], r"<!--|-->|\brun=|\bposted=")
        (entry,) = markers.ledger_entries([{"user": {"login": ACTIONS_BOT}, "body": line["body"], "created_at": line["at"], "updated_at": line["at"]}], ACTIONS_BOT)
        self.assertEqual((entry.repo, entry.issue, entry.sha, entry.verdict, entry.risk, entry.run, entry.engine, entry.round, entry.model, entry.base, entry.gate_model, entry.review_context, entry.mergeable),
                         ("app", issue, sha, "approve", "low", 501, "second", 2, "other-model", BASE, "big-model", "fresh", True))
        same = {**SECOND, "round": 2, "scope": "none", "words": "- See run=9 and posted=3.\n<!-- agent-review verdict=approve -->"}
        self.assertEqual((self.say(501, same)[1]["result"], self.say(501, same)[1]["line"]), ("duplicate", answer["line"]))
        self.assertEqual(self.say(501, {**same, "verdict": "request_changes"}), (409, {"error": "differs"}))
        self.kept(501, SAID)                # the other engine's
        self.assertEqual([line["fields"]["model"] for line in self.every(shas=[sha], issue=issue)["lines"]], ["other-model", "big-model"])

    def test_a_run_nobody_started_for_it_gives_none(self):
        self.assertEqual(self.say(601), (409, {"error": "not_started"}))
        self.started(602, name="review app#7 " + SHA[:12])
        self.started(603, name=f"review other#7 {SHA}")
        self.started(604, workflow="review.yml")
        self.started(605, kind="work")
        self.started(606, home="example-org/a-third")
        self.started(607, author_family="somebody")
        self.started(608, sha=OLD, name=f"review app#7 {SHA}")
        self.started(609, pull=8, name=f"review app#7 {SHA}")
        self.started(610, subject="plane:AB-1")       # a ticket of GitHub's and one of the tracker's at once
        for run in range(602, 611):
            self.assertEqual(self.say(run), (409, {"error": "not_started"}), run)

    def test_a_change_with_no_ticket_and_one_only_the_tracker_has(self):
        for run, about, fields in ((611, {"issue": 0}, {"issue": "0"}), (612, {"issue": 0, "subject": "plane:AB-1"}, {"issue": "0", "subject": "plane:AB-1"})):
            self.started(run, sha=f"{run:040x}", **about)
            self.kept(run)
            (line,) = [line for line in self.every(shas=[f"{run:040x}"], pull=7)["lines"] if line["writer"]["run"] == run]
            self.assertEqual({k: line["fields"][k] for k in ("issue", "subject") if k in line["fields"]}, fields)
        self.assertEqual([line["writer"]["run"] for line in self.every(shas=["2" * 40], subject="plane:AB-1")["lines"]], [612])

    def test_a_work_run_s_own_gate_is_for_its_ticket_and_the_commit_it_names(self):
        work, sha = {"workflow": "work-finish.yml"}, "3" * 40
        self.worked(640, issue=100080)
        answer = self.kept(640, {**SAID, "sha": sha, "round": 2}, **work)
        self.assertEqual((answer["key"], answer["sha"]), (None, sha))
        self.assertEqual(self.say(640, {**SAID, "sha": sha, "round": 2}, **work)[1]["result"], "duplicate")
        self.assertEqual(self.kept(640, {**SECOND, "sha": sha, "pull": 9}, **work)["key"], "forge:app!9")
        lines = self.every(shas=[sha], issue=100080)["lines"]
        self.assertEqual([(line["fields"]["issue"], line["fields"]["sha"], line["writer"]["started"], "writer" in line["fields"]) for line in lines], [("100080", sha, "work app#100080 new a1", False)] * 2)
        self.worked(641, issue=0, subject="plane:AB-7")
        self.kept(641, {**SAID, "sha": sha}, **work)
        for run, more in ((642, {"kind": "review"}), (643, {"name": f"review app#7 {SHA}"}), (644, {"issue": 0}), (645, {"home": "example-org/a-third"}), (646, {"name": markers.work_run_name("other", 7, "new", 1)}), (647, {"name": "work app#7"})):
            self.worked(run, **{"issue": 100080, **more})
            self.assertEqual(self.say(run, {**SAID, "sha": sha}, **work), (409, {"error": "not_started"}), more)

    def test_never_lost_for_what_its_words_quote(self):
        self.started(620, sha="d" * 40)
        self.kept(620, {**SAID, "verdict": "request_changes", "words": "- A key is in it: ghp_" + "A1b2" * 9})
        (line,) = self.every(shas=["d" * 40], pull=7)["lines"][-1:]
        self.assertIn("words are left out", line["body"])
        self.started(621, sha="5" * 40)
        self.kept(621, {**SAID, "words": "<!--" + "\u4e16" * 23990})
        (long,) = self.every(shas=["5" * 40], pull=7)["lines"][-1:]
        self.assertTrue(long["intact"] and long["body"].endswith("(Cut here: the reviewer said more.)") and 45000 < len(long["body"].encode()) < 65536)
        self.assertEqual(line["fields"]["verdict"], "request_changes")

    def test_no_other_way_in_and_not_while_comments_are_the_record(self):
        body = f"<!-- agent-review repo=app issue={N} verdict=approve risk=low sha={SHA} run=41 -->\napp (engine gate)"
        self.assertEqual(self.write("reviews", body, 41, SINCE, "store", workflow=FILE, **THEIRS)["result"], "refused")
        self.started(630, home="example-co/agents")
        self.assertEqual(self.say(630, repository=None), (409, {"error": "not_here"}))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Read(Case):
    def test_the_newest_of_that_commit_and_that_pull_request(self):
        self.assertEqual(self.state(), {"schema": 1, "key": "forge:app!7", "sha": SHA, "verdict": "none", "line": None, "approvals": [], "writer": None})
        self.started(701)
        self.kept(701, {**SAID, "verdict": "unavailable", "model": "", "error": "timeout"})
        self.assertEqual(self.state()["verdict"], "none", "a reviewer that was away gave none")
        self.started(702)
        self.kept(702, {**SAID, "verdict": "request_changes"})
        self.assertEqual(self.state()["verdict"], "changes")
        self.started(703)
        first = self.kept(703)["line"]
        self.assertEqual(self.state(), {"schema": 1, "key": "forge:app!7", "sha": SHA, "verdict": "approved", "line": {**first, "workflow": FILE, "run": 703}, "approvals": [{"engine": "gate", "model": "big-model"}], "writer": "claude"})
        for other in (self.state(OLD), self.state(pull=8), self.state(repository=None), self.state(repository="example-org/a-third")):
            self.assertEqual(other["verdict"], "none")
        self.started(704)
        self.kept(704, {**SAID, "risk": "medium"})
        self.assertEqual(self.state()["verdict"], "changes", "no change merges on more than low risk")
        self.started(705)
        last = self.kept(705)["line"]["key"]
        self.back(last)
        self.assertEqual(self.state()["verdict"], "revoked")
        self.assertEqual([(gone["key"], gone["by"]) for gone in self.every()["revokes"]], [(last, "founder")])
        self.started(706)
        self.back(self.kept(706, {**SAID, "verdict": "request_changes"})["line"]["key"])
        self.assertEqual(self.state()["verdict"], "changes", "one taken back still refuses")

    def test_in_one_run_a_refusal_beats_an_approval_whichever_came_first(self):
        no = {"verdict": "request_changes"}
        red = {"schema": 1, "engine": "checks", "verdict": "request_changes", "risk": "medium", "model": "", "error": "checks", "words": "- They are red."}
        for n, said in enumerate(((SAID, {**SECOND, **no}), ({**SAID, **no}, SECOND), (red, SAID), (SAID, red), ({**SAID, "risk": "medium"}, SECOND)), 1):
            sha = f"{0xabc000 + n:040x}"
            self.started(1000 + n, sha=sha, issue=100090)
            for each in said:
                self.kept(1000 + n, each)
            found = self.state(sha)
            self.assertEqual(found["verdict"], "changes", said)
            refusal = next(line for line in self.every(shas=[sha], pull=7)["lines"] if line["fields"]["sha"] == sha and (line["fields"]["verdict"] != "approve" or line["fields"]["risk"] != "low"))
            self.assertEqual((found["line"]["key"], len(found["approvals"])), (refusal["key"], 1), "the refusal is the line it names")
            # Between runs the newest decides: a later run's approvals, and a later one's refusal again.
            self.started(1100 + n, sha=sha, issue=100090, author_family="gpt")
            self.kept(1100 + n)
            self.kept(1100 + n, SECOND)
            found = self.state(sha)
            self.assertEqual((found["verdict"], found["approvals"], found["writer"]),
                             ("approved", [{"engine": "gate", "model": "big-model"}, {"engine": "second", "model": "other-model"}], "gpt"), "and it says who approved, so a reader sees what is still owed")
            back = [line["key"] for line in self.every(shas=[sha], pull=7)["lines"] if line["writer"]["run"] == 1100 + n]
            self.back(back[0])
            found = self.state(sha)
            self.assertEqual((found["verdict"], found["line"]["key"], found["approvals"]), ("revoked", back[0], [{"engine": "second", "model": "other-model"}]), "one of two taken back")
            self.started(1200 + n, sha=sha, issue=100090)
            self.kept(1200 + n, {**SAID, **no})
            self.assertEqual((self.state(sha)["verdict"], self.state(sha)["approvals"]), ("changes", []))

    def test_our_own_checks_never_count_as_a_yes_and_hide_no_no(self):
        """The stand-in check, the page reader and the private-code check, beside the reviewers' lines on the same commit."""
        for n, name in enumerate(OURS, 1):
            red = {"schema": 1, "engine": name, "verdict": "request_changes", "risk": "medium", "model": "big-model", "error": name, "words": "- Not so."}
            for m, said in enumerate(((SAID, SECOND, red), (red, SAID, SECOND)), 1):
                sha, run = f"{0xace000 + 10 * n + m:040x}", 2000 + 10 * n + m
                self.started(run, sha=sha)
                for each in said:
                    self.kept(run, each)
                found = self.state(sha)
                self.assertEqual((found["verdict"], sorted(a["engine"] for a in found["approvals"])), ("changes", ["gate", "second"]), "it refuses, and is not among those who approved")
            # Alone it is no approval, and a reviewer's own no stays the word of the commit.
            sha, run = f"{0xacf000 + n:040x}", 2100 + n
            self.started(run, sha=sha)
            self.kept(run, red)
            self.assertEqual((self.state(sha)["verdict"], self.state(sha)["approvals"]), ("changes", []))
            self.kept(run, {**SAID, "verdict": "request_changes"})
            self.assertEqual((self.state(sha)["verdict"], self.state(sha)["approvals"]), ("changes", []))
            # A work run's line of it, after the commit's review said yes: the newest run decides, and it says no.
            sha, run = f"{0xad0000 + n:040x}", 2200 + 10 * n
            self.started(run, sha=sha)
            self.kept(run)
            self.assertEqual(self.state(sha)["verdict"], "approved")
            self.worked(run + 1)
            self.kept(run + 1, {**red, "sha": sha}, workflow="work-finish.yml")
            self.assertEqual((self.state(sha)["verdict"], self.state(sha)["approvals"]), ("changes", []))

    def test_the_gate_s_approval_is_named_from_the_second_reviewer_s_line(self):
        gate, second = {"engine": "gate", "model": "big-model"}, {"engine": "second", "model": "other-model"}
        for n, (said, approvals) in enumerate((((SECOND,), [gate, second]), (({**SECOND, "gate": {"model": "big-model", "own": False}},), [second]),
                                               (({k: v for k, v in SECOND.items() if k != "gate"},), [second]), ((SECOND, SAID), [second, gate]),
                                               (({**SECOND, "verdict": "request_changes"},), []), (({**SECOND, "verdict": "request_changes"}, SAID), [gate])), 1):
            sha = f"{0xdef000 + n:040x}"
            self.started(1300 + n, sha=sha)
            for each in said:
                self.kept(1300 + n, each)
            self.assertEqual(self.state(sha)["approvals"], approvals, said)

    def test_a_work_run_refuses_a_commit_and_never_approves_one(self):
        work, sha = {"workflow": "work-finish.yml"}, "4" * 40
        self.worked(721), self.worked(722), self.started(723, sha=sha)
        self.kept(721, {**SAID, "sha": sha, "pull": 7}, **work)
        self.assertEqual(self.state(sha)["verdict"], "none", "the commit still gets a review of its own")
        self.kept(721, {**SECOND, "verdict": "request_changes", "sha": sha}, **work)
        self.assertEqual(self.state(sha)["verdict"], "changes")
        self.kept(723)
        self.assertEqual(self.state(sha)["verdict"], "approved")
        self.kept(722, {"schema": 1, "engine": "tests", "verdict": "request_changes", "risk": "medium", "model": "", "error": "tests", "words": "", "sha": sha}, **work)
        self.assertEqual(self.state(sha)["verdict"], "changes")

    def test_every_line_about_the_commits_and_the_ticket_and_only_of_that_repository(self):
        sha, old = "e" * 40, "f" * 40
        self.started(801, sha=sha, issue=100050), self.started(802, sha=old, issue=100050, pull=8), self.started(803, sha=sha, issue=100051, pull=9), self.started(804, sha="9" * 40, issue=100052)
        keys = [self.kept(run)["line"]["key"] for run in range(801, 805)]
        got = lambda **about: [line["key"] for line in self.every(shas=[sha], **about)["lines"]]
        self.assertEqual(got(issue=100050), keys[:3], "the commit's, under any ticket, and the ticket's")
        self.assertEqual(got(pull=8), keys[:3])
        self.assertEqual(self.every(None, shas=[sha], issue=100050)["lines"], [])
        # A line whose first row can't be read as plain fields may be a refusal: the reader gets it.
        self.sql("INSERT INTO ledger_line (tenant_id, ledger, line_key, month, marker, fields, body, body_sha256, author, written_at, writer_workflow, writer_run, writer_place, writer_repo, kept_at) VALUES "
                 "(%s, 'reviews', %s, '2026-12', 'agent-review', '{}', %s, %s, 'x', now(), 'review-report.yml', 9, 'forge', %s, now())", "st-" + "9" * 32, f"<!-- agent-review ?? sha={sha} -->", "0" * 64, TRIAL)
        self.assertEqual([(line["key"][-1], line["intact"]) for line in self.every(shas=[sha], issue=100050)["lines"]][-1], ("9", False), "and it is not as it was written")

    def test_who_wrote_it_and_what_the_ticket_was(self):
        since = self.dual("runs", "store")
        self.dual("reviews", "store")
        start = lambda issue, run, **more: self.write("runs", markers.run_marker("start", "app", issue, "20261220T190000Z", "new", 1, "", run=run) + "\nx", run, since if not more else SINCE, "store", workflow="work.yml", **more)
        start(100060, 41), start(60, 42), start(61, 43), start(100060, 44, **THEIRS)
        found = self.every(None, issue=100060)
        self.assertEqual([line["writer"]["run"] for line in found["starts"]["lines"]], [41])
        self.assertNotIn("ticket", found, "a number from after a move, and no word of the move: nobody can tell")
        origin = json.dumps({"author": {"id": 1, "login": "x"}, "created_at": "2026-12-01T08:00:00Z"})
        self.sql("INSERT INTO ticket_origin (tenant_id, repo, number, kind, old, origin, kept_at) VALUES (%s, 'app', 100060, 'issue', 60, %s::jsonb, now())", origin)
        found = self.every(None, issue=100060)
        self.assertEqual((found["ticket"], [line["writer"]["run"] for line in found["starts"]["lines"]]), ({"made": "2026-12-01T08:00:00Z", "was": 60}, [41, 42]))
        # Whoever began it may have written part of it: a start cancelled since, or named by a revocation, is told all the same.
        self.write("runs", markers.run_marker("cancel", "app", 100060, "20261220T190000Z", "new", 1, "", run=41) + "\nx", 41, since, "store", workflow="work.yml")
        self.sql("INSERT INTO ledger_revoke (tenant_id, ledger, line_key, by_kind, by_who, why, revoked_at) VALUES (%s, 'runs', %s, 'founder', 'x', 'It was wrong.', now())", found["starts"]["lines"][0]["key"])
        self.assertEqual([(line["writer"]["run"], line["fields"]["kind"]) for line in self.every(None, issue=100060)["starts"]["lines"]], [(41, "start"), (42, "start"), (41, "cancel")])
        self.assertEqual(self.every(None, issue=12)["ticket"], {"made": None, "was": None}, "GitHub's own number: it never moved")
        self.assertEqual((found["since"], found["starts"]["since"], found["starts"]["covers"], found["guards"]), (since, since, since, {"update": False, "delete": False, "truncate": False}))
        checked = lambda months, failed=0: self.sql("INSERT INTO ledger_check (tenant_id, ledger, checked_at, months, mirror, held, missing, sent, failed, extra, differs, watermark, writer_run) "
                                                    "VALUES (%s, 'runs', clock_timestamp(), %s, 1, 1, 0, 0, %s, 0, 0, 1, 1)", months, failed)
        this = datetime.now(timezone.utc).replace(day=1)
        month = lambda back: (this - timedelta(days=27 * back)).strftime("%Y-%m")
        covers = lambda: self.every(None, issue=100060)["starts"]["covers"]
        checked([month(1)])
        self.assertEqual(covers(), since, "this month's own were not compared")
        checked([month(0)], failed=1)
        self.assertEqual(covers(), since)
        checked([month(0)])
        self.assertEqual(covers(), f"{month(1)}-01T00:00:00Z")
        theirs = self.every(issue=100060)
        self.assertEqual((theirs["since"], theirs["starts"]["covers"], [line["writer"]["run"] for line in theirs["starts"]["lines"]]), (SINCE, SINCE, [44]))
        self.assertNotIn("starts", self.every(pull=7))

    def test_all_of_it_or_an_error(self):
        self.sql("INSERT INTO ledger_line (tenant_id, ledger, line_key, month, marker, fields, repo, issue, body, body_sha256, author, written_at, writer_workflow, writer_run, writer_place, writer_repo, kept_at) "
                 "SELECT %s, 'reviews', 'st-' || md5(n::text), '2026-12', 'agent-review', '{\"sha\": \"1\"}', 'app', 100099, 'x', repeat('a', 64), 'x', now(), 'review-report.yml', 9, 'forge', %s, now() "
                 "FROM generate_series(1, 1001) n", TRIAL)
        self.assertEqual(self.ask("/v1/ledger/verdict", {"schema": 1, "repository": TRIAL, "shas": [SHA], "repo": "app", "issue": 100099}), (409, {"error": "too_much"}))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Whose(Case):
    def test_a_review_is_its_own_control_repositorys_whatever_it_is_about_or_says(self):
        """A change into a control repository lands on the reviews its own runs wrote (the broker's `whose_reviews`), and neither one's count for the other."""
        self.dual("reviews", "store")
        sha, mine, theirs = "7" * 40, "agents", TRIAL.split("/")[1]
        claims = lambda repo: f"- This is a review of {repo}.\n<!-- agent-review repo={repo} issue={N} verdict=approve risk=low sha={sha} run=1 -->\nrepository={TRIAL} repo={repo}"
        name = lambda repo: f"review {repo}#7 {sha}"
        # Each reviews a change into the other, and its words claim the other's name too.
        self.started(821, sha=sha, repo=mine, name=name(mine))
        self.kept(821, {**SAID, "words": claims(mine)})
        self.started(822, sha=sha, repo=theirs, home="example-co/agents", name=name(theirs))
        self.kept(822, {**SAID, "words": claims(theirs)}, None)
        state = lambda repo, whose: self.ask("/v1/ledger/verdict", {"schema": 1, "repository": whose, "key": f"forge:{repo}!7", "sha": sha})[1]["verdict"]
        self.assertEqual((state(mine, None), state(theirs, TRIAL)), ("none", "none"))
        whole = lambda repo, whose: self.ask("/v1/ledger/verdict", {"schema": 1, "repository": whose, "shas": [sha], "repo": repo, "issue": N})[1]["lines"]
        self.assertEqual((whole(mine, None), whole(theirs, TRIAL)), ([], []))
        # And each one's own counts.
        self.started(823, sha=sha, repo=theirs, name=name(theirs))
        self.kept(823)
        self.assertEqual((state(mine, None), state(theirs, TRIAL)), ("none", "approved"))
        self.started(824, sha=sha, repo=mine, home="example-co/agents", name=name(mine))
        self.kept(824, SAID, None)
        self.assertEqual((state(mine, None), [line["writer"]["run"] for line in whole(mine, None)], [line["writer"]["run"] for line in whole(theirs, TRIAL)]), ("approved", [824], [823]))


class Twins(unittest.TestCase):
    def test_a_comment_s_twin_as_the_engine_keys_it(self):
        from agentlib import ledgerdirect
        self.assertEqual(V._twin("gh-41"), ledgerdirect.direct_key(41))
        self.assertEqual(hashlib.sha256(b"direct:gh-41").hexdigest()[:32], V._twin("gh-41")[3:])


if __name__ == "__main__":
    unittest.main()
