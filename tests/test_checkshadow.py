"""The check reads' shadow (agentlib/checkshadow.py; P5f): a commit's check
runs, statuses and workflow runs, and the default branch's, judged against
the tick before's by the bus's check events, never changing a read."""

from __future__ import annotations

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import checkshadow, incremental, plancost  # noqa: E402

T0 = 1_765_700_000
NOW = T0 + 600
SHA = "4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f"


def stamp(when):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(status="completed", conclusion="success", name="test"):
    return {"name": name, "status": status, "conclusion": conclusion, "head_sha": SHA, "output": {"title": "All good", "summary": "secret notes"}}


class Client:
    def __init__(self, answers):
        self.answers, self.calls, self.graphql_calls, self.asked = answers, 0, 0, []

    def _answer(self, key):
        self.calls += 1
        self.asked.append(key)
        return json.loads(json.dumps(self.answers[key]))

    def check_runs(self, owner, repo, sha):
        return self._answer(("check_runs", repo, sha))

    def statuses(self, owner, repo, sha):
        return self._answer(("statuses", repo, sha))

    def runs_for_sha(self, owner, repo, sha):
        return self._answer(("runs_for_sha", repo, sha))


def answers(change=None):
    base = {("check_runs", "app", SHA): [run()], ("statuses", "app", SHA): [{"context": "deploy", "state": "success", "updated_at": stamp(T0)}],
            ("runs_for_sha", "app", SHA): [{"name": "CI", "status": "completed", "conclusion": "success"}],
            ("check_runs", "app", "main"): [run(conclusion="failure")], ("statuses", "app", "main"): []}
    base.update(change or {})
    return base


READS = (lambda gh: gh.check_runs("acme", "app", SHA), lambda gh: gh.statuses("acme", "app", SHA), lambda gh: gh.runs_for_sha("acme", "app", SHA),
         lambda gh: gh.check_runs("acme", "app", "main"), lambda gh: gh.statuses("acme", "app", "main"))


def bus(events=(), start=T0 - 7200, fetched=NOW - 60, complete=True):
    part = {"from": stamp(start), "fetched_at": stamp(fetched), "complete": complete, "events": list(events)}
    return {"from": stamp(start), "fetched_at": stamp(fetched), "complete": True, "events": [], "checks": part}


def event(sha=SHA[:7], at=T0 + 60, repo="acme/app"):
    return {"seq": 9, "repo": repo, "type": "check_suite.completed", "at": stamp(at), "sha": sha, "number": 12, "head": "agent/issue-3", "conclusion": "success"}


def tick(given, carried=None, document=None, shadow=True, now=NOW, reads=READS, checks=None, lab=None, skip=None):
    """One Plan's check reads through the wrapper. `lab`: the answers the
    tick before kept in the lab, as the fetch leaves them."""
    objects = incremental.Objects.load(carried) if carried is not None else incremental.Objects()
    objects.keep_answers = shadow
    if lab is not None:
        objects.load_answers(lab)
    if document is not None:
        objects.checks.load_bus(document, now=now)
    client = Client(given)
    wrapped = incremental.Incremental(client, objects, "acme", shadow=shadow, clock=lambda: now, checks=checks, skip=skip)
    got = [read(wrapped) for read in reads]
    return objects, client, got


def carried(change=None):
    objects, _client, _got = tick(answers(change), now=T0)
    return objects.dump()


