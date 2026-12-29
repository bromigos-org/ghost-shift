"""The pull requests' shadow (agentlib/prshadow.py; P5d): each engine pull
request read judged against the tick before's by the lab's event bus, never
changing a read; carried as digests and numbers only."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import incremental, plancost, prshadow  # noqa: E402

T0 = 1_765_700_000  # the tick before read at this time
NOW = T0 + 600


def stamp(when):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pull(number=12, branch="agent/issue-3", sha="abc", updated=T0 - 3600, title="Fix the thing", owner="acme/app", **more):
    return {"number": number, "state": "open", "title": title, "updated_at": stamp(updated), "comments": 1, "mergeable_state": "clean",
            "head": {"ref": branch, "sha": sha, "repo": {"full_name": owner, "pushed_at": stamp(updated), "stargazers_count": 3}},
            "base": {"ref": "main", "repo": {"full_name": "acme/app", "open_issues_count": 9}}, **more}


class Client:
    """The planner's client, counting its calls."""

    def __init__(self, answers):
        self.answers, self.calls, self.graphql_calls, self.asked = answers, 0, 0, []

    def _answer(self, key):
        self.calls += 1
        self.asked.append(key)
        return json.loads(json.dumps(self.answers[key]))

    def pulls_for_branch(self, owner, repo, branch, state="all"):
        return self._answer(("pulls_for_branch", repo, branch, state))

    def pull(self, owner, repo, number):
        return self._answer(("pull", repo, number))

    def pull_files(self, owner, repo, number, max_pages=40):
        return self._answer(("pull_files", repo, number))

    def pull_commits(self, owner, repo, number, max_pages=3):
        return self._answer(("pull_commits", repo, number))


def bus(events=(), start=T0 - 7200, fetched=NOW - 60, complete=True):
    return {"from": stamp(start), "fetched_at": stamp(fetched), "complete": complete, "events": list(events)}


def event(number=12, head="agent/issue-3", at=T0 + 60, repo="acme/app"):
    """As the store gives it: the repository by its full name (the relay's subject)."""
    return {"seq": 5, "repo": repo, "number": number, "type": "pull_request.synchronize", "at": stamp(at), "head": head, "state": "open",
            "merged": False, "sha": "abcdef1"}


def tick(answers, carried=None, document=None, shadow=True, now=NOW, reads=None, pulls=None, lab=None, skip=None):
    """One Plan's reads through the wrapper; the Objects it leaves. `lab`:
    the answers the tick before kept in the lab, as the fetch leaves them."""
    objects = incremental.Objects.load(carried) if carried is not None else incremental.Objects()
    objects.keep_answers = shadow
    if lab is not None:
        objects.load_answers(lab)
    if document is not None:
        objects.pulls.load_bus(document, now=now)
    client = Client(answers)
    wrapped = incremental.Incremental(client, objects, "acme", shadow=shadow, clock=lambda: now, pulls=pulls, skip=skip)
    got = [read(wrapped) for read in (reads or READS)]
    return objects, client, got


READS = (lambda gh: gh.pulls_for_branch("acme", "app", "agent/issue-3"), lambda gh: gh.pull("acme", "app", 12),
         lambda gh: gh.pull_files("acme", "app", 12, max_pages=5), lambda gh: gh.pull_commits("acme", "app", 12))


def answers(change=None):
    base = {("pulls_for_branch", "app", "agent/issue-3", "all"): [pull()], ("pull", "app", 12): pull(),
            ("pull_files", "app", 12): [{"filename": "secret/plan.txt", "sha": "f1", "status": "modified"}],
            ("pull_commits", "app", 12): [{"sha": "c1", "commit": {"message": "Fix it", "comment_count": 0}}]}
    base.update(change or {})
    return base


class Digest(unittest.TestCase):
    def test_what_moves_without_an_event_is_left_out(self):
        moved = pull(updated=T0 + 300, comments=4, mergeable_state="dirty")
        moved["head"]["repo"]["stargazers_count"] = 99
        self.assertEqual(prshadow.digest(pull()), prshadow.digest(moved))
        self.assertNotEqual(prshadow.digest(pull()), prshadow.digest(pull(sha="def")), "a push is not left out")
        self.assertNotEqual(prshadow.digest(pull()), prshadow.digest(pull(title="Another")), "an edit is not left out")


