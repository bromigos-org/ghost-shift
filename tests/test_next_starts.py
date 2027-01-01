"""A slot that frees between two plans gets the last plan's next ready start
(docs/how-it-works.md, "A slot that frees between two plans"): what Plan works
out beyond the free slots, what Act asks again before it starts one, and what
the next tick may take over from the last plan (scripts/next_starts.py)."""

import base64
import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub
from test_planner import actions

import act
import next_starts
import session_tick
from agentlib import config, infrahold, markers, planner, runtime
from agentlib.github import GitHubError

CHANGED = fx.ago(hours=2)


def org(tickets, going=()):
    """A repository with ready `tickets`, and a work run going for each of `going`."""
    gh = FakeGitHub()
    gh.add_repo("app")
    for number in tickets:
        gh.add_issue("app", number, labeled_at=fx.ago(days=1, minutes=-number))
    for item in gh.items["app"]:
        item["updated_at"] = CHANGED
    gh.runs = [run(n) for n in going]
    return gh


def run(number, status="in_progress", minutes=20):
    return {"id": 9000 + number, "path": ".github/workflows/work.yml", "display_title": f"work app#{number} new a1", "status": status, "created_at": fx.ago(minutes=minutes),
            "updated_at": fx.ago(minutes=minutes), "conclusion": None if status != "completed" else "success", "event": "workflow_dispatch"}


def plan(gh, slots):
    return planner.build_plan(fx.cfg(max_parallel_work=slots, max_new_work_per_tick=40), gh, NOW, 2, ())


def starts_of(gh):
    return [int(entry[3]["issue"]) for entry in gh.did("dispatch") if entry[1] == "work.yml"]


class WhatPlanWorksOut(unittest.TestCase):
    def test_a_few_starts_beyond_the_slots_are_worked_out_and_still_wait(self):
        gh = org(range(1, 25))
        found = plan(gh, 2)
        begun = [a["issue"] for a in actions(found, "work")]
        self.assertEqual(begun, [1, 2])
        ahead = found["next_starts"]
        self.assertEqual([a["issue"] for a in ahead], list(range(3, 3 + planner.NEXT_STARTS)), "the next in the same order, and no more of them")
        self.assertEqual({a["updated_at"] for a in ahead}, {CHANGED})
        self.assertEqual(set(ahead[0]) - {"updated_at"}, set(actions(found, "work")[0]), "a whole start, as Act takes one")
        said = [w for w in found["waiting"] if "no free work slot" in w["why"]]
        self.assertEqual(sorted(w["number"] for w in said), list(range(3, 25)), "each still waits, and says so once")
        self.assertEqual(found["ready_held"]["held"], {"queued-slots": 22})

    def test_they_change_nothing_else_the_plan_decides(self):
        with_ = plan(org(range(1, 9)), 2)
        with mock.patch.object(planner, "NEXT_STARTS", 0):
            without = plan(org(range(1, 9)), 2)
        self.assertNotIn("next_starts", without)
        with_.pop("next_starts")
        self.assertEqual(with_.keys(), without.keys())
        for key in with_:
            self.assertEqual(with_[key], without[key], key)

    def test_a_start_that_is_not_plain_waits_for_a_plan(self):
        gh = org([1, 2, 3])
        gh.items["app"][1].pop("updated_at")
        found = plan(gh, 1)
        self.assertEqual([a["issue"] for a in found["next_starts"]], [3], "2: nothing says whether it changes")