class Judging(unittest.TestCase):
    def test_settled_and_quiet_is_same(self):
        objects, client, got = tick(answers(), carried(), bus())
        self.assertEqual(len(client.asked), 5, "every read still goes to GitHub")
        self.assertEqual(got[0][0]["output"]["summary"], "secret notes")
        c = objects.checks.counts
        self.assertEqual((c["same"], c["differ"], c["saved"]), (5, 0, 5))
        self.assertEqual(objects.checks.fields()["kinds"], {"check_runs": [2, 0], "runs_for_sha": [1, 0], "statuses": [2, 0]})

    def test_an_event_of_the_commit_or_of_the_repository_moves(self):
        objects, _client, _got = tick(answers(), carried(), bus([event()]))
        self.assertEqual(objects.checks.counts["moved"], 5, "the commit's, and any of the repository's for the branch's reads")
        objects, _client, _got = tick(answers(), carried(), bus([event(sha="0000000")]))
        self.assertEqual((objects.checks.counts["moved"], objects.checks.counts["same"]), (2, 3), "another commit moves only the branch's reads")
        objects, _client, _got = tick(answers(), carried(), bus([event(repo="other-org/app")]))
        self.assertEqual(objects.checks.counts["same"], 5, "another organisation's repository")

    def test_a_change_with_no_event_differs(self):
        changed = {("statuses", "app", SHA): [{"context": "deploy", "state": "failure", "updated_at": stamp(T0 + 100)}]}
        objects, _client, _got = tick(answers(changed), carried(), bus())
        self.assertEqual((objects.checks.counts["differ"], objects.checks.differing), (1, ["app statuses 4e5f6a7"]))
        self.assertIn("1 differently", objects.words("shadow"))
        # The Plan's log line names it too (ticket 4476: the names were kept and never printed).
        cost = plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), objects, "shadow")
        line = [w for w in plancost.summary_lines(cost) if w.startswith("Checks, by the bus")][0]
        self.assertIn("Differing: app statuses 4e5f6a7.", line)
        self.assertNotIn("failure", " ".join(plancost.summary_lines(cost)), "names only, never an answer")
        self.assertNotIn("Differing", plancost.ledger_line(cost), "the cost comment keeps its numbers only")

    def test_an_unsettled_answer_is_never_judged(self):
        pending = {("check_runs", "app", SHA): [run(status="in_progress", conclusion=None)]}
        objects, _client, _got = tick(answers(), carried(pending), bus())
        self.assertEqual((objects.checks.counts["pending"], objects.checks.counts["same"]), (1, 4))

    def test_no_bus_is_unknown_and_off_judges_nothing(self):
        for why, document in (("none", None), ("an older broker", {"events": []}), ("cut short", bus(complete=False)),
                              ("starts after the read", bus(start=T0 - 60))):
            objects, _client, _got = tick(answers(), carried(), document)
            self.assertEqual(objects.checks.counts["unknown"], 5, why)
        objects, _client, _got = tick(answers(), carried(), bus(), shadow=False)
        self.assertEqual(sum(objects.checks.counts.values()), 0)


def quiet(start=NOW):
    """A time near `start` that is no read's tick to be read afresh."""
    numbers = [checkshadow.store_number(ref) for ref in (SHA, "main")]
    for step in range(incremental.RESYNC_TICKS * 2):
        when = start + step * incremental.TICK_SECONDS
        if not any(incremental.resync_due("app", n, when) for n in numbers):
            return when
    raise AssertionError("no quiet tick")