class Judging(unittest.TestCase):
    def carried(self, change=None):
        objects, _client, _got = tick(answers(change), now=T0)
        return objects.dump()

    def test_nothing_moved_is_same_and_counts_the_calls(self):
        objects, client, got = tick(answers(), self.carried(), bus())
        self.assertEqual(got[1]["title"], "Fix the thing", "every read is GitHub's answer")
        self.assertEqual(len(client.asked), 4, "every read still goes to GitHub")
        fields = objects.pulls.fields()
        self.assertEqual((fields["same"], fields["differ"], fields["saved"], fields["bus"]), (4, 0, 4, "ok"))
        self.assertEqual(fields["kinds"], {"pull": [1, 0], "pull_commits": [1, 0], "pull_files": [1, 0], "pulls_for_branch": [1, 0]})

    def test_an_event_since_is_moved(self):
        objects, _client, _got = tick(answers({("pull", "app", 12): pull(sha="def")}), self.carried(), bus([event()]))
        self.assertEqual((objects.pulls.counts["moved"], objects.pulls.counts["differ"]), (4, 0), "the branch and the pull request moved")
        objects, _client, _got = tick(answers({("pull", "app", 12): pull(sha="def")}), self.carried(), bus([event(repo="ACME/App")]))
        self.assertEqual(objects.pulls.counts["moved"], 4, "GitHub's names are not case-sensitive")
        objects, _client, _got = tick(answers(), self.carried(), bus([event(repo="other-org/app")]))
        self.assertEqual(objects.pulls.counts["same"], 4, "another organisation's repository of the same name")
        older = bus([event(at=T0 - 3 * 3600 + 7200)])  # long before the tick before's read
        objects, _client, _got = tick(answers(), self.carried(), dict(older, **{"from": stamp(T0 - 3 * 3600)}))
        self.assertEqual(objects.pulls.counts["same"], 4)

    def test_a_change_with_no_event_differs_and_is_named(self):
        objects, _client, _got = tick(answers({("pull_files", "app", 12): [{"filename": "secret/plan.txt", "sha": "f2", "status": "modified"}]}),
                                      self.carried(), bus())
        self.assertEqual((objects.pulls.counts["differ"], objects.pulls.differing), (1, ["app pull_files 12"]))
        self.assertIn("1 differently", objects.words("shadow"))

    def test_a_change_after_the_bus_was_read_is_late(self):
        later = answers({("pull", "app", 12): pull(sha="def", updated=NOW - 30)})
        objects, _client, _got = tick(later, self.carried(), bus(fetched=NOW - 60))
        self.assertEqual((objects.pulls.counts["late"], objects.pulls.counts["differ"]), (1, 0))

    def test_nothing_to_judge_by_is_unknown(self):
        for why, document in (("no bus", None), ("the bus starts after the read", bus(start=T0 - 60)), ("cut short", bus(complete=False)),
                              ("stale", bus(fetched=NOW - prshadow.BUS_FRESH - 1))):
            objects, _client, _got = tick(answers(), self.carried(), document)
            self.assertEqual((objects.pulls.counts["unknown"], objects.pulls.counts["same"]), (4, 0), why)
        fork = {("pull", "app", 12): pull(owner="someone/app"), ("pulls_for_branch", "app", "agent/issue-3", "all"): [pull(owner="someone/app")]}
        objects, _client, _got = tick(answers(fork), self.carried(fork), bus())
        self.assertEqual(objects.pulls.counts["unknown"], 3, "a fork's branch is not on the bus; the branch list itself is")

    def test_files_and_commits_learn_the_branch_from_the_tick_before(self):
        only = (READS[2], READS[3])
        objects, _client, _got = tick(answers(), self.carried(), bus(), reads=only)
        self.assertEqual(objects.pulls.counts["same"], 2)

    def test_off_carries_and_judges_nothing(self):
        objects, _client, _got = tick(answers(), self.carried(), bus(), shadow=False)
        self.assertEqual(sum(objects.pulls.counts.values()), 0)
        self.assertNotIn("prs", objects.fields("off"))
        self.assertEqual(len(objects.dump()["pulls"]["rows"]), 4)