class WhatActStarts(unittest.TestCase):
    def setUp(self):
        self.gh = org(range(1, 9))
        self.found = plan(self.gh, 2)

    def act(self, found=None, slots=2, rate=None, going=()):
        found = copy.deepcopy(found or self.found)
        self.gh.runs = [run(n) for n in going]
        if rate:
            self.gh.rate = {"core": rate}
        self.actor = act.Actor(fx.cfg(max_parallel_work=slots), self.gh, self.gh, "main")
        with mock.patch.object(runtime, "now", lambda: NOW), mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77"}):
            self.actor.run(found)
        return found

    def test_a_slot_that_freed_since_the_plan_is_filled(self):
        self.act()
        self.assertEqual(starts_of(self.gh), [1, 2], "the plan's own took both slots")
        self.gh.log.clear()
        after = self.act(slots=4)
        self.assertEqual(starts_of(self.gh), [1, 2, 3, 4])
        self.assertEqual([a["issue"] for a in after["actions"] if a["type"] == "work"], [1, 2, 3, 4], "each reading of the plan has them")
        self.assertNotIn(3, [w["number"] for w in after["waiting"] if w["kind"] == "queued"])
        self.assertEqual(after["ready_held"]["held"], {"queued-slots": 4})
        self.assertIn("8 ready, 4 selected", after["ready_held"]["line"])
        self.assertIn("a slot freed since the plan", [r for r in self.actor.results if r[1] == "app#3"][0][2])

    def test_the_slots_are_counted_now_and_the_limit_holds(self):
        found = {**self.found, "actions": []}
        self.act(found, slots=3, going=(20, 21))
        self.assertEqual(starts_of(self.gh), [3])
        self.gh.log.clear()
        self.act(found, slots=3, going=(20, 21, 22))
        self.assertEqual(starts_of(self.gh), [])
        self.act(found, slots=3, going=(20, 3))
        self.assertEqual(starts_of(self.gh), [4], "3 is at work already")
        self.gh.log.clear()
        self.gh.fail["unfinished_runs"] = GitHubError(502, "GET", "runs", "Bad gateway")
        self.act(found, slots=9)
        self.assertEqual((starts_of(self.gh), self.actor.failed), ([], 0), "not known: none")

    def test_a_ticket_that_changed_since_the_plan_waits_for_the_next(self):
        items = {item["number"]: item for item in self.gh.items["app"]}
        items[3]["updated_at"] = fx.ago(minutes=1)
        items[4]["state"] = "closed"
        items[5]["labels"].append({"name": "agent-working"})
        items[6]["labels"] = []
        self.act({**self.found, "actions": []}, slots=9)
        self.assertEqual(starts_of(self.gh), [7, 8])
        self.assertEqual([r[1] for r in self.actor.results if r[0] == "left for the next plan"], ["app#3", "app#4", "app#5", "app#6"])

    def test_the_allowance_rule_is_acts_own(self):
        reset = int((NOW + timedelta(minutes=40)).timestamp())
        self.act({**self.found, "actions": []}, slots=9, rate={"remaining": 900, "limit": 5750, "reset": reset})
        self.assertEqual((starts_of(self.gh), self.actor.failed), ([], 0))
        self.assertEqual([(r[0], r[1]) for r in self.actor.results], [("left for the next plan", "app#3")], "asked once: the rest would hear the same")
        self.act({**self.found, "actions": []}, slots=9, rate={"remaining": 5000, "limit": 5750, "reset": reset})
        self.assertEqual(starts_of(self.gh), [3, 4, 5, 6, 7, 8])

    def test_what_the_runs_going_still_need_is_kept_as_they_are_now(self):
        found = {**self.found, "actions": []}
        self.act(found, slots=9, going=(20, 21))
        ages, _moved, _rounds, _planned = self.actor.going(found | {"active_runs": {"began": [{"repo": "app", "at": fx.ago(minutes=20)}] * 2}}, NOW.timestamp(), 0)
        self.assertEqual(ages, [1200.0, 1200.0])
        self.assertTrue(infrahold.kept_calls(2400, ages, 35)["runs"])