class On(unittest.TestCase):
    """`plan.incremental_checks: "on"`: a settled read answered from memory
    when the bus has no check event of its commit since."""

    def run_on(self, carried_change=None, events=(), lab_change=None, skip=None, now=None, document=True):
        before, _client, _got = tick(answers(carried_change), now=T0)
        lab = before.dump_answers()
        if lab_change:
            lab_change(lab)
        now = now or quiet()
        return tick(answers(), before.dump(), bus(events, fetched=now - 60) if document else None, now=now, checks="on", lab=lab, skip=skip)

    def test_settled_quiet_reads_come_from_memory(self):
        objects, client, got = self.run_on()
        self.assertEqual(client.asked, [], "no read asked GitHub")
        self.assertEqual(got[0][0]["output"]["summary"], "secret notes", "the answer itself, from the lab")
        self.assertEqual(got[3], answers()[("check_runs", "app", "main")])
        self.assertEqual((objects.checks.counts["answered"], objects.checks.answered), (5, {"check_runs": 2, "runs_for_sha": 1, "statuses": 2}))
        self.assertEqual({row["at"] for row in objects.dump()["checks"]["rows"]}, {T0}, "the time GitHub gave it is carried")
        self.assertEqual(len(objects.answers_new), 5, "kept again for the next tick")
        cost = plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), objects, "shadow")
        self.assertIn("checks_answered=5", plancost.ledger_line(cost).split())
        self.assertIn("5 answered from memory instead of GitHub", " ".join(plancost.summary_lines(cost)))
        self.assertIn("5 answered from memory (check_runs 2, runs_for_sha 1, statuses 2)", objects.checks.words())

    def test_an_event_asks_github(self):
        _objects, client, _got = self.run_on(events=[event()])
        self.assertEqual(len(client.asked), 5, "the commit moved, and so did its repository for the branch's reads")
        _objects, client, _got = self.run_on(events=[event(sha="0000000")])
        self.assertEqual(sorted(client.asked), [("check_runs", "app", "main"), ("statuses", "app", "main")], "another commit: the branch's reads")

    def test_pending_unknown_resync_and_skipped_ask_github(self):
        pending = {("check_runs", "app", SHA): [run(status="in_progress", conclusion=None)]}
        objects, client, _got = self.run_on(carried_change=pending)
        self.assertEqual(client.asked, [("check_runs", "app", SHA)], "a pending answer is never answered from memory")
        _objects, client, _got = self.run_on(document=False)
        self.assertEqual(len(client.asked), 5, "no bus: nothing to judge by")
        sha = checkshadow.store_number(SHA)
        due = next(T0 + 600 * k for k in range(1, 40) if incremental.resync_due("app", sha, T0 + 600 * k)
                   and not incremental.resync_due("app", checkshadow.store_number("main"), T0 + 600 * k))
        _objects, client, _got = self.run_on(now=due)
        self.assertEqual(sorted(k[0] for k in client.asked), ["check_runs", "runs_for_sha", "statuses"], "the commit's tick to be read afresh")
        _objects, client, _got = self.run_on(skip={"statuses"})
        self.assertEqual(sorted(client.asked), [("statuses", "app", SHA), ("statuses", "app", "main")])

    def test_an_answer_not_the_one_remembered_asks_github(self):
        def tamper(lab):
            for item in lab["answers"]:
                if item["key"] == f"runs_for_sha|{SHA}":
                    item["answer"] = [{"name": "CI", "status": "completed", "conclusion": "failure"}]
                    item["sha256"] = incremental.digest(item["answer"])
        _objects, client, got = self.run_on(lab_change=tamper)
        self.assertEqual(client.asked, [("runs_for_sha", "app", SHA)], "its digest is not the plan-kept one")
        self.assertEqual(got[2][0]["conclusion"], "success")

    def test_shadow_keeps_settled_answers_and_answers_nothing(self):
        pending = {("check_runs", "app", SHA): [run(status="in_progress", conclusion=None)]}
        before, _client, _got = tick(answers(pending), now=T0)
        lab = before.dump_answers()
        self.assertEqual(sorted(a["key"].split("|")[0] for a in lab["answers"]), ["check_runs", "runs_for_sha", "statuses", "statuses"],
                         "only a settled answer is kept")
        for item in lab["answers"]:
            self.assertTrue(0 < item["number"] < 2 ** 31, "the store keys an answer by a positive number")
        _objects, client, _got = tick(answers(), before.dump(), bus(fetched=quiet() - 60), now=quiet(), checks="shadow", lab=lab)
        self.assertEqual(len(client.asked), 5)

    def test_the_switch(self):
        import dataclasses

        import fake_github as fx
        from agentlib import config as config_mod
        self.assertEqual(config_mod.parse(fx.BUSINESS).plan_incremental_checks, "shadow")
        on = config_mod.parse(fx.BUSINESS + '\nplan:\n  incremental: "shadow"\n  incremental_checks: "on"\n')
        self.assertEqual((incremental.checks_mode(on), incremental.answers_needed(on), incremental.pulls_mode(on)), ("on", True, "shadow"))
        self.assertEqual(incremental.checks_mode(dataclasses.replace(on, plan_incremental="off")), "off", "nothing while the incremental Plan is off")
        self.assertFalse(incremental.answers_needed(config_mod.parse(fx.BUSINESS + '\nplan:\n  incremental: "shadow"\n')))
        with self.assertRaises(config_mod.ConfigError):
            config_mod.parse(fx.BUSINESS + "\nplan:\n  incremental_checks: always\n")
        self.assertEqual(config_mod.parse(fx.BUSINESS + "\nplan:\n  incremental_skip: [statuses]\n").plan_incremental_skip, ("statuses",))


class Carried(unittest.TestCase):
    def test_digests_shas_and_two_branch_names_only(self):
        objects, _client, _got = tick(answers({("check_runs", "app", "secret-launch"): []}), now=T0,
                                      reads=READS + (lambda gh: gh.check_runs("acme", "app", "secret-launch"),))
        part = objects.dump()
        text = json.dumps(part["checks"])
        for words in ("secret notes", "All good", "deploy", "secret-launch"):
            self.assertNotIn(words, text)
        self.assertEqual(len(part["checks"]["rows"]), 5)
        self.assertEqual(incremental.Objects.load(json.loads(json.dumps(part))).checks.old, objects.checks.new)
        part["checks"]["rows"][0]["settled"] = not part["checks"]["rows"][0]["settled"]
        self.assertEqual(incremental.Objects.load(part).checks.old, {})


class CostLine(unittest.TestCase):
    def test_the_line_says_checks(self):
        objects, _client, _got = tick(answers(), carried(), bus())
        line = plancost.ledger_line(plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), objects, "shadow")).split()
        for field in ("checks_same=5", "checks_differ=0", "checks_moved=0", "checks_pending=0", "checks_unknown=0", "checks_saved=5", "checks_bus=ok",
                      "checks_kinds=check_runs:2/0,runs_for_sha:1/0,statuses:2/0"):
            self.assertIn(field, line)


if __name__ == "__main__":
    unittest.main()