def quiet(start=NOW):
    """A time near `start` that is neither pull request's tick to be read afresh."""
    for step in range(incremental.RESYNC_TICKS * 2):
        when = start + step * incremental.TICK_SECONDS
        if not any(incremental.resync_due("app", n, when) for n in (3, 12)):
            return when
    raise AssertionError("no quiet tick")


class On(unittest.TestCase):
    """P5e: answered from memory when the bus says nothing moved. No business can switch it on (`test_the_switch`)."""

    def before(self, change=None):
        objects, _client, _got = tick(answers(change), now=T0)
        return objects.dump(), objects.dump_answers()

    def run_on(self, change=None, events=(), lab_change=None, skip=None, now=None):
        carried, lab = self.before()
        if lab_change:
            lab_change(lab)
        now = now or quiet()
        return tick(answers(change), carried, bus(events, fetched=now - 60), now=now, pulls="on", lab=lab, skip=skip)

    def test_quiet_reads_come_from_memory(self):
        objects, client, got = self.run_on()
        self.assertEqual(client.asked, [], "no read asked GitHub")
        self.assertEqual(got[1]["title"], "Fix the thing")
        self.assertEqual(got[2], answers()[("pull_files", "app", 12)], "the answer itself, from the lab")
        self.assertEqual((objects.pulls.counts["answered"], objects.pulls.answered),
                         (4, {"pull": 1, "pull_commits": 1, "pull_files": 1, "pulls_for_branch": 1}))
        self.assertEqual({row["at"] for row in objects.dump()["pulls"]["rows"]}, {T0}, "the time GitHub gave it is carried")
        self.assertEqual(len(objects.answers_new), 4, "kept again for the next tick")
        self.assertIn("prs_answered=4", plancost.ledger_line(plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None),
                                                                                         objects, "shadow")).split())

    def test_an_event_a_resync_or_a_skipped_kind_asks_github(self):
        _objects, client, _got = self.run_on(events=[event()])
        self.assertEqual(len(client.asked), 4, "the branch and the pull request moved")
        due = next(T0 + 600 * k for k in range(1, 20) if incremental.resync_due("app", 12, T0 + 600 * k)
                   and not incremental.resync_due("app", 3, T0 + 600 * k))
        _objects, client, _got = self.run_on(now=due)
        self.assertEqual(sorted(k[0] for k in client.asked), ["pull", "pull_commits", "pull_files"], "pull request 12's tick to be read afresh")
        _objects, client, _got = self.run_on(skip={"pull_files"})
        self.assertEqual([k[0] for k in client.asked], ["pull_files"])

    def test_an_answer_not_the_one_remembered_asks_github(self):
        def tamper(lab):
            for item in lab["answers"]:
                if item["key"].startswith("pull|"):
                    item["answer"] = dict(item["answer"], title="Changed in the lab")
                    item["sha256"] = incremental.digest(item["answer"])
        _objects, client, got = self.run_on(lab_change=tamper)
        self.assertEqual([k[0] for k in client.asked], ["pull"], "its digest is not the plan-kept one")
        self.assertEqual(got[1]["title"], "Fix the thing")

    def test_shadow_keeps_the_answers_and_answers_nothing(self):
        carried, lab = self.before()
        self.assertEqual(sorted((a["number"], a["key"]) for a in lab["answers"]),
                         [(3, "pulls_for_branch|agent/issue-3|all"), (12, "pull_commits|12|3"), (12, "pull_files|12|5"), (12, "pull|12|")])
        _objects, client, _got = tick(answers(), carried, bus(fetched=quiet() - 60), now=quiet(), pulls="shadow", lab=lab)
        self.assertEqual(len(client.asked), 4)

    def test_the_switch(self):
        import dataclasses
        from agentlib import config as config_mod
        import fake_github as fx
        self.assertEqual(config_mod.parse(fx.BUSINESS).plan_incremental_pulls, "shadow")
        shadow = config_mod.parse(fx.BUSINESS + '\nplan:\n  incremental: "shadow"\n')
        with contextlib.redirect_stderr(io.StringIO()) as said:
            asked = config_mod.parse(fx.BUSINESS + '\nplan:\n  incremental: "shadow"\n  incremental_pulls: "on"\n')
        self.assertEqual((asked, said.getvalue().count("\n")), (shadow, 1), "no error: read as shadow, in one line that says why")
        self.assertIn("mergeable", said.getvalue())
        on = dataclasses.replace(shadow, plan_incremental_pulls="on")
        self.assertEqual((incremental.pulls_mode(on), incremental.answers_needed(on)), ("shadow", False), "however it got there, never from memory")
        self.assertEqual(incremental.pulls_mode(dataclasses.replace(shadow, plan_incremental_pulls="off")), "off")
        self.assertEqual(incremental.pulls_mode(dataclasses.replace(shadow, plan_incremental="off")), "off", "nothing while the incremental Plan is off")
        with self.assertRaises(config_mod.ConfigError):
            config_mod.parse(fx.BUSINESS + "\nplan:\n  incremental_pulls: always\n")
        self.assertEqual(config_mod.parse(fx.BUSINESS + "\nplan:\n  incremental_skip: [pull_files]\n").plan_incremental_skip, ("pull_files",))