class Fetch(unittest.TestCase):
    """What the next tick takes over from the last plan."""

    def setUp(self):
        self.found = plan(org(range(1, 9)), 2)
        self.found.update(generated_at=fx.ago(minutes=18), settings=config.settings_digest())
        self.gh = FakeGitHub()
        self.lead, self.choices, self.turn = {"requests": []}, {"choices": []}, (True, "")
        self.ticks, self.listed = [{"id": 52}, {"id": 51}], [{"id": 7, "workflow_run": {"id": 51}}]

    def kept(self, found, tick=51, digest=None, name="cycle-plan.json"):
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr(name, json.dumps({"schema": 1, "run_id": str(tick), "plan": found}))
        return packed.getvalue(), digest or f"sha256:{hashlib.sha256(packed.getvalue()).hexdigest()}"

    def fetch(self, **how):
        raw, digest = self.kept(self.found, **how)
        self.asked = gh = mock.Mock()
        # The newest tick yielded and kept no plan; the one before it did.
        gh.get.side_effect = lambda path, **query: {"artifacts": self.listed} if path.endswith("/actions/artifacts") and query.get("name") == "cycle-plan" else None
        gh.run_artifact.side_effect = lambda _org, _repo, number, name: {"id": 7, "digest": digest} if number == 51 and name == "cycle-plan" else None
        gh.artifact_zip.return_value = raw
        with tempfile.TemporaryDirectory() as folder:
            for name, said in (("lead.json", self.lead), ("choices.json", self.choices)):
                if said is not None:
                    with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
                        json.dump(said, handle)
            output = os.path.join(folder, "output")
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": output, "GITHUB_RUN_ID": "77", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.cfg().control_repo}"}), \
                    mock.patch.object(next_starts.config, "load", lambda: fx.cfg()), mock.patch.object(runtime, "now", lambda: NOW), \
                    mock.patch.object(runtime, "github_from_env", lambda _name: gh), mock.patch.object(next_starts.starts, "own_branch", lambda *_a: "main"), \
                    mock.patch.object(next_starts.plan_kept, "candidates", lambda *_a: self.ticks), \
                    mock.patch.object(next_starts.tick_turn, "turn", lambda _cfg: self.turn), mock.patch("builtins.print") as self.said:
                self.assertEqual(next_starts.main([folder]), 0)
            path = os.path.join(folder, next_starts.OUT)
            if not os.path.exists(path):
                self.assertFalse(os.path.exists(output) and open(output, encoding="utf-8").read(), "no output, so no token and no start")
                return None
            with open(output, encoding="utf-8") as handle:
                self.assertIn("app", handle.read())
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)

    def numbers(self, **how):
        found = self.fetch(**how)
        return None if found is None else [a["issue"] for a in found["next_starts"]]

    def test_ticks_that_kept_no_plan_never_hide_the_last_one(self):
        """2026-12-24, 20:02 PT: 8 ticks without GitHub's allowance since a plan 38 minutes old, and the slots stood empty."""
        self.ticks = [{"id": n} for n in range(90, 50, -1)]
        self.assertEqual(self.numbers(), [3, 4, 5, 6, 7, 8])
        self.assertEqual((self.asked.get.call_count, self.asked.run_artifact.call_count), (1, 1), "one question, not one for each tick")

    def test_a_plan_past_its_age_stays_refused_however_far_back(self):
        self.ticks = [{"id": n} for n in range(90, 50, -1)]
        self.found["generated_at"] = fx.ago(minutes=46)
        self.assertIsNone(self.fetch())
        self.assertIn("more than 45 minutes ago", str(self.said.mock_calls))

    def test_only_a_tick_that_checks_out_is_opened(self):
        """The list by name has every run's: a pull request's own workflow may upload one called the same."""
        self.listed.insert(0, {"id": 9, "workflow_run": {"id": 99}})
        self.assertEqual(self.numbers(), [3, 4, 5, 6, 7, 8])
        self.assertEqual([call.args[2] for call in self.asked.run_artifact.mock_calls], [51])
        self.ticks = [{"id": 52}]
        self.assertIsNone(self.fetch())
        self.asked.run_artifact.assert_not_called()

    def test_none_listed_or_all_expired_is_no_plan(self):
        for listed in ([], [{"id": 7, "expired": True, "workflow_run": {"id": 51}}], [{"id": 7, "workflow_run": None}, "x"]):
            self.listed = listed
            self.assertIsNone(self.fetch(), listed)
            self.assertIn("no recent tick kept a plan", str(self.said.mock_calls))

    def test_the_last_plans_next_starts_are_taken(self):
        found = self.fetch()
        self.assertEqual([a["issue"] for a in found["next_starts"]], [3, 4, 5, 6, 7, 8])
        self.assertEqual(found["actions"], [], "nothing else of that plan is done again")
        self.assertEqual(found["active_runs"]["rounds"][-1]["at"], fx.ago(minutes=18), "that round is spent; the one that begins is still to keep for")
        self.assertEqual(found["generated_at"], markers.iso(NOW))

    def test_act_starts_them_from_that_file(self):
        found = self.fetch()
        gh = org(range(1, 9))
        actor = act.Actor(fx.cfg(max_parallel_work=3), gh, gh, "main")
        gh.runs = [run(20)]
        with mock.patch.object(runtime, "now", lambda: NOW), mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77"}):
            actor.run(found)
        self.assertEqual((starts_of(gh), actor.failed), ([3, 4], 0))

    def test_what_somebody_asked_about_since_waits_for_the_plan(self):
        self.lead = {"requests": [{"kind": "drop", "repo": "app", "issue": 4}, {"text": f"look at https://github.com/{fx.ORG}/app/issues/6 first"}]}
        self.choices = {"choices": [{"choice": "pause", "issue": f"{fx.ORG}/app#3"}, {"choice": "pause", "issue": f"{fx.ORG}/web-app#5"}, {"choice": "pause", "issue": f"{fx.ORG}/app#77"}]}
        self.assertEqual(self.numbers(), [5, 7, 8])
        self.found["actions"].append({"type": "choice", "kind": "pause", "repo": "app", "issue": 7})
        self.assertEqual(self.numbers(), [5, 8], "what that plan itself did to a ticket came after it judged the start")

    def test_nothing_is_taken_when_that_is_not_known(self):
        for name in ("lead", "choices"):
            before = getattr(self, name)
            setattr(self, name, None)
            self.assertIsNone(self.fetch(), name)
            setattr(self, name, before)
        self.turn = (False, "the forge's tick counts")
        self.assertIsNone(self.fetch())

    def test_an_account_held_since_starts_nothing(self):
        self.lead["holds"] = [{"account": a["account"]} for a in self.found["next_starts"][:1]]
        left = self.numbers() or []
        self.assertNotIn(3, left)

    def test_an_old_or_doubtful_plan_is_not_used(self):
        self.assertIsNone(self.fetch(digest="sha256:" + "0" * 64))
        self.assertIsNone(self.fetch(name="other.json"))
        self.assertIsNone(self.fetch(tick=50), "another run's plan")
        self.found["generated_at"] = fx.ago(minutes=46)
        self.assertIsNone(self.fetch())
        self.found["generated_at"] = "soon"
        self.assertIsNone(self.fetch())

    def test_a_plan_made_with_other_settings_is_not_used(self):
        self.found["settings"] = "0" * 64
        self.assertIsNone(self.fetch())
        self.assertIn("business.yml, policy.yml or projects.yml changed since the last plan", self.said.call_args.args[0])
        del self.found["settings"]
        self.assertIsNone(self.fetch())
        self.assertIn("does not say which settings", self.said.call_args.args[0])

    def test_one_made_with_the_same_settings_is_used_by_a_newer_engine_too(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ("business.yml", "projects.yml"):
                with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
                    handle.write("home: github\n")
            with mock.patch.object(config, "repo_root", lambda: root):
                self.found["settings"] = config.settings_digest()
                with open(os.path.join(root, "engine.py"), "w", encoding="utf-8") as handle:
                    handle.write("new = True\n")
                self.assertEqual(self.numbers(), [3, 4, 5, 6, 7, 8])
                for name, text in (("projects.yml", "home: forge\n"), ("policy.yml", "paused: true\n")):
                    path = os.path.join(root, name)
                    before = open(path, encoding="utf-8").read() if os.path.exists(path) else None
                    with open(path, "w", encoding="utf-8") as handle:
                        handle.write(text)
                    self.assertIsNone(self.fetch(), name)
                    if before is None:
                        os.remove(path)
                    else:
                        with open(path, "w", encoding="utf-8") as handle:
                            handle.write(before)
                self.assertEqual(self.numbers(), [3, 4, 5, 6, 7, 8])

    def test_a_plan_with_nothing_ahead_starts_nothing(self):
        self.found.pop("next_starts")
        self.assertIsNone(self.fetch())


if __name__ == "__main__":
    unittest.main()


class OnTheForge(unittest.TestCase):
    """There the last plan's next starts come from the file each tick hands the session store, never from an artifact."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="next-forge-")
        self.addCleanup(shutil.rmtree, self.dir)
        self.found = {**plan(org(range(1, 9)), 2), "settings": config.settings_digest(), "generated_at": fx.ago(minutes=12)}
        self.kept = {}          # run -> (kept_at, the file as the store has it)
        self.asked = []
        for name, value in (("lead.json", {"requests": [], "holds": []}), ("choices.json", {"choices": []})):
            self.write(name, value)

    def write(self, name, value):
        with open(os.path.join(self.dir, name), "w", encoding="utf-8") as handle:
            json.dump(value, handle)

    def store(self, _broker, route, body, **_more):
        """The broker's two routes and the store behind them, 512 bytes a part."""
        self.asked.append((route, body))
        if route == session_tick.INPUT_ROUTE:
            self.kept[int(os.environ["GITHUB_RUN_ID"])] = (markers.iso(runtime.now()), base64.b64decode(body["gz"]))
            return {"schema": 1, "result": "kept"}
        if "run" not in body:
            return {"schema": 1, "side": "forge", "runs": [{"run": run, "attempt": 1, "kept_at": at, "bytes": len(raw)} for run, (at, raw) in sorted(self.kept.items())]}
        if body["run"] not in self.kept:
            return {"schema": 1, "run": body["run"], "missing": True}
        raw = self.kept[body["run"]][1]
        return {"schema": 1, "run": body["run"], "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "from": body["from"],
                "gz": base64.b64encode(raw[body["from"]:body["from"] + 512]).decode()}

    def here(self, run, now=NOW):
        patches = (mock.patch.object(session_tick, "ledger_post", self.store), mock.patch.object(runtime, "now", lambda: now),
                   mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "GITHUB_RUN_ID": str(run), "AGENT_BROKER_URL": "http://broker.example:8080"}))
        for one in patches:
            one.start()
            self.addCleanup(one.stop)

    def tick(self, run, found, minutes=10):
        """A tick before this one: its plan kept and handed over, as its own steps do."""
        with mock.patch.object(session_tick, "ledger_post", self.store), mock.patch.object(runtime, "now", lambda: NOW - timedelta(minutes=minutes)), \
                mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "GITHUB_RUN_ID": str(run), "AGENT_BROKER_URL": "http://broker.example:8080"}):
            self.write("plan.json", found)
            session_tick.keep(os.path.join(self.dir, "plan.json"), os.path.join(self.dir, "no-feed"), self.dir)
            session_tick.hand_over(self.dir)

    def step(self, run=50, turn=(True, "the switch in the lab says `forge`")):
        out = io.StringIO()
        self.here(run)
        cfg = fx.cfg()
        with mock.patch.object(config, "load", lambda *_a, **_k: cfg), mock.patch.object(runtime, "require_control_repo", lambda _cfg: None), \
                mock.patch.object(next_starts.tick_turn, "turn", lambda _cfg: turn), mock.patch.object(runtime, "github_from_env", side_effect=AssertionError("GitHub asked")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(next_starts.main([self.dir]), 0)
        path = os.path.join(self.dir, next_starts.OUT)
        if not os.path.exists(path):
            return None, out.getvalue()
        with open(path, encoding="utf-8") as handle:
            return json.load(handle), out.getvalue()

    def test_the_next_tick_takes_what_the_last_one_left(self):
        self.tick(41, self.found)
        taken, said = self.step()
        self.assertEqual([a["issue"] for a in taken["next_starts"]], [3, 4, 5, 6, 7, 8], said)
        self.assertEqual(taken, next_starts.take(self.found, "[]", set(), NOW), "the same as from the whole plan")
        self.assertGreater(len([1 for route, body in self.asked if "run" in body]), 1, "read in parts")

    def test_the_newest_plan_decides_and_a_tick_without_one_is_passed_over(self):
        self.tick(41, self.found, minutes=20)
        self.tick(42, {**self.found, "next_starts": self.found["next_starts"][:1]})
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "GITHUB_RUN_ID": "43", "AGENT_BROKER_URL": "http://broker.example:8080"}), \
                mock.patch.object(session_tick, "ledger_post", self.store), mock.patch.object(runtime, "now", lambda: NOW):
            session_tick._keep_document(self.dir, {}, None, {"remaining": 1})      # the allowance stopped it before it planned
            session_tick.hand_over(self.dir)
        self.tick(51, self.found, minutes=1)                                       # a later run than this one
        self.assertEqual([a["issue"] for a in self.step(run=50)[0]["next_starts"]], [3])

    def test_ticks_that_kept_no_plan_never_hide_the_last_one(self):
        self.tick(21, self.found, minutes=40)
        for run in range(22, 36):
            with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "GITHUB_RUN_ID": str(run), "AGENT_BROKER_URL": "http://broker.example:8080"}), \
                    mock.patch.object(session_tick, "ledger_post", self.store), mock.patch.object(runtime, "now", lambda: NOW):
                session_tick._keep_document(self.dir, {}, None, {"remaining": 1})
                session_tick.hand_over(self.dir)
        self.assertEqual([a["issue"] for a in self.step()[0]["next_starts"]], [3, 4, 5, 6, 7, 8])

    def test_nothing_to_start_stands_against_an_older_plan(self):
        self.tick(41, self.found, minutes=20)
        self.tick(42, {**self.found, "next_starts": []})
        taken, said = self.step()
        self.assertIsNone(taken)
        self.assertIn("left no start", said)

    def test_what_holds_at_github_holds_here(self):
        self.tick(41, {**self.found, "settings": "0" * 64})
        self.assertIn("changed since the last plan", self.step()[1])
        self.tick(41, {**self.found, "generated_at": fx.ago(minutes=46)})
        self.assertIn("more than 45 minutes ago", self.step()[1])
        self.tick(41, self.found)
        self.assertIn("this tick may not act", self.step(turn=(False, "the switch in the lab says `github`"))[1])
        self.write("lead.json", {"requests": [{"kind": "pause", "repo": "app", "issue": 3}], "holds": []})
        self.assertEqual([a["issue"] for a in self.step()[0]["next_starts"]], [4, 5, 6, 7, 8], "the Lead asked about it since")

    def test_a_file_that_is_not_right_stops_it_and_no_older_one_is_taken(self):
        self.tick(41, self.found, minutes=20)
        self.tick(42, self.found)
        self.kept[42] = (self.kept[42][0], self.kept[42][1][:-9])
        taken, said = self.step()
        self.assertIsNone(taken)
        self.assertIn("tick 42's file in the store could not be read", said)

    def test_no_recent_tick_or_no_answer(self):
        self.tick(41, self.found, minutes=50)
        self.assertIn("no recent tick kept a plan", self.step()[1])
        with mock.patch.object(OnTheForge, "store", side_effect=session_tick.NotSent("the account broker answered 503")):
            self.assertIn("the account broker answered 503", self.step()[1])

    def test_a_file_at_github_has_none_of_it(self):
        self.write("plan.json", self.found)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "9"}):
            session_tick.keep(os.path.join(self.dir, "plan.json"), os.path.join(self.dir, "no-feed"), self.dir)
        with open(os.path.join(self.dir, session_tick.INPUT_FILE), encoding="ascii") as handle:
            self.assertNotIn("next", json.load(handle))