class Carried(unittest.TestCase):
    def test_round_trip_holds_no_text(self):
        objects, _client, _got = tick(answers(), now=T0)
        part = objects.dump()
        text = json.dumps(part)
        for words in ("Fix the thing", "secret/plan.txt", "Fix it"):
            self.assertNotIn(words, text, "ticket 1230: digests, numbers and engine branch names only")
        again = incremental.Objects.load(json.loads(text))
        self.assertEqual(again.pulls.old, objects.pulls.new)

    def test_another_branch_is_not_carried(self):
        objects, _client, _got = tick({("pulls_for_branch", "app", "feature/secret-name", "all"): []}, now=T0,
                                      reads=(lambda gh: gh.pulls_for_branch("acme", "app", "feature/secret-name"),))
        self.assertEqual(objects.dump()["pulls"]["rows"], [])

    def test_anything_out_of_place_is_none(self):
        objects, _client, _got = tick(answers(), now=T0)
        part = objects.dump()
        part["pulls"]["rows"][0]["at"] += 1
        again = incremental.Objects.load(part)
        self.assertEqual(again.pulls.old, {})
        older = {k: v for k, v in objects.dump().items() if k != "pulls"}
        self.assertEqual(incremental.Objects.load(older).pulls.old, {}, "a plan-kept from before")

    def test_an_event_out_of_shape_leaves_the_bus_unused(self):
        pulls = prshadow.Pulls()
        self.assertTrue(pulls.load_bus(bus([dict(event(), head="feature/x")]), now=NOW))
        self.assertIsNone(pulls.bus)


class CostLine(unittest.TestCase):
    def test_the_line_says_prs(self):
        objects, _client, _got = tick(answers(), Judging().carried(), bus())
        cost = plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), objects, "shadow")
        self.assertIn("Pull requests, by the bus (read): 4 read(s)", " ".join(plancost.summary_lines(cost)))
        line = plancost.ledger_line(cost)
        for field in ("prs_same=4", "prs_differ=0", "prs_moved=0", "prs_late=0", "prs_unknown=0", "prs_saved=4", "prs_bus=ok",
                      "prs_kinds=pull:1/0,pull_commits:1/0,pull_files:1/0,pulls_for_branch:1/0"):
            self.assertIn(field, line.split())
        fields = cost["incremental"]["prs"]
        self.assertEqual((fields["same"], fields["differ"]), (4, 0))


if __name__ == "__main__":
    unittest.main()