class NextReviews(unittest.TestCase):
    """2026-12-23: a review place on the lab's model that frees is filled at once, not at the next round's Act: the plan
    keeps the reviews that waited only for a place (`next_reviews`), and the tick a review's end wakes starts them."""

    def review(self, number=12, sha=fx.SHA):
        return {"type": "review", "why": "all checks green; no verdict that counts; a review place freed since the plan", "repo": "app", "pr": number,
                "sha": sha, "runner": "acme-lab", "account": 0, "task_hash": "", "epoch": "0", "author_family": "claude"}

    def act(self, reviews, going=0, started_since=(), head=fx.SHA):
        gh = FakeGitHub()
        gh.add_repo("app")
        for number in {r["pr"] for r in reviews}:
            gh.add_pull("app", number, 7, sha=head)
        gh.runs = [{"id": 8000 + n, "path": ".github/workflows/review.yml", "display_title": f"review app#{900 + n} {'%040x' % n}", "status": "in_progress",
                    "created_at": fx.ago(minutes=5), "event": "workflow_dispatch"} for n in range(going)]
        gh.runs_of = {"review.yml": [{"id": 8100 + n, "display_title": f"review app#{n} {fx.SHA}", "status": "completed", "created_at": fx.ago(minutes=2)}
                                     for n in started_since]}
        actor = act.Actor(fx.cfg(), gh, gh, "main")
        plan = {"generated_at": markers.iso(NOW), "planned_at": fx.ago(minutes=10), "actions": [], "next_starts": [], "next_reviews": reviews}
        with mock.patch.object(runtime, "now", lambda: NOW), mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77"}):
            actor.run(plan)
        return [int(entry[3]["pr"]) for entry in gh.did("dispatch") if entry[1] == "review.yml"], actor

    def test_a_free_place_is_filled_at_once(self):
        started, _ = self.act([self.review(12), self.review(13)], going=2)
        self.assertEqual(started, [12, 13], "4 places, 2 going")

    def test_the_places_are_counted_now(self):
        self.assertEqual(self.act([self.review(12), self.review(13)], going=3)[0], [12])
        self.assertEqual(self.act([self.review(12)], going=4)[0], [])

    def test_a_review_started_since_or_a_new_head_waits_for_the_plan(self):
        started, actor = self.act([self.review(12)], started_since=(12,))
        self.assertEqual(started, [])
        self.assertIn("started since the plan", [r for r in actor.results if r[1] == "app#12"][0][2])
        self.assertEqual(self.act([self.review(12)], head=fx.SHA2)[0], [], "the pull request got another head")

    def test_one_that_needs_a_claude_account_waits_for_a_plan(self):
        self.assertEqual(self.act([{**self.review(12), "account": None}])[0], [])

    def test_the_next_tick_takes_them_from_the_last_plan(self):
        found = {"generated_at": fx.ago(minutes=18), "actions": [], "settings": config.settings_digest(), "next_reviews": [self.review(12)]}
        taken = next_starts.take(found, "[]", set(), NOW)
        self.assertEqual([r["pr"] for r in taken["next_reviews"]], [12])
        self.assertEqual(taken["planned_at"], fx.ago(minutes=18))
        self.assertEqual(next_starts.take({**found, "next_reviews": [{**self.review(12), "sha": "x"}], "next_starts": [{"repo": "app", "issue": 3}]},
                                          "[]", set(), NOW).get("next_reviews"), None, "out of shape: not taken")
        with self.assertRaises(next_starts.Nothing):
            next_starts.take({**found, "actions": [{"repo": "app", "number": 12}]}, "[]", set(), NOW)
