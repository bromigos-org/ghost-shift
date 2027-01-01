"""Runs the tick starts on the lab's forge (docs/how-it-works.md, "Runs on
the lab's forge"; agentlib/forgestarts.py): business.yml `forge_runs`, the
kinds held until they can run there, the start line before the broker is
asked, one run however often it is asked, and what a later tick does about a
start nobody answered."""

import contextlib
import dataclasses
import io
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import act
import fake_github as fx
import lead_tick
import plan as plan_script
import test_builder_prs
import test_shell_sets
from fake_actor import TASK, ActorFixture
from fake_github import EPOCH, NOW, SHA, TICK_RUN, TIP, FakeGitHub
from chain_list import shows
from test_forge_read import Asked
from test_forge_tickets import HOME, given, label, ticket

from agentlib import approvals, brokerclient, config, controlpaths, dispatchstatus, feed, forgestarts, held, lanes as lanes_mod, ledgerdirect, ledgerstore, ledgerwrite, markers, planner, schedules, starts
from agentlib.forgetickets import ForgeTickets
from agentlib.github import ACTIONS_BOT, GitHubError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BROKER = "http://broker.lab:8080"
ALL = {"app": ("work", "review", "schedule"), "control": ("schedule",)}
THERE = {"work": True, "review": True, "schedule": True}


def cfg(runs=None):
    return dataclasses.replace(fx.cfg(), forge_runs=ALL if runs is None else runs)


def chain(start, name, state="open", at=None, over=None):
    return {"start": start, "kind": name.split(" ")[0], "name": name, "state": state, "created_at": at or fx.ago(minutes=20), "over_at": over}


class Broker:
    """The account broker as the tick sees it: what it was asked, and one run for each start."""

    def __init__(self, *answers):
        self.answers, self.asked, self.runs = list(answers), [], {}

    def post(self, broker, path, bearer, body=None, **_more):
        self.asked.append((path, body, bearer()))
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if answer is not None:
                return answer
        known = self.runs.get(body["start"])
        self.runs.setdefault(body["start"], body)
        if known is not None and known != body:
            return 409, {"error": "asked_differently"}
        return 200, {"schema": 1, "result": "same" if known else "begun"}


KEPT = "st-" + "c" * 32


class Settings(unittest.TestCase):
    def parse(self, text):
        return config.parse(fx.BUSINESS + text)

    def test_the_setting(self):
        self.assertEqual(fx.cfg().forge_runs, {}, "off for every repository until one is named")
        self.assertEqual(self.parse("forge_runs:\n  app: [work]\n  site: []\n").forge_runs, {"app": ("work",), "site": ()})

    def test_what_it_refuses(self):
        for text, why in (("forge_runs: [app]\n", "maps repository names"), ("forge_runs:\n  a/b: [work]\n", "expected `key: value`"),
                          ("forge_runs:\n  app: work\n", "lists some of"), ("forge_runs:\n  app: [work, work]\n", "lists some of"),
                          ("forge_runs:\n  app: [merge]\n", "lists some of"), ("forge_runs:\n  app: [work]\n  App: [work]\n", "once")):
            with self.subTest(text=text), self.assertRaises(config.ConfigError) as caught:
                self.parse(text)
            self.assertIn(why, str(caught.exception))
        with self.assertRaises(config.ConfigError) as caught:
            self.parse("forge_runs:\n  app: [work]\naccounts:\n  source: github-secrets\n")
        self.assertIn("accounts.source: broker", str(caught.exception))

    def test_a_repository_named_before_its_move_is_as_if_not_named(self):
        named = "forge_runs:\n  app: [work, review]\n  Site: [work]\n  else: [work]\n"
        entry = "  {}:\n    status: active\n    about: \"A repository of the tests.\"\n    visibility: private\n    healthy: [bugs-triaged]\n    release_by: none\n{}"
        lists = lambda app, site: "projects:\n" + entry.format("app", app) + entry.format("site", site)  # noqa: E731
        there, at_github = "    home: forge\n", "    home: github\n"

        def loaded(homes, more=named):
            with tempfile.TemporaryDirectory() as folder:
                for name, text in (("business.yml", fx.BUSINESS + more), ("projects.yml", homes)):
                    if text is not None:
                        with open(os.path.join(folder, name), "w", encoding="utf-8") as out:
                            out.write(text)
                return config.load(os.path.join(folder, "business.yml"))
        every = {"app": ("work", "review"), "Site": ("work",), "else": ("work",)}
        self.assertEqual(loaded(lists(there, there)).forge_runs, every)
        for homes in (lists(there, ""), lists(there, at_github)):
            self.assertEqual(loaded(homes).forge_runs, {"app": every["app"], "else": every["else"]}, "the one at GitHub, whatever its letters' case")
        self.assertEqual(loaded(lists("", ""), "forge_runs:\n  app: [work]\n"), loaded(lists("", ""), ""), "nothing at all is different")
        for unknown in (None, "projects: [app]\n", lists("    home: here\n", "")):
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                self.assertEqual(loaded(unknown).forge_runs, every, "no home is known: nothing may start at GitHub for it")
            self.assertEqual("projects.yml could not be read" in said.getvalue(), unknown is not None, "one that can't be read is said, a missing one is a small company's own")


class WhereARunGoes(unittest.TestCase):
    def place(self, runs, chains=(), files=THERE, here=False):
        return forgestarts.Place(cfg(runs), {"chains": None if chains is None else list(chains), "files": files}, here)

    def test_a_repository_not_named_stays_on_github(self):
        place = self.place({"app": ("work",)})
        self.assertEqual((place.forge("work", "site"), place.held("work", "site")), (False, ""))
        self.assertEqual((place.forge("schedule"), place.held("schedule")), (False, ""), "a job is the control repository's")

    def test_a_kind_not_listed_waits_and_a_listed_one_starts(self):
        place = self.place({"App": ("work",), "control": ()})
        self.assertEqual((place.forge("work", "app"), place.held("work", "app")), (True, ""))
        self.assertEqual(place.held("review", "app"), "reviews wait: not on the forge yet")
        self.assertEqual(self.place({"control": ()}, here=True).held("schedule"), "schedules wait: not on the forge yet")

    def test_a_job_stays_at_github_until_the_tick_moves(self):
        """The control repository's work and reviews move first (2026-12-22); its jobs must not stop for that. Listed before the tick
        moves, `schedule` changes nothing: GitHub's tick would start all of them on the forge, the ones held there too (2026-12-27)."""
        runs, listed = {"control": ("work", "review")}, {"control": ("work", "review", "schedule")}
        for named in (runs, listed):
            for chains, files in (((), THERE), (None, {})):
                place = self.place(named, chains, files)
                self.assertEqual((place.forge("schedule"), place.nowhere("schedule"), place.held("schedule")), (False, False, ""), named)
        self.assertTrue(self.place(runs, here=True).nowhere("schedule"))
        there = self.place(listed, here=True)
        self.assertEqual((there.forge("schedule"), there.nowhere("schedule"), there.held("schedule")), (True, False, ""))
        self.assertTrue(self.place({"control": ("work",)}).nowhere("review", "control"), "the other kinds wait as ever")

    def test_a_listed_kind_whose_file_is_not_there_waits_and_says_so(self):
        said = self.place({"app": ("review",)}, files={"review": False}).held("review", "app")
        self.assertEqual(said, "reviews wait: not on the forge yet, .forgejo/workflows/review.yml is not on its default branch")
        self.assertIn("could not say whether", self.place({"app": ("review",)}, files={"review": None}).held("review", "app"))

    def test_the_control_repositorys_work_waits_for_the_first_landing_there(self):
        """business.yml lists work and reviews at once: one click. The file that lets work start is an ordinary change, which one approval lands."""
        runs, opens = {"control": ("work", "review"), "app": ("work",)}, forgestarts.WORK_OPENS
        self.assertEqual((controlpaths.merge_guarded(opens), approvals.part_of_a_workflow(opens)), ("", False))
        for said, why in ((False, f"{opens} is not on its default branch"), (None, f"the lab could not say whether {opens} is there")):
            place = self.place(runs, files={**THERE, opens: said})
            self.assertEqual(place.held("work", "Control"), f"work waits: not on the forge yet, {why}")
            self.assertEqual((place.held("review", "control"), place.held("work", "app"), place.forge("work", "control")), ("", "", True))
            self.assertEqual(held.classify("queued", place.held("work", "control")), "queued-forge")
        self.assertIn("could not say", self.place(runs).held("work", "control"), "a tick that did not ask")
        self.assertEqual(self.place(runs, files={**THERE, opens: True}).held("work", "control"), "")

    def test_nothing_starts_there_while_the_lab_did_not_say_what_runs(self):
        self.assertIn("did not say", self.place({"app": ("work",)}, chains=None).held("work", "app"))

    def test_a_tick_on_the_forge_starts_nothing_at_github(self):
        self.assertEqual(self.place({}, here=True).held("work", "app"), "work waits: not on the forge yet")

    def test_the_wait_has_a_class_of_its_own_everywhere(self):
        self.assertEqual(held.classify("queued", self.place({"app": ()}).held("work", "app")), "queued-forge")
        self.assertIn(forgestarts.HELD, "not on the forge yet")
        for name in ("sessions/sessions.py", "sessions/questions.py", "scripts/agentlib/statetable.py"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
                self.assertIn('"queued-forge"', handle.read(), name)


class Names(unittest.TestCase):
    CASES = (
        ("work", {"repo": "app", "issue": "7", "subject": "", "mode": "new", "account": "2"}, "work app#7 new a2"),
        ("work", {"repo": "app", "issue": "0", "subject": "plane:ACME-12", "mode": "fix", "account": "0"}, "work app#0 plane:ACME-12 fix a0"),
        ("review", {"repo": "app", "pr": "12", "sha": SHA}, f"review app#12 {SHA}"),
        ("schedule", {"schedule": "morning", "trial": "", "events": "", "late": ""}, "schedule morning"),
        ("schedule", {"schedule": "morning", "trial": "a,b", "events": "[]", "late": "x"}, "schedule morning (trial) (event) (late)"),
    )

    def test_a_run_has_the_name_its_workflow_gives_it(self):
        for kind, words, name in self.CASES:
            self.assertEqual(forgestarts.run_name(kind, words), name)
            with open(os.path.join(ROOT, ".github", "workflows", starts.WORKFLOWS[kind]), encoding="utf-8") as handle:
                shape = re.search(r"(?m)^run-name: (.*)$", handle.read()).group(1)

            def said(found):
                inner = found.group(1).strip()
                if "&&" not in inner:
                    return words[inner.removeprefix("inputs.")]
                asked = re.match(r"inputs\.([a-z_]+)", inner).group(1)
                text = re.search(r"&& (?:format\('([^']*)', [^)]*\)|'([^']*)')", inner)
                return (text.group(1).replace("{0}", words[asked]) if text.group(1) else text.group(2)) if words[asked] else ""
            self.assertEqual(re.sub(r"\$\{\{(.*?)\}\}", said, shape), name, "the workflow's own run-name")


class ActStarts(ActorFixture, unittest.TestCase):
    """Act: the line first, the start second."""

    ACTIONS = {
        "review": {"type": "review", "repo": "app", "pr": 12, "sha": SHA, "runner": "acme-lab", "account": 1, "task_hash": "", "epoch": "0", "why": "green"},
        "schedule": {"type": "schedule", "id": "morning", "runner": "acme-lab", "account": 1, "timeout_minutes": 30, "why": "due"},
    }

    def setUp(self):
        super().setUp()
        self.broker, self.log = Broker(), []
        self.tokens = iter(f"token-{n}" for n in range(100))
        self.build(cfg())
        for patch in (mock.patch.dict(os.environ, {"AGENT_BROKER_URL": BROKER, "GITHUB_RUN_ID": str(TICK_RUN)}),
                      mock.patch.object(brokerclient, "identity_token", side_effect=lambda _broker: next(self.tokens)),
                      mock.patch.object(brokerclient, "post", lambda *a, **k: self.post(*a, **k))):
            patch.start()
            self.addCleanup(patch.stop)

    def build(self, settings, here=False):
        """`here`: the tick runs on the forge, as it must for a scheduled job to start there."""
        self.write, self.control = FakeGitHub(), FakeGitHub()
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge" if here else ""}):
            self.actor = act.Actor(settings, self.write, self.control, "main")

    def post(self, *a, **k):
        self.log.append(("asked", len(self.bodies())))
        return self.broker.post(*a, **k)

    def bodies(self):
        return [entry[3] for entry in self.control.log if entry[0] == "comment"]

    def comments(self, at=None):
        return [fx.comment(body, user=ACTIONS_BOT, at=at, id=99 + n) for n, body in enumerate(self.bodies())]

    def run_act(self, *actions):
        plan = {"actions": list(actions), "active_runs": {"work": []}}
        self.actor.run(plan)
        return plan["actions"]

    def action(self, kind):
        return self.work_action() if kind == "work" else dict(self.ACTIONS[kind])

    def test_the_line_is_written_before_the_broker_is_asked_and_github_starts_nothing(self):
        for kind in ("work", "review", "schedule"):
            with self.subTest(kind=kind):
                self.log, self.broker = [], Broker()
                self.build(cfg(), here=kind == "schedule")
                (action,) = self.run_act(self.action(kind))
                self.assertEqual(self.log, [("asked", 1)], "one ask, after the one line")
                self.assertEqual(self.control.did("dispatch"), [])
                (path, body, _token), = self.broker.asked
                self.assertEqual((path, body["schema"], body["kind"]), ("/v1/chain/start", 1, kind))
                self.assertEqual(set(body), {"schema", "start", "kind", "name", "words"})
                self.assertEqual(body["start"], ledgerdirect.direct_key(99), "the key of the line's comment")
                self.assertTrue(all(isinstance(value, str) for value in body["words"].values()))
                (record,) = starts.records(self.comments())
                self.assertEqual((record["workflow"], record["nonce"], record["inputs"]), (kind, body["words"]["nonce"], starts.inputs_digest(body["words"])),
                                 "the line is bound to these inputs, as one of GitHub's")
                self.assertEqual(action["dispatch"], {"state": "queued"})
                self.assertEqual(self.actor.failed, 0)

    def test_the_words_are_the_inputs_github_would_have_been_sent(self):
        for kind in ("work", "review", "schedule"):
            with self.subTest(kind=kind), mock.patch.object(starts, "new_nonce", return_value="a" * 32):
                self.broker = Broker()
                self.build(cfg({}))
                self.run_act(self.action(kind))
                (sent,) = self.control.did("dispatch")
                self.build(cfg(), here=kind == "schedule")
                self.run_act(self.action(kind))
                self.assertEqual(self.broker.asked[0][1]["words"], sent[3])

    def test_a_review_names_its_ticket_on_the_forge_alone(self):
        """The store writes the verdict's line from these words (sessions/verdicts.py): without the ticket the tick counted no review of a ghost's change."""
        for ticket, said in ((7, "7"), (0, None), (None, None)):
            with self.subTest(ticket=ticket):
                self.broker = Broker()
                self.build(cfg())
                self.run_act({**self.action("review"), "ticket": ticket})
                self.assertEqual(self.broker.asked[0][1]["words"].get("issue"), said, "a builder's change has none")
                (line,) = forgestarts.lines(self.comments())
                self.assertEqual(line["words"].get("issue"), said, "and a tick that asks again says the same")
        self.build(cfg({}))
        self.run_act({**self.action("review"), "ticket": 7})
        (sent,) = self.control.did("dispatch")
        self.assertNotIn("issue", sent[3], "review.yml has no such input: GitHub would refuse the start")

    def test_a_repository_not_named_is_dispatched_at_github_as_before(self):
        self.build(cfg({"other": ("work",)}))
        self.run_act(self.work_action())
        self.assertEqual((len(self.control.did("dispatch")), self.broker.asked), (1, []))
        self.assertNotIn("agent-forge-start", "".join(self.bodies()))

    def test_a_key_the_store_gave_is_the_key(self):
        with mock.patch.object(act.ledgerwrite, "append", return_value={"id": 9_000_000_000_000_001, "key": "st-" + "e" * 32}):
            self.run_act(self.work_action())
        self.assertEqual(self.broker.asked[0][1]["start"], "st-" + "e" * 32)

    def test_a_start_vector_asked_for_is_answered_once_the_lab_has_its_run(self):
        ask = "vra_" + "a" * 24
        for answer, said in ((None, 1), (OSError("cut"), 0), ((409, {"error": "not_there"}), 0)):
            with self.subTest(answer=answer):
                self.build(cfg())
                self.broker = Broker(answer) if answer else Broker()
                self.run_act(self.work_action(vector_ask=ask))
                self.assertEqual(len(self.actor.ask_outcomes), said, "no run is known: the ask stays open")

    def test_a_refusal_takes_the_start_back(self):
        for status, error in ((409, "not_there"), (403, "identity"), (404, "")):
            with self.subTest(status=status):
                self.build(cfg())
                self.broker = Broker((status, {"error": error}))
                (action,) = self.run_act(self.work_action())
                start, cancel = starts.records(self.comments())
                self.assertEqual((cancel["kind"], cancel["nonce"]), ("cancel", start["nonce"]))
                self.assertEqual(action["dispatch"]["state"], "failed")
                self.assertTrue(self.write.did("remove_label"), "the ticket is not left marked working")
                self.assertEqual(forgestarts.lines(self.comments()), [], "and nobody asks for it again")

    def test_no_answer_never_takes_the_start_back_and_stops_the_other_starts_there(self):
        for answer in (brokerclient.NoToken("nobody there"), OSError("cut"), (500, {}), (409, {"error": "asked_differently"})):
            with self.subTest(answer=answer):
                self.build(cfg({"app": ("work", "review")}))
                self.broker = Broker(answer)
                work, review, schedule = self.run_act(self.work_action(), self.action("review"), self.action("schedule"))
                self.assertEqual([r["kind"] for r in starts.records(self.comments())], ["start", "start"], "no cancel line; the second start is GitHub's")
                self.assertEqual((work["dispatch"]["state"], len(self.broker.asked)), ("queued", 1), "asked once for this tick")
                self.assertIn("next tick asks again", work["dispatch"]["why"])
                self.assertEqual(review["dispatch"]["state"], "not_started")
                self.assertEqual(schedule["dispatch"]["state"], "queued", "GitHub's are as ever")
                self.assertEqual(self.actor.failed, 0, "not a failed tick")
                self.assertEqual(len(forgestarts.lines(self.comments())), 1)

    def test_an_owners_run_it_again_stays_open_when_its_job_was_not_asked_for(self):
        choice = {"type": "choice", "kind": "run_again", "repo": "agents", "issue": 0, "choice_id": "cho_" + "a" * 26, "target": "evening", "line": "Started.", "why": "chosen"}
        self.build(cfg({"app": ("work",), "control": ("schedule",)}), here=True)
        self.broker = Broker(brokerclient.NoToken("cut"))
        with mock.patch.object(act.Actor, "choice") as written:
            self.run_act(self.work_action(), choice, {**self.action("schedule"), "id": "evening"})
            self.assertEqual((written.call_count, len(self.broker.asked)), (0, 1))
            # Two jobs: the first one's own silence keeps the second one's choice open, not its own (its line is asked for again).
            self.build(cfg({"control": ("schedule",)}), here=True)
            self.broker = Broker(brokerclient.NoToken("cut"))
            other = {**self.action("schedule"), "id": "morning"}
            self.run_act(choice, {**choice, "target": "morning"}, {**self.action("schedule"), "id": "evening"}, other)
            self.assertEqual([call.args[0]["target"] for call in written.call_args_list], ["evening"])
            written.reset_mock()
            self.build(cfg({"app": ("work",)}))
            self.run_act(self.work_action(), choice, {**self.action("schedule"), "id": "evening"})
            self.assertEqual(written.call_count, 1, "a job of GitHub's is started, so its choice is written down")

    def test_a_choice_is_written_right_before_its_own_job(self):
        order = []
        self.build(cfg({"control": ("schedule",)}), here=True)
        jobs = [{"type": "choice", "kind": "run_again", "target": "one"}, {"type": "schedule", "id": "one"}, {"type": "choice", "kind": "run_again", "target": "two"}, {"type": "schedule", "id": "two"}]
        with mock.patch.object(act.Actor, "choice", side_effect=lambda a: order.append(("choice", a["target"]))), \
                mock.patch.object(act.Actor, "schedule", side_effect=lambda a: order.append(("job", a["id"]))):
            self.run_act(*[dict(job) for job in jobs])
            self.assertEqual(order, [("choice", "one"), ("job", "one"), ("choice", "two"), ("job", "two")])
            order.clear()
            self.build(cfg({"app": ("work",)}))
            self.run_act(*[dict(job) for job in jobs])
            self.assertEqual([what for what, _ in order], ["choice", "choice", "job", "job"], "GitHub's as ever")

    def test_a_kind_its_repository_does_not_list_starts_nowhere(self):
        """Whatever the plan says: no line, and nothing at GitHub."""
        self.build(cfg({"app": ("review",)}))
        (action,) = self.run_act(self.action("work"))
        self.assertEqual((self.control.did("dispatch"), self.bodies(), self.broker.asked, action["dispatch"]["state"]), ([], [], [], "failed"))

    def test_a_choice_waits_with_its_job_for_the_allowance(self):
        jobs = [{"type": "choice", "kind": "run_again", "target": "one"}, {"type": "schedule", "id": "one"}, {"type": "choice", "kind": "run_again", "target": "two"}, {"type": "schedule", "id": "two"}]
        self.build(cfg({"control": ("schedule",)}), here=True)
        did, room = [], ["", "nearly gone"]
        with mock.patch.object(act.Actor, "choice", side_effect=lambda a: did.append(("choice", a["target"]))), \
                mock.patch.object(act.Actor, "schedule", side_effect=lambda a: did.append(("job", a["id"]))), \
                mock.patch.object(act.Actor, "allowance_kept", side_effect=lambda *a: room.pop(0) if room else "nearly gone"):
            self.run_act(*jobs)
        self.assertEqual(did, [("choice", "one"), ("job", "one")])

    def test_a_choice_that_could_not_be_written_starts_nothing(self):
        self.build(cfg({"control": ("schedule",)}), here=True)
        did = []
        with mock.patch.object(act.Actor, "choice", side_effect=GitHubError(502, "POST", "/", "no")), mock.patch.object(act.Actor, "schedule", side_effect=lambda a: did.append(a["id"])):
            self.run_act({"type": "choice", "kind": "run_again", "target": "one"}, {"type": "schedule", "id": "one"}, {"type": "schedule", "id": "two"})
        self.assertEqual(did, ["two"])

    def test_a_call_whose_wrap_up_was_not_started_is_not_told_as_started(self):
        """Nor one whose start nobody answered for: told as started, a call whose run never came would never be wrapped up."""
        for answers, told in (([(409, {"error": "not_there"})], ["waiting", "started"]), ([brokerclient.NoToken("cut")], ["waiting", "waiting"]), ([(200, {"result": "begun"})] * 2, ["started", "started"])):
            self.build(cfg({"control": ("schedule",)}), here=True)
            self.broker = Broker(*answers)
            plan = {"actions": [{**self.action("schedule"), "id": name, "call_records": [name]} for name in ("one", "two")],
                    "meet_results": [{"record": name, "outcome": "started"} for name in ("one", "two")]}
            self.actor.run(plan)
            self.assertEqual([r["outcome"] for r in plan["meet_results"]], told, answers)

    def test_a_lab_tickets_run_says_so_on_the_forge_only(self):
        for runs, sent in ((None, "yes"), ({}, None)):
            with self.subTest(runs=runs):
                self.build(cfg(runs))
                self.broker = Broker()
                self.run_act({**self.work_action(), "lab_read": True})
                words = self.broker.asked[0][1]["words"] if runs is None else self.control.did("dispatch")[0][3]
                self.assertEqual(words.get("lab"), sent)
        self.build(cfg())
        self.run_act({**self.work_action(), "lab_read": True})
        (line,) = forgestarts.lines(self.comments())
        self.assertEqual(line["words"]["lab"], "yes", "its line fits, and asks for the same run again")
        self.build(cfg())
        self.run_act(self.work_action())
        self.assertNotIn("lab", forgestarts.lines(self.comments())[0]["words"])

    def test_a_start_says_its_machine_on_the_forge_only(self):
        for runs, sent in ((None, "arm64"), ({}, None)):
            with self.subTest(runs=runs):
                self.build(cfg(runs))
                self.broker = Broker()
                self.run_act({**self.work_action(), "machine": "arm64"})
                words = self.broker.asked[0][1]["words"] if runs is None else self.control.did("dispatch")[0][3]
                self.assertEqual(words.get("machine"), sent)
        self.build(cfg())
        self.run_act({**self.work_action(), "machine": "arm64"})
        (line,) = forgestarts.lines(self.comments())
        self.assertEqual(forgestarts.machine_of(line), "arm64", "its line fits, and asks for the same run again")
        for action in (self.work_action(), {**self.work_action(), "machine": "riscv"}):
            self.build(cfg())
            self.run_act(action)
            self.assertNotIn("machine", forgestarts.lines(self.comments())[0]["words"])

    def test_all_that_comes_before_the_run_comes_before_its_line(self):
        """The line alone can start the run: a tick that died after it must have left nothing undone."""
        order = []
        with mock.patch.object(act.Actor, "ledger_start", autospec=True, side_effect=lambda *a, **k: order.append("line") or {"id": 5}), \
                mock.patch.object(self.write, "close_pull", side_effect=lambda *a: order.append("closed")), \
                mock.patch.object(self.write, "add_labels", side_effect=lambda *a: order.append("marked")):
            self.run_act({**self.work_action(), "restart": {"pr": 9}})
        self.assertEqual(order, ["marked", "line", "closed"], "a restart's old pull request last: closed without its line, nobody would know a restart was meant")
        self.build(cfg())
        with mock.patch.object(act.Actor, "ledger_start", side_effect=GitHubError(503, "POST", "x", "down")):
            self.run_act(self.work_action())
        self.assertEqual((self.broker.asked[1:], len(self.write.did("add_labels"))), ([], 1))
        self.assertIn("agent-working", str(self.write.did("remove_label")), "no line, so the mark comes off again")

    def test_asked_again_it_is_the_same_request_and_one_run(self):
        self.broker = Broker()
        lost = self.broker.post

        def arrives_but_no_answer(*a, **k):
            lost(*a, **k)
            raise brokerclient.NoToken("cut")
        with mock.patch.object(self.broker, "post", arrives_but_no_answer):
            self.run_act(self.work_action())
        (line,) = forgestarts.lines(self.comments())
        self.run_again = act.Actor(cfg(), self.write, self.control, "main")
        plan = {"actions": [{"type": "forge_start", "start": line["start"], "kind": "work", "words": line["words"], "repo": "app", "name": line["name"], "why": "again"}]}
        self.run_again.run(plan)
        self.assertEqual(self.write.log[-1], ("add_labels", "app", 7, ("agent-working",)) if isinstance(self.write.log[-1][-1], tuple) else ("add_labels", "app", 7, ["agent-working"]), "marked again: its line may have been written though the write looked failed")
        self.assertEqual(self.broker.asked[0][1], self.broker.asked[1][1])
        self.assertEqual(len(self.broker.runs), 1)
        self.assertNotEqual(self.broker.asked[0][2], self.broker.asked[1][2], "an identity token each: one counts once")

    def test_asked_again_and_refused_its_line_stays(self):
        """The first call may have started it, whatever the lab takes now."""
        self.broker = Broker(brokerclient.NoToken("cut"), (409, {"error": "not_there"}))
        self.run_act(self.work_action())
        (line,) = forgestarts.lines(self.comments())
        again = act.Actor(cfg(), self.write, self.control, "main")
        again.run({"actions": [{"type": "forge_start", **{k: line[k] for k in ("start", "kind", "words", "name")}, "repo": "app", "why": "again"}]})
        self.assertEqual([r["kind"] for r in starts.records(self.comments())], ["start"])
        self.assertIn("refused", again.results[-1][2])
        self.assertEqual((again.failed, self.write.did("remove_label")[1:]), (0, []))

    def test_a_start_no_longer_listed_is_not_asked_for_again(self):
        self.build(cfg({"app": ("review",)}))
        self.run_act({"type": "forge_start", "kind": "work", "start": "st-" + "1" * 32, "words": Lines.WORDS, "repo": "app", "name": "work app#7 new a2", "why": "again"})
        self.assertEqual((self.broker.asked, self.bodies(), self.actor.failed), ([], [], 0))

    def test_what_stands_in_front_of_the_broker_does_not_refuse_for_it(self):
        for status in (408, 429):
            self.build(cfg())
            with mock.patch.object(brokerclient, "post", lambda _broker, _path, bearer, _body, **_more: (bearer(), (status, {}))[1]):
                self.run_act(self.work_action())
            self.assertEqual([r["kind"] for r in starts.records(self.comments())], ["start"], status)

    def test_a_start_that_never_ran_is_taken_back_and_said(self):
        lost = {"type": "forge_lost", "start": "st-" + "1" * 32, "repo": "app", "why": "never"}
        cases = (
            ("work", Lines.WORDS, 7), ("work", {**Lines.WORDS, "mode": "fix", "pr": "12"}, 12), ("work", {**Lines.WORDS, "issue": "0", "subject": "plane:ACME-7"}, 0),
            ("review", {"repo": "app", "pr": "12", "sha": SHA, "nonce": "b" * 32}, 0),
            ("schedule", {"schedule": "morning", "account": "1", "nonce": "b" * 32, "events": ""}, 0))
        for kind, words, told in cases:
            with self.subTest(kind=kind, words=words):
                self.build(cfg())
                self.run_act({**lost, "kind": kind, "words": words, "name": forgestarts.run_name(kind, words)})
                (record,) = starts.records(self.comments())
                self.assertEqual((record["workflow"], record["kind"], record["nonce"]), (kind, "cancel", "b" * 32))
                self.assertEqual([c[1:] for c in self.write.did("remove_label")], [("app", told, "agent-working")] if told else [])
                self.assertEqual([c[2:] for c in self.write.did("comment")], [(told, forgestarts.NEVER_RAN)] if told else [])
                self.assertEqual((self.broker.asked, self.actor.failed), ([], 0))

    def test_what_a_job_was_started_on_waits_again(self):
        self.build(cfg())
        words = {"schedule": "morning", "account": "1", "nonce": "b" * 32, "events": "[]"}
        self.run_act({"type": "forge_lost", "start": "st-" + "1" * 32, "repo": "control", "why": "never", "kind": "schedule", "words": words, "name": "schedule morning", "event_nonce": "c" * 16})
        event, line = self.bodies()
        self.assertIn("agent-schedule-event-cancel job=morning", event)
        self.assertIn("nonce=" + "c" * 16, event)
        self.assertIn("kind=cancel", line, "last: until it is there, the next tick does all of it again")

    def test_its_events_wait_again_in_the_store_too_once_the_events_are_kept_there(self):
        """Written as a comment of its own, that line would be lost: no reader takes a comment of a ledger the store holds."""
        self.build(dataclasses.replace(cfg(), ledger_sources={"schedule_events": "store"}))
        words = {"schedule": "morning", "account": "1", "nonce": "b" * 32, "events": "[]"}
        kept, known = [], {"source": "store", "from": "2026-12-01T00:00:00Z"}
        with mock.patch.dict(ledgerwrite._KNOWN, {"schedule_events": known}, clear=True), \
                mock.patch.object(ledgerwrite, "_keep", lambda ledger, key, line, interval, left: kept.append((ledger, line, interval["source"])) or {"id": 1}):
            self.run_act({"type": "forge_lost", "start": "st-" + "1" * 32, "repo": "control", "why": "never", "kind": "schedule", "words": words, "name": "schedule morning", "event_nonce": "c" * 16})
        ((ledger, line, source),) = kept
        self.assertEqual((ledger, source, self.actor.failed), ("schedule_events", "store", 0))
        self.assertIn("agent-schedule-event-cancel job=morning", line)
        self.assertEqual(["event-cancel" in body for body in self.bodies()], [False], "on GitHub the start's own line alone")

    def test_one_function_asks_for_the_jobs_identity_token(self):
        """A ledger line and a start on the lab's forge are both asked for with this job's token, each for the broker named and each a new one."""
        asked = []
        with mock.patch.object(brokerclient, "identity_token", lambda broker: asked.append(broker) or f"token {len(asked)}"):
            self.assertEqual([act.this_job("http://b.test"), act.this_job("http://b.test")], ["token 1", "token 2"])
            with mock.patch.object(act, "this_job", side_effect=lambda broker: f"one way {broker}") as way:
                self.run_act(self.work_action())
        self.assertEqual((way.call_count, asked), (1, ["http://b.test"] * 2), "a start on the forge asks nowhere else")

    def test_a_job_of_a_control_repository_that_moved_its_work_starts_at_github(self):
        for kinds in (("work", "review"), ("work", "review", "schedule")):
            self.build(cfg({"control": kinds}))
            self.run_act(self.action("schedule"))
            (record,) = starts.records(self.comments())
            self.assertEqual((record["kind"], record["workflow"], forgestarts.lines(self.comments())), ("start", "schedule", []), "one line, and not the forge's")
            self.assertEqual((self.broker.asked, len(self.control.did("dispatch")), self.actor.failed), ([], 1, 0))
            self.assertIn("at GitHub, for this tick runs there (`forge_runs` names control)", self.actor.results[-1][2])

    def test_a_job_on_trial_starts_on_the_forge_and_the_others_at_github(self):
        """forge-trials.yml (tests/test_forge_trials.py has the planner's half)."""
        trying = dataclasses.replace(cfg({"control": ("schedule",)}), forge_trials=("morning",))
        self.build(trying)
        self.run_act(self.action("schedule"), {**self.action("schedule"), "id": "evening"}, {**self.action("schedule"), "trial": "abc"})
        self.assertEqual([line["name"] for line in forgestarts.lines(self.comments())], ["schedule morning"])
        self.assertEqual((len(self.broker.asked), len(self.control.did("dispatch")), self.actor.failed), (1, 2, 0), "a model trial of it is GitHub's")
        order = []
        jobs = [{"type": "choice", "kind": "run_again", "target": name} for name in ("evening", "morning")] + [{"type": "schedule", "id": name} for name in ("evening", "morning")]
        self.build(trying)
        with mock.patch.object(act.Actor, "choice", side_effect=lambda a: order.append(("choice", a["target"]))), \
                mock.patch.object(act.Actor, "schedule", side_effect=lambda a: order.append(("job", a["id"]))):
            self.run_act(*jobs)
        self.assertEqual(order, [("choice", "evening"), ("job", "evening"), ("choice", "morning"), ("job", "morning")])

    def test_a_job_whose_line_could_not_be_written_waits_with_its_events(self):
        """The event line comes first: without its cancel, those events would never start anything."""
        for forge in (True, False):
            for cancel_fails in (False, True):
                with self.subTest(forge=forge, cancel_fails=cancel_fails):
                    self.setUp()
                    self.build(cfg({"control": ("schedule",)} if forge else {}), here=forge)
                    write, calls = act.Actor.ledger_start, []

                    def fails(this, *a, **more):
                        calls.append(bool(more.get("cancel")))
                        if cancel_fails or not more.get("cancel"):
                            raise GitHubError(503, "POST", "x", "down")
                        return write(this, *a, **more)
                    with mock.patch.object(act.Actor, "ledger_start", fails):
                        self.run_act({**self.ACTIONS["schedule"], "event_entry": {"first": False, "seen": {}}, "events": "[]"})
                    self.assertEqual((calls, self.broker.asked, self.actor.failed), ([False, True] if forge else [False], [], 1))
                    said = [body for body in self.bodies() if "agent-schedule-event" in body]
                    self.assertEqual(["event-cancel" in body for body in said], [False, True] if forge and not cancel_fails else [False], "at GitHub as it was; and never while the line may stand")

    def test_a_start_whose_label_did_not_come_off_is_not_taken_back_yet(self):
        self.build(cfg())
        with mock.patch.object(type(self.write), "remove_label", side_effect=GitHubError(502, "DELETE", "/", "no"), create=True):
            self.run_act({"type": "forge_lost", "start": "st-" + "1" * 32, "repo": "app", "why": "never", "kind": "work", "words": Lines.WORDS, "name": "work app#7 new a2"})
        self.assertEqual((self.bodies(), self.actor.failed), ([], 1))

    def test_a_refusal_after_a_try_without_an_answer_is_not_one(self):
        def twice(_broker, _path, bearer, _body, **_more):
            bearer(), bearer()
            return 409, {"error": "not_there"}
        with mock.patch.object(brokerclient, "post", twice):
            self.run_act(self.work_action())
        self.assertEqual([r["kind"] for r in starts.records(self.comments())], ["start"])

    def test_kept_work_is_let_go_once_and_a_silent_broker_fails_nothing(self):
        for answer, said in (((200, {"schema": 1, "gone": [KEPT]}), "1 let go"), ((404, {}), "no answer (the account broker answered 404)"), (OSError("cut"), "no answer (cut)")):
            self.broker = Broker(answer)
            self.build(cfg())
            self.run_act({"type": "forge_letgo", "starts": [KEPT], "repo": "control", "why": "closed"})
            self.assertEqual([(path, body) for path, body, _token in self.broker.asked], [("/v1/chain/kept", {"schema": 1, "letgo": [KEPT]})])
            self.assertIn(said, str(self.actor.results[-1]))


class Lines(unittest.TestCase):
    """A line is asked again only when it proves itself."""

    WORDS = {"repo": "app", "issue": "7", "subject": "", "mode": "new", "pr": "", "account": "2", "epoch": EPOCH, "task_hash": TASK, "nonce": "b" * 32}

    def line(self, words=None, inputs=None, row=None, **more):
        words = self.WORDS if words is None else words
        marker = markers.run_marker("start", "app", 7, EPOCH, "new", 2, TASK, run=TICK_RUN)
        text = starts.stamped(marker, "work", "b" * 32, words if inputs is None else inputs, (forgestarts.row("work", words) if row is None else row) + "\nnote")
        return fx.comment(text, **{"user": ACTIONS_BOT, "at": fx.ago(minutes=5), "id": 4242, **more})

    def test_a_whole_line(self):
        (found,) = forgestarts.lines([self.line()])
        self.assertEqual((found["start"], found["kind"], found["name"], found["words"], found["run"]),
                         (ledgerdirect.direct_key(4242), "work", "work app#7 new a2", self.WORDS, TICK_RUN))

    def test_the_stores_own_line_gives_its_key(self):
        body = self.line()["body"]
        (read,) = ledgerstore.as_comments([{"key": "st-" + "c" * 32, "comment_id": 5_000_000_000_000, "body": body, "author": ACTIONS_BOT, "at": fx.ago(minutes=5)}])
        self.assertEqual(forgestarts.lines([read])[0]["start"], "st-" + "c" * 32)

    def test_a_line_that_does_not_fit_starts_nothing(self):
        other = {**self.WORDS, "account": "3"}
        for name, comment in {
            "someone else's": self.line(user="mallory"),
            "other words than its digest": self.line(other, inputs=self.WORDS),
            "another nonce": self.line({**self.WORDS, "nonce": "c" * 32}),
            "other fields than its first row": self.line(other),
            "no third row": self.line(row="only words"),
            "not a request": self.line(row="<!-- agent-forge-start e30 -->"),
        }.items():
            with self.subTest(name):
                self.assertEqual(forgestarts.lines([comment]), [])

    def test_a_line_whose_run_nobody_could_recognise_is_no_start(self):
        for more in ({"mode": "sideways"}, {"subject": "plane:ACME-12"}, {"subject": "x"}):
            self.assertEqual(forgestarts.lines([self.line({**self.WORDS, **more})]), [], more)

    def test_a_model_trials_line_is_one(self):
        words = {"schedule": "morning", "account": "1", "trial": "a,b", "nonce": "b" * 32}
        text = starts.stamped(starts.schedule_start_marker("morning", 1, TICK_RUN), "schedule", words["nonce"], words, forgestarts.row("schedule", words) + "\nnote")
        (line,) = forgestarts.lines([fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=5), id=4242)])
        self.assertEqual(line["name"], "schedule morning (trial)")

    def test_a_line_whose_pull_request_is_no_number_is_no_start(self):
        words = {**self.WORDS, "mode": "fix", "pr": "twelve"}
        text = starts.stamped(markers.run_marker("start", "app", 7, EPOCH, "fix", 2, TASK, run=TICK_RUN), "work", words["nonce"], words, forgestarts.row("work", words) + "\nnote")
        self.assertEqual(forgestarts.lines([fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=5), id=4242)]), [])
        words["pr"] = "12"
        text = starts.stamped(markers.run_marker("start", "app", 7, EPOCH, "fix", 2, TASK, run=TICK_RUN), "work", words["nonce"], words, forgestarts.row("work", words) + "\nnote")
        self.assertEqual(len(forgestarts.lines([fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=5), id=4242)])), 1)

    def test_a_second_line_with_its_nonce_ends_it_when_a_trusted_run_wrote_that(self):
        """Two lines are two keys at the broker: asked for both, there would be two runs."""
        cancel = starts.stamped(markers.run_marker("cancel", "app", 7, EPOCH, "new", 2, run=99), "work", "b" * 32, None, "not started", cancel=True)
        for second in (self.line(id=4243), fx.comment(cancel, user=ACTIONS_BOT, at=fx.ago(minutes=4), id=4244)):
            self.assertEqual(forgestarts.lines([self.line(), second]), [])
        stranger = fx.comment(cancel, user=ACTIONS_BOT, at=fx.ago(minutes=4), id=4244)
        self.assertEqual(len(forgestarts.lines([self.line(), stranger], lambda record: record["run"] == TICK_RUN)), 1)

    def test_the_readers_of_today_read_the_line_as_before(self):
        (line,) = markers.run_entries([self.line()], ACTIONS_BOT)
        self.assertEqual((line["kind"], line["repo"], line["issue"], line["account"], line["run"]), ("start", "app", 7, 2, TICK_RUN))

    def test_nothing_in_the_row_reads_as_a_field(self):
        row = forgestarts.row("work", {**self.WORDS, "reason": "run=5 posted=1 -->"})
        self.assertNotIn("=", row)
        self.assertEqual(row.count("-->"), 1)

    def test_more_than_the_broker_takes_is_never_written(self):
        with self.assertRaises(ValueError):
            forgestarts.row("work", {**self.WORDS, "reason": "x" * forgestarts.MAX_WORDS})


class PlansThem(unittest.TestCase):
    """The plan: held kinds start nothing, and the forge's runs are runs."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.checks[("app", TIP)] = [fx.check()]

        self.gh.items["app"] = [fx.issue(7, ["agent-ready"])]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=5))]

    def plan(self, runs=None, chains=(), files=THERE, here=False, schedule_list=(), shells=(), **limits):
        settings = cfg(runs)
        settings = dataclasses.replace(settings, limits={**settings.limits, **limits}, shell_sets=shells or settings.shell_sets)
        place = forgestarts.Place(settings, {"chains": None if chains is None else list(chains), "files": files}, here)
        return planner.build_plan(settings, self.gh, NOW, 2, schedule_list, forge=place)

    @staticmethod
    def of(p, *types):
        return [a for a in p["actions"] if a["type"] in types]

    def waits(self, p, number=7):
        return [w["why"] for w in p["waiting"] if w["number"] == number]

    def a_line(self, at=None, run=TICK_RUN, **more):
        words = {**Lines.WORDS, **more}
        marker = markers.run_marker("start", "app", 7, words["epoch"], "new", 2, TASK, run=run)
        text = starts.stamped(marker, "work", words["nonce"], words, forgestarts.row("work", words) + "\nnote")
        return fx.comment(text, user=ACTIONS_BOT, at=at or fx.ago(minutes=5), id=4242)

    def pull(self):
        self.gh.items["app"] = [fx.issue(7, ["agent-ready"]), fx.pr_item(12)]
        self.gh.pulls[("app", 12)] = fx.pull(12, 7)
        self.gh.checks[("app", SHA)] = [fx.check()]

    def test_a_listed_kind_starts_as_ever(self):
        (work,) = self.of(self.plan(), "work")
        self.assertEqual((work["repo"], work["issue"]), ("app", 7))

    def test_a_kind_that_waits_has_no_action_and_is_said_once(self):
        p = self.plan({"app": ()})
        self.assertEqual(self.of(p, "work"), [])
        self.assertEqual(self.waits(p), ["work waits: not on the forge yet"])
        self.assertEqual(p["ready_held"]["held"], {"queued-forge": 1})
        for line in (p["ready_held"]["line"], dispatchstatus.ready(p)["line"]):
            self.assertEqual(line.count("Work waits: not on the forge yet (app)."), 1, line)

    def test_reviews_wait_while_work_starts(self):
        self.pull()
        p = self.plan({"app": ("work",)})
        self.assertEqual(self.of(p, "review", "stuck"), [])
        self.assertEqual(self.waits(p, 12), ["reviews wait: not on the forge yet"])
        self.assertEqual(p["ready_held"]["forge"], "Reviews wait: not on the forge yet (app).")
        self.assertEqual([a["pr"] for a in self.of(self.plan({"app": ("work", "review")}), "review")], [12])

    def test_schedules_wait_and_say_so(self):
        job = schedules.parse("morning", "---\nname: Morning\nwhen: weekdays 10:00\ntools: [github-read]\n---\nSay what happened in the last day.\n")
        p = self.plan({"control": ("work",)}, here=True, schedule_list=[job])
        self.assertEqual((self.of(p, "schedule"), p["schedules"][0]["why"]), ([], "schedules wait: not on the forge yet"))
        for chains, files in (((), THERE), (None, {})):
            p = self.plan({"control": ("work", "review")}, chains, files, schedule_list=[job])
            self.assertEqual((len(self.of(p, "schedule")), p["ready_held"].get("forge")), (1, None), "with the tick at GitHub its jobs stay there")
        self.assertEqual(len(self.of(self.plan({"control": ("schedule",)}, schedule_list=[job]), "schedule")), 1)

    def test_a_schedule_that_ran_on_the_forge_does_not_run_again(self):
        job = schedules.parse("morning", "---\nname: Morning\nwhen: weekdays 10:00\ntools: [github-read]\n---\nSay what happened in the last day.\n")
        going = chain("st-" + "1" * 32, "schedule morning", at=fx.ago(minutes=5))
        p = self.plan({"control": ("schedule",)}, chains=[going], schedule_list=[job])
        self.assertEqual((self.of(p, "schedule"), p["active_runs"]["schedule"]), ([], ["morning"]))
        failed = chain("st-" + "1" * 32, "schedule morning", "failed", at=fx.ago(minutes=5), over=fx.ago(minutes=2))
        p = self.plan({"control": ("schedule",)}, chains=[failed], schedule_list=[job])
        self.assertEqual(self.of(p, "schedule"), [], "a failed try waits its half hour, as on GitHub")

    def test_a_digest_of_an_events_run_there_is_not_the_days(self):
        """By the forge's run numbers, one a step; and a digest that names no run is the day's, as ever."""
        job = schedules.parse("morning", "---\nname: Morning\nwhen: weekdays 10:00\ntools: [github-read]\n---\nSay what happened in the last day.\n")
        event = {**chain("st-" + "1" * 32, "schedule morning (event)", "over", at=fx.ago(minutes=9), over=fx.ago(minutes=3)), "runs": [86, 88]}
        for link, due in (("[Run](https://git/acme/control/actions/runs/88)", 1), ("[Run](https://git/acme/control/actions/runs/70)", 0), ("no link", 0)):
            digest = dict(fx.issue(50, ["digest", "schedule:morning"], user=ACTIONS_BOT, title="Morning"), body=link, created_at=fx.ago(minutes=3))
            self.gh.control_issues = [digest]
            p = self.plan({"control": ("schedule",)}, chains=[event], schedule_list=[job])
            self.assertEqual(len(self.of(p, "schedule")), due, (link, p["schedules"]))

    def test_an_open_run_there_is_a_run_in_progress(self):
        self.gh.run_ledger(self.a_line())
        p = self.plan(chains=[chain(ledgerdirect.direct_key(4242), "work app#7 new a2")])
        self.assertEqual((p["active_runs"]["work"], self.of(p, "work", "forge_start")), (["app#7"], []))
        self.assertIn("Work slots: 1 of", p["ready_held"]["line"])
        self.assertEqual(self.waits(p), ["an agent run is in progress on the lab's forge"])

    def test_a_run_that_waits_for_a_free_place_says_since_when(self):
        self.pull()
        self.gh.run_ledger(self.a_line())
        work, review = chain(ledgerdirect.direct_key(4242), "work app#7 new a2"), chain("st-" + "2" * 32, f"review app#12 {SHA}")
        going, long = "an agent run is in progress on the lab's forge", f": it waits for a free place since {NOW.astimezone(cfg().tz) - timedelta(minutes=15):%Y-%m-%d %H:%M}"
        for since, said in ((fx.ago(minutes=15), "an agent run is in progress" + long), (fx.ago(minutes=3), going), (None, going), ("soon", going), (7, going), ("0001-01-01T00:00:00Z", going)):
            p = self.plan(chains=[{**work, "waiting_since": since}])
            self.assertEqual((self.waits(p), p["active_runs"]["work"], self.of(p, "work", "forge_start")), ([said], ["app#7"], []), since)
        self.gh.run_ledger()
        self.assertEqual(self.waits(self.plan(chains=[{**review, "waiting_since": fx.ago(minutes=15)}]), 12), ["a review is in progress" + long])
        for kind in ("working", "review"):
            self.assertEqual(feed.waiting_words(kind, "it goes" + long), ("waiting", "Waiting \u00b7 it goes" + long))
            self.assertEqual(feed.waiting_words(kind, "it goes" + forgestarts.THERE), ("working", "In progress"))

    def test_the_feed_shows_such_a_run_once_and_in_its_place(self):
        self.pull()
        work, review = chain(ledgerdirect.direct_key(4242), "work app#7 new a2"), chain("st-" + "2" * 32, f"review app#12 {SHA}")
        for run, stage, on in ((work, "agent", ("issue", 7)), (review, "review", ("pr", 12))):
            self.gh.run_ledger(*([self.a_line()] if stage == "agent" else []))
            if stage == "review":
                self.gh.items["app"][0]["labels"] = []        # its work is done: the start label is off
            for since in (None, fx.ago(minutes=15)):
                with self.subTest(stage=stage, since=since):
                    place = forgestarts.Place(cfg(), {"chains": [{**run, "waiting_since": since}], "files": THERE})
                    p = planner.build_plan(cfg(), self.gh, NOW, 2, (), forge=place, facts=feed.collect)
                    f = feed.build(cfg(), self.gh, p, [], NOW, True, TICK_RUN)
                    going, waits = ([e for e in f[k] if e[on[0]] == on[1]] for k in ("working", "waiting"))
                    self.assertEqual(([e["stage"] for e in going], [e["kind"] for e in waits]), ([stage], []) if since is None else ([], ["dispatch"]))
                    if since:
                        self.assertIn(f"{NOW.astimezone(cfg().tz) - timedelta(minutes=15):%Y-%m-%d %H:%M}", waits[0]["phrase"])

    def test_a_builders_review_there_says_so_too(self):
        settings = dataclasses.replace(test_builder_prs.cfg(), forge_runs=ALL)
        self.gh.checks[("app", SHA)] = [fx.check()]
        self.gh.add_pull("app", 14, 0, labels=("builder-review",), user=test_builder_prs.BUILDER, ref="builder/feature")
        for since, said in ((None, forgestarts.THERE), (fx.ago(minutes=15), forgestarts.NO_PLACE)):
            run = {**chain("st-" + "4" * 32, f"review app#14 {SHA}"), "waiting_since": since}
            p = planner.build_plan(settings, self.gh, NOW, 2, (), forge=forgestarts.Place(settings, {"chains": [run], "files": THERE}))
            self.assertIn("a review is in progress" + said, self.waits(p, 14)[0])

    def test_a_wrap_up_whose_start_never_ran_is_started_again(self):
        job = schedules.parse("wrap", "---\nname: Wrap\nwhen: daily 23:30\nkind: wrapup\ntools: [meeting-read]\nfile_to: tracker\nmay_file: 5\n---\nWrap up the latest call: everything said in it, overlooking nothing.\n")
        words = {"schedule": "wrap", "account": "1", "events": '[{"kind":"call","ref":"since 2026-11-26"}]', "nonce": "d" * 32}
        call = [{"record": "rec-1", "account": "default", "date": "2026-11-26", "parts": ["notes"]}]
        for minutes, does in ((20, ["forge_start"]), (140, ["forge_lost", "schedule"])):
            text = starts.stamped(starts.schedule_start_marker("wrap", 1, TICK_RUN), "schedule", words["nonce"], words, forgestarts.row("schedule", words) + "\nnote")
            self.gh.run_ledger(fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=minutes), id=4242))
            settings = cfg({"control": ("schedule",)})
            p = planner.build_plan(settings, self.gh, NOW, 2, [job], forge=forgestarts.Place(settings, {"chains": [], "files": THERE}, here=True), meet_calls=call)
            self.assertEqual([a["type"] for a in self.of(p, "forge_start", "forge_lost", "schedule")], does)
            self.assertEqual([r["outcome"] for r in p["meet_results"]], ["started"] if "schedule" in does else [], "not told while its first start may still run")

    def test_a_lab_ticket_waits_until_the_forge_can_let_a_run_read_the_lab(self):
        sets = (config.ShellSet("shell-lab", "amd64", 2, lab_read=True), config.ShellSet("shell", "amd64", 2))
        for labels, runs, starts in ((["lab"], None, False), (["lab"], {}, True), ([], None, True)):
            for shells in (sets, sets[1:]) if runs is None else (sets,):
                self.gh.items["app"] = [fx.issue(7, ["agent-ready", *labels])]
                settings = cfg(runs)
                settings = dataclasses.replace(settings, shell_sets=shells, labels={**settings.labels, "lab": "lab"})
                p = planner.build_plan(settings, self.gh, NOW, 2, (), forge=forgestarts.Place(settings, {"chains": [], "files": THERE}))
                self.assertEqual((len(self.of(p, "work")), [(w["kind"], w["why"]) for w in p["waiting"]]),
                                 (1, []) if starts else (0, [("needs-lane", forgestarts.LAB_WAITS.format("lab"))]), (labels, runs))

    def test_no_other_way_to_a_start_goes_past_that_wait(self):
        """A fix round, say, of a ticket that got its label after the first start: `dispatch_work` is the one door."""
        settings = cfg()
        settings = dataclasses.replace(settings, labels={**settings.labels, "lab": "lab"})
        self.gh.items["app"] = [fx.issue(7, ["agent-ready", "lab"])]
        held = []
        with mock.patch.object(planner._Planner, "lane_hold", lambda *_a: ""), \
                mock.patch.object(planner._Planner, "wait", lambda _s, _n, number, kind, why, *_a, **_k: held.append((number, kind))):
            p = planner.build_plan(settings, self.gh, NOW, 2, (), forge=forgestarts.Place(settings, {"chains": [], "files": THERE}))
        self.assertEqual((self.of(p, "work"), held), ([], [(7, "needs-lane")]))

    @mock.patch.object(forgestarts, "LAB_RUNS", True)
    def test_a_lab_ticket_is_one_for_the_forge_only(self):
        sets = (config.ShellSet("shell-lab", "amd64", 2, lab_read=True), config.ShellSet("shell", "amd64", 2))
        for labels, runs, shell, said in ((["lab"], None, None, True), (["lab"], {}, "shell-lab", None), ([], None, None, None), ([], {}, "shell", None)):
            self.gh.items["app"] = [fx.issue(7, ["agent-ready", *labels])]
            settings = cfg(runs)
            settings = dataclasses.replace(settings, shell_sets=sets, labels={**settings.labels, "lab": "lab"})
            (work,) = self.of(planner.build_plan(settings, self.gh, NOW, 2, (), forge=forgestarts.Place(settings, {"chains": [], "files": THERE})), "work")
            self.assertEqual((work.get("shell"), work.get("lab_read")), (shell, said), (labels, runs))
        # No set at GitHub reads the lab: there the ticket waits for one, on the forge the broker gives its run the pod.
        self.gh.items["app"] = [fx.issue(7, ["agent-ready", "lab"])]
        for runs, starts, waits in ((None, [True], []), ({}, [], ["needs-lane"])):
            settings = cfg(runs)
            settings = dataclasses.replace(settings, shell_sets=sets[1:], labels={**settings.labels, "lab": "lab"})
            p = planner.build_plan(settings, self.gh, NOW, 2, (), forge=forgestarts.Place(settings, {"chains": [], "files": THERE}))
            self.assertEqual(([a["lab_read"] for a in self.of(p, "work")], [w["kind"] for w in p["waiting"]]), (starts, waits), runs)

    def test_a_start_goes_by_the_organisations_label_as_no_job_left_it(self):
        """Through the reader of the forge's tickets: a job makes, renames, gives and takes labels in its own repository."""
        ready, stuck, renamed = label(1, "agent-ready"), label(2, "agent-stuck"), label(3, "agent-ready", org=False)
        by = lambda number, what, on=True, who=2: {**given(number, what, on, who), "created_at": fx.ago(hours=5 - number)}  # noqa: E731
        for labels, rows, starts_it, said in (
                ([ready], [by(1, ready)], True, None),
                ([renamed], [by(1, renamed)], False, "its `agent-ready` is this repository's own label"),
                ([ready], [by(1, ready, who=-2)], False, "a job put `agent-ready` on"),
                ([], [by(1, ready), by(2, ready, False, who=-2)], True, "a job took `agent-ready` off"),
                ([ready, stuck], [by(1, ready), by(2, stuck)], False, None),
                ([ready], [by(1, ready), by(2, stuck), by(3, stuck, False, who=-2)], False, "a job took `agent-stuck` off"),
                ([ready], [by(1, ready), by(2, stuck), by(3, stuck, False)], True, None)):
            with self.subTest(labels=[row["name"] for row in labels], said=said):
                one = ticket(labels=labels, created_at=fx.ago(hours=6), updated_at=fx.ago(hours=1))
                forge = ForgeTickets(Asked({"repos/acme/app": (200, HOME), "repos/acme/app/issues": (200, [one], 1), "repos/acme/app/issues/7": (200, one), "repos/acme/app/issues/7/timeline": (200, rows, len(rows))}),
                                     "acme", people={2: fx.OWNER}, first=1, now=lambda: NOW)
                self.gh.items["app"], self.gh.events[("app", 7)] = forge.open_items("acme", "app"), forge.issue_events("acme", "app", 7)
                p = self.plan({})
                self.assertEqual([a["issue"] for a in self.of(p, "work")], [7] if starts_it else [])
                self.assertEqual([said in row["said"] for row in p.get("job_labels", [])], [True] if said else [])

    def test_what_a_job_did_to_a_label_is_handed_on_and_changes_nothing(self):
        added, removed, lookalike, unread = ({"label": "agent-ready", "did": did} for did in ("added", "removed", "lookalike", "unread"))
        on, off, own, open_ = (planner.job_label_words([change]) for change in (added, removed, lookalike, unread))
        self.assertEqual(len({on, off, own, open_, ""}), 5)
        # What the reader hands over decides; the sentence is beside it, and no wait, count or start differs for it.
        for labels in ([], ["agent-ready"], ["agent-ready", "agent-working"], ["agent-stuck"]):
            for change, said in ((added, on), (lookalike, own), (removed, off), (unread, open_)):
                self.gh.items["app"] = [fx.issue(7, labels)]
                before = self.plan({})
                self.gh.items["app"] = [{**fx.issue(7, labels), "labels_by_jobs": [change]}]
                after = self.plan({})
                self.assertEqual(after.pop("job_labels"), [{"repo": "app", "number": 7, "said": said}])
                self.assertIn("app#7: " + said, plan_script.render_summary({**after, "job_labels": [{"repo": "app", "number": 7, "said": said}]}))
                self.assertNotIn("job_labels", before)
                for key in ("actions", "waiting", "trial_waiting", "unexplained", "ready_held", "ready_waiting"):
                    self.assertEqual(before[key], after[key], (labels, key))
        for odd in (None, "x", [None, {"did": "added"}, {"label": 3, "did": "added"}, {"label": "a", "did": []}]):
            self.assertEqual(planner.job_label_words(odd), "")
        self.assertNotIn("<", planner.job_label_words([{"label": "a<!-- x -->", "did": "added"}]))

    def test_a_run_that_ended_there_frees_the_ticket(self):
        self.gh.run_ledger(self.a_line(at=fx.ago(hours=4)))
        p = self.plan(chains=[chain(ledgerdirect.direct_key(4242), "work app#7 new a2", "over", at=fx.ago(hours=4), over=fx.ago(hours=3))])
        self.assertEqual((p["active_runs"]["work"], self.of(p, "forge_start")), ([], []))

    def one_that_waits_at_github(self):
        """A second ready ticket, and a run at GitHub that waits for a full set's sandbox: it holds no slot (`count_slots`)."""
        self.gh.items["app"].append(fx.issue(8, ["agent-ready"]))
        self.gh.events[("app", 8)] = [fx.labeled("agent-ready", at=fx.ago(hours=4))]
        self.gh.runs = [{**fx.run("work app#3 new a1", status="queued", created=fx.ago(minutes=40)), "id": 7000, "updated_at": fx.ago(minutes=30)}]
        return test_shell_sets.shells_cfg(60, 60).shell_sets

    def test_asking_again_takes_one_slot_and_gives_none_of_the_others_back(self):
        shells = self.one_that_waits_at_github()
        self.gh.run_ledger(test_shell_sets.start_line("app", 3, test_shell_sets.AMD), self.a_line())
        for slots, started in ((1, []), (2, [8]), (3, [8])):
            p = self.plan(shells=shells, max_parallel_work=slots)
            self.assertEqual((len(self.of(p, "forge_start")), [a["issue"] for a in self.of(p, "work")]), (1, started), slots)

    def test_a_run_there_holds_its_slot_however_long_it_waits(self):
        """What it waits for, GitHub's list of jobs can't say: it is no run that waits for a sandbox at GitHub, nor one to move."""
        shells = self.one_that_waits_at_github()
        self.gh.run_ledger(test_shell_sets.start_line("app", 3, test_shell_sets.AMD), test_shell_sets.start_line("app", 7, test_shell_sets.AMD))
        there = chain("st-" + "1" * 32, "work app#7 new a2", "open", at=fx.ago(minutes=30))
        for slots, started in ((1, []), (2, [8])):
            p = self.plan(chains=[there], shells=shells, max_parallel_work=slots)
            self.assertEqual([a["issue"] for a in self.of(p, "work")], started, slots)
            self.assertEqual([a["issue"] for a in self.of(p, "move_run")], [], "no run of GitHub's to take back")

    def many(self, ready=0, pulls=0, site=0):
        """Tickets of the repository on the forge from 100, its pull requests from 300, tickets of one at GitHub from 500."""
        self.gh.items["app"] = []
        self.gh.add_repo("site")
        self.gh.checks[("app", SHA)] = self.gh.checks[("site", TIP)] = [fx.check()]
        for n in range(ready):
            self.gh.add_issue("app", 100 + n, labeled_at=fx.ago(hours=5))
        for n in range(pulls):
            self.gh.add_issue("app", 200 + n, labels=(), labeled_at=fx.ago(hours=6))
            self.gh.add_pull("app", 300 + n, 200 + n)
        for n in range(site):
            self.gh.add_issue("site", 500 + n, labeled_at=fx.ago(hours=1))

    def begun(self, p):
        """What the tick starts: (work on the forge, reviews there, work at GitHub)."""
        went = [(a["type"], a["repo"]) for a in self.of(p, "work", "review")]
        return went.count(("work", "app")), went.count(("review", "app")), went.count(("work", "site"))

    @staticmethod
    def there(room=0, between=0, waiting=0, kind="work"):
        """Open runs on the forge, of tickets that aren't in this world's lists: in the room or coming to it, between two of its steps, and in line."""
        name = "work app#{} new a2" if kind == "work" else "review app#{} " + "e" * 40
        return [{**chain(f"st-{n:032x}", name.format(900 + n), at=fx.ago(minutes=40)), "room": not room < n <= room + between,
                 **({"waiting_since": fx.ago(minutes=30)} if n > room + between else {})} for n in range(1, room + between + waiting + 1)]

    BOTH, MANY = {"app": ("work", "review")}, {"max_parallel_work": 40, "max_new_work_per_tick": 40}

    def in_room(self, places, chains=(), runs=None, arm64=None, builds_on=(), **more):
        """The plan, with what the lab says of the room's places (None: nothing), and those on arm64. `builds_on`: the repositories that are `arch: any`."""
        settings = cfg(self.BOTH if runs is None else runs)
        settings = dataclasses.replace(settings, limits={**settings.limits, **self.MANY, **more}, shell_sets=test_shell_sets.shells_cfg(1, 0).shell_sets)
        return planner.build_plan(settings, self.gh, NOW, 2, (), forge=forgestarts.Place(settings, {"chains": list(chains), "files": THERE}),
                                  lanes=dataclasses.replace(lanes_mod.load(settings), any=frozenset(builds_on)),
                                  shell_places=None if places is None and arm64 is None else {test_shell_sets.AMD: (40, 0), **({} if places is None else {forgestarts.ROOM_SET: (places, 0)}),
                                                                                              **({} if arm64 is None else {forgestarts.ROOM_ARM64: (arm64, 0)})})

    def test_a_tick_starts_there_what_the_room_takes_and_the_rest_goes_on_at_github(self):
        """2026-12-25: with one place there, 60 ready tickets were 40 starts in the first tick, and nothing was left for any other repository."""
        self.many(ready=30, site=3)
        for places, room, between, waiting, there in ((1, 0, 0, 0, 3), (1, 1, 0, 0, 2), (1, 1, 0, 2, 0), (1, 0, 9, 0, 3), (2, 0, 0, 0, 4), (8, 0, 0, 0, 16), (8, 8, 6, 3, 5),
                                                      (8, 8, 0, 9, 0), (12, 0, 0, 0, 24), (0, 0, 0, 0, 0), (None, 0, 0, 0, 3), (None, 3, 0, 0, 0)):
            with self.subTest(places=places, room=room, between=between, waiting=waiting):
                p = self.in_room(places, self.there(room, between, waiting))
                self.assertEqual(self.begun(p), (there, 0, 3))
                self.assertEqual(self.waits(p, 129)[0].split("; ")[-1], f"every place on the lab's forge may be taken: {room + waiting + there} runs for {1 if places is None else places}")
                self.assertEqual(p["ready_held"]["held"], {"queued-slots": 30 - there})

    def test_a_full_line_there_holds_no_start_of_another_repository(self):
        """2026-12-25: with 8 runs at work and 32 in line on the forge, all 40 work slots were theirs and none of 20 tickets ready elsewhere began."""
        self.many(ready=5, site=20)
        self.assertEqual(self.begun(self.in_room(8, self.there(8, 0, 32))), (0, 0, 20))

    TWO = {"app": ("work", "review"), "site": ("work", "review")}

    def machines(self, p) -> tuple:
        """What the tick starts there: (app's on arm64, app's on amd64, site's on arm64, site's on amd64)."""
        went = [(a["repo"], a.get("machine", "")) for a in self.of(p, "work", "review")]
        return tuple(went.count((repo, machine)) for repo in ("app", "site") for machine in ("arm64", ""))

    def test_a_repository_that_builds_on_amd64_alone_gets_no_arm64_place(self):
        """The trap of 2026-12-25: 3 amd64 places and 5 arm64 ones had one label, and a job took whichever was free."""
        self.many(ready=30, site=0)
        for amd64, arm64, there in ((3, 5, 6), (3, 0, 6), (1, 5, 3), (None, 5, 3), (0, 5, 0)):
            with self.subTest(amd64=amd64, arm64=arm64):
                self.assertEqual(self.machines(self.in_room(amd64, runs=self.TWO, arm64=arm64)), (0, there, 0, 0))

    def test_an_arch_any_run_takes_arm64_first_and_half_a_line_of_the_others_last(self):
        self.many(ready=40, site=0)
        for amd64, arm64, went in ((5, 5, (10, 7)), (5, 0, (0, 10)), (5, None, (0, 10)), (0, 5, (10, 0)), (1, 1, (3, 1)), (2, 1, (3, 3)), (None, 5, (10, 1)), (None, None, (0, 3))):
            with self.subTest(amd64=amd64, arm64=arm64):
                p = self.in_room(amd64, runs=self.TWO, arm64=arm64, builds_on=("app",))
                self.assertEqual(self.machines(p)[:2], went)
                self.assertIn("arm64 place" if arm64 else "every place", self.waits(p, 139)[0])

    def test_most_of_the_others_line_is_theirs(self):
        """Five amd64 places with five of `app`'s at work in them: two more of `app`'s wait there, and the rest of the line is the other repository's."""
        there = [{**c, "machine": m} for c, m in zip(self.there(10), ["arm64"] * 5 + [""] * 5)]
        self.many(ready=20, site=20)
        self.assertEqual(self.machines(self.in_room(5, there, self.TWO, arm64=5, builds_on=("app",))), (5, 2, 0, 3))
        self.assertEqual(self.machines(self.in_room(5, there[:5], self.TWO, arm64=5, builds_on=("app",))), (5, 7, 0, 3))
        self.assertEqual(self.machines(self.in_room(5, there[:5], self.TWO, arm64=8, builds_on=("app",))), (11, 7, 0, 3))

    def test_a_start_asked_for_again_counts_where_it_asks(self):
        self.many(ready=5)
        self.gh.run_ledger(self.a_line(machine="arm64"))
        p = self.in_room(1, arm64=1, builds_on=("app",))
        self.assertEqual([a["words"]["machine"] for a in self.of(p, "forge_start")], ["arm64"])
        self.assertEqual(self.machines(p)[:2], (2, 1))

    def test_a_proof_goes_to_the_other_machine(self):
        """A person's `proof:any` on a ticket of a repository that is amd64: that is how one is tried there before projects.yml says `arch: any`."""
        self.gh.items["app"] = [fx.issue(7, ["agent-ready", planner.PROOF_LABEL])]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", fx.OWNER), fx.labeled(planner.PROOF_LABEL, fx.OWNER)]
        for arm64, machine in ((1, "arm64"), (0, None)):
            (work,) = self.of(self.in_room(3, arm64=arm64), "work")
            self.assertEqual((work.get("arch"), work.get("machine")), ("any", machine))

    def test_a_tick_that_wasnt_told_the_places_says_so(self):
        for runs, places, said in ((self.BOTH, {forgestarts.ROOM_SET: (8, 3)}, 8), (self.BOTH, {forgestarts.ROOM_SET: (0, 0)}, 0), ({"app": ("review",)}, {"shell": (3, 1)}, "unsaid"),
                                   (self.BOTH, None, "unsaid"), ({"app": ("schedule",)}, None, None), ({}, None, None), ({}, {forgestarts.ROOM_SET: (8, 3)}, None)):
            with self.subTest(runs=runs, places=places):
                self.assertEqual(forgestarts.Place(cfg(runs)).room(places), said)

    def test_a_review_there_goes_before_new_work(self):
        self.many(ready=5, pulls=30, site=1)
        self.assertEqual(self.begun(self.in_room(1)), (0, 3, 1))
        self.assertEqual(self.begun(self.in_room(20)), (5, 30, 1))
        p = self.in_room(2, self.there(1, 0, 3, "review"))
        self.assertEqual(self.begun(p), (0, 0, 1), "what is there holds both kinds, whatever kind it is")
        self.assertIn("4 runs for 2", self.waits(p, 300)[0])
        self.assertEqual(self.begun(self.in_room(1, runs={"app": ("work",)})), (3, 0, 1), "reviews that can't run there take no place")
        self.assertEqual(self.begun(self.in_room(0, runs={})), (5, 30, 1), "none of it for a repository at GitHub")

    def test_a_start_asked_for_again_takes_a_place_of_this_tick(self):
        self.many(ready=5)
        self.gh.run_ledger(self.a_line())
        p = self.in_room(1)
        self.assertEqual((len(self.of(p, "forge_start")), self.begun(p)), (1, (2, 0, 0)))

    def test_what_waits_at_github_holds_nothing_there_nor_the_other_way(self):
        self.many(ready=4, site=3)
        self.assertEqual(self.begun(self.in_room(1, self.there(0, 0, 9))), (0, 0, 3))
        self.gh.runs = [{**fx.run(f"work site#{n} new a1", status="queued", created=fx.ago(minutes=40)), "id": 7000 + n, "updated_at": fx.ago(minutes=30)} for n in (1, 2)]
        self.gh.run_ledger(*[test_shell_sets.start_line("site", n, test_shell_sets.AMD) for n in (1, 2)])
        self.assertEqual(self.begun(self.in_room(1)), (3, 0, 0))

    def test_which_starts_the_room_counts(self):
        sys.path.insert(0, os.path.join(ROOT, "broker"))
        import runchain
        # The scanners' pods are others (`ghost-scan`): a scan takes no ghost's place, so it isn't counted as one.
        in_room = {name: step.scanners for c in runchain.CHAINS.values() for name, step in c.steps.items() if step.place == "room"}
        self.assertEqual((set(forgestarts.ROOM_STEPS), set(forgestarts.SCAN_STEPS)), ({n for n, own in in_room.items() if not own}, {n for n, own in in_room.items() if own}))
        step = lambda name, state: {"step": name, "state": state, "run": 5}  # noqa: E731
        for steps, state, counts in (([], "open", True), ([step("prepare", "claimed")], "open", True), ([step("prepare", "done"), step("agent", "ready")], "open", True),
                                     ([step("agent", "started")], "open", True), ([step("agent", "claimed")], "open", True), ([step("agent", "done"), step("verify", "claimed")], "open", False),
                                     ([step("agent", "done"), step("tests", "claimed"), step("verify", "done")], "open", True), ([step("gate", "failed"), step("finish", "claimed")], "open", False),
                                     ([step("agent", "claimed")], "over", False),
                                     ([step("prepare", "done"), step("scan", "ready")], "open", False), ([step("prepare", "done"), step("scan", "claimed")], "open", False),
                                     ([step("scan", "done"), step("scanned", "claimed")], "open", True), ([step("scan", "done"), step("model", "claimed")], "open", True)):
            listed = {"schema": 1, "chains": [{**chain(KEPT, "work app#7 new a2", state, over=fx.ago(minutes=1) if state == "over" else None), "steps": steps}], "more": False}
            with self.subTest(steps=steps, state=state), mock.patch.object(brokerclient, "post", return_value=(200, listed)):
                (kept,) = forgestarts.chains(BROKER, None)
                self.assertEqual(forgestarts.for_the_room(json.loads(json.dumps(kept))), counts)

    def test_what_waits_there_holds_no_slot_of_the_companys(self):
        self.many(site=3)
        shells = test_shell_sets.shells_cfg(60, 60).shell_sets
        for at_work, waiting, begun in ((4, 0, 0), (3, 1, 1), (2, 2, 2), (0, 9, 3)):
            with self.subTest(at_work=at_work, waiting=waiting):
                self.assertEqual(self.begun(self.plan(self.BOTH, chains=self.there(at_work, 0, waiting), shells=shells, max_parallel_work=4)), (0, 0, begun))

    def test_a_start_the_lab_has_no_run_of_is_asked_again_and_not_doubled(self):
        self.gh.run_ledger(self.a_line())
        p = self.plan()
        (again,) = self.of(p, "forge_start", "work")
        self.assertEqual((again["type"], again["start"], again["kind"], again["words"]), ("forge_start", ledgerdirect.direct_key(4242), "work", Lines.WORDS))
        self.assertEqual((p["active_runs"]["work"], p["write_repos"]), (["app#7"], ["app"]))
        self.assertIn("ask the lab again", plan_script.render_summary(p))

    def test_what_vector_asked_for_has_started_only_once_the_lab_has_its_run(self):
        ask = {"id": "vra_" + "a" * 24, "move": "start", "ref": "ACME-7", "at": NOW, "card": ""}
        self.gh.run_ledger(self.a_line())
        there = chain(ledgerdirect.direct_key(4242), "work app#7 new a2")
        with mock.patch.object(planner.vectorasks, "read", return_value=[ask]), mock.patch.object(planner._Planner, "copies", return_value={"ACME-7": ("app", 7)}):
            for chains, said in (((), []), (None, []), ([there], ["done"])):
                with self.subTest(chains=chains):
                    p = self.plan(chains=chains)
                    self.assertEqual((p["active_runs"]["work"], [o["result"] for o in p["ask_outcomes"]]), (["app#7"], said))

    def test_a_line_no_tick_wrote_is_never_asked_again(self):
        fx.register(777, "other.yml", "not the planner")
        self.gh.run_ledger(self.a_line(run=777))
        self.assertEqual(self.of(self.plan(), "forge_start"), [])

    def test_a_kind_that_waits_is_not_asked_again_nor_counted(self):
        self.gh.run_ledger(self.a_line())
        for more in ({"runs": {"app": ()}}, {"files": {"work": False}}, {"runs": {}}):
            with self.subTest(more=more):
                p = self.plan(**more)
                self.assertEqual((self.of(p, "forge_start"), p["active_runs"]["work"]), ([], []))

    def test_a_start_whose_place_went_to_another_run_waits_for_a_free_one(self):
        """Its kind was held, a run at GitHub took the place, the kind is back: two at once is over the limit."""
        self.gh.items["app"] = [fx.issue(7, ["agent-ready", "agent-working"])]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=5)), fx.labeled("agent-working", at=fx.ago(minutes=110))]
        self.gh.run_ledger(self.a_line(at=fx.ago(minutes=110)))
        self.gh.runs = [fx.run("work site#9 new a2", status="in_progress")]
        p = self.plan(max_parallel_work=1)
        self.assertEqual((self.of(p, "forge_start", "clear_working", "stuck", "work"), p["active_runs"]["work"]), ([], ["site#9"]))
        self.assertEqual(len(self.of(self.plan(max_parallel_work=2), "forge_start")), 1)

    def test_a_run_of_a_repository_taken_off_the_list_counts_until_it_ends(self):
        """It is a real run: started at GitHub too, its ticket would have two."""
        going = chain("st-" + "1" * 32, "work app#7 new a2")
        p = self.plan({"site": ("work",)}, chains=[going])
        self.assertEqual((p["active_runs"]["work"], self.of(p, "work")), (["app#7"], []))

    def test_the_same_line_twice_is_asked_for_by_neither(self):
        first, second = self.a_line(), self.a_line()
        self.gh.run_ledger(first, {**second, "id": 4243})
        self.assertEqual(self.of(self.plan(), "forge_start"), [])

    def test_nor_when_the_first_of_them_is_too_old_to_be_asked_for(self):
        old = chain(ledgerdirect.direct_key(4243), "work app#7 new a2")
        self.gh.run_ledger({**self.a_line(at=fx.ago(minutes=121)), "id": 4243}, self.a_line(at=fx.ago(minutes=119)))
        self.assertEqual(self.of(self.plan(chains=[old]), "forge_start"), [])

    def test_a_tick_that_cannot_read_a_later_ledger_asks_for_nothing(self):
        self.gh.run_ledger(self.a_line())
        read = planner._Planner.store_comments

        def fails(this, name, base, *more):
            if base == planner.REVIEWS_TITLE:
                raise planner.LedgerError("down")
            return read(this, name, base, *more)
        with mock.patch.object(planner._Planner, "store_comments", fails):
            p = self.plan()
        self.assertIn("LEDGERS UNREADABLE", p["warnings"][0])
        self.assertEqual(self.of(p, "forge_start"), [])

    def test_the_turn_of_the_accounts_goes_on_from_its_newest_run(self):
        for at, last in ((fx.ago(minutes=5), 1), (fx.ago(hours=5), 2)):
            place = forgestarts.Place(cfg(), {"chains": [chain("st-" + "1" * 32, "work app#7 new a1", at=at), chain("st-" + "2" * 32, "work app#8 new a2", at=fx.ago(hours=9))], "files": THERE})
            self.gh.runs = [fx.run("work app#9 new a2", created=fx.ago(minutes=60))]
            p = planner._Planner(cfg(), self.gh, NOW, 2, ())
            p.forge = place
            p.load_runs()
            self.assertEqual(p.last_account, last)

    def test_a_line_nobody_could_answer_for_is_left(self):
        for at in (None, fx.ago(hours=3)):
            self.gh.run_ledger(self.a_line(at=at))
            p = self.plan(chains=None)
            self.assertEqual(self.of(p, "forge_start", "forge_lost", "work"), [], "not said is not the same as not there")

    def test_a_silent_lab_never_lets_the_other_repositories_over_the_limit(self):
        """What may be running there keeps its slot; what is too old to run does not."""
        self.gh.add_repo("site")
        self.gh.checks[("site", TIP)] = [fx.check()]
        self.gh.items["site"] = [fx.issue(8, ["agent-ready"])]
        self.gh.events[("site", 8)] = [fx.labeled("agent-ready", at=fx.ago(hours=5))]
        for at, started in ((fx.ago(minutes=5), []), (fx.ago(minutes=200), []), (fx.ago(hours=4), [8])):
            self.gh.run_ledger(self.a_line(at=at))
            p = self.plan({"app": ("work",)}, chains=None, max_parallel_work=1)
            self.assertEqual([a["issue"] for a in self.of(p, "work")], started)
        # As long as this very run was given, whatever the setting is now.
        for minutes in ("300", "bad", "9" * 30):
            self.gh.run_ledger(self.a_line(at=fx.ago(hours=4), timeout_minutes=minutes))
            self.assertEqual(self.of(self.plan({"app": ("work",)}, chains=None, max_parallel_work=1), "work"), [], minutes)

    def test_a_start_that_waits_with_its_kind_is_not_called_stale(self):
        """Asked for once the kind can run again, and taken back in time if it can't."""
        self.gh.items["app"] = [fx.issue(7, ["agent-ready", "agent-working"])]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=5)), fx.labeled("agent-working", at=fx.ago(minutes=110))]
        for runs, files in (({"app": ()}, THERE), (None, {**THERE, "work": False})):
            self.gh.run_ledger(self.a_line(at=fx.ago(minutes=110)))
            p = self.plan(runs, files=files)
            self.assertEqual(self.of(p, "forge_start", "forge_lost", "clear_working", "stuck", "work"), [])
            self.gh.run_ledger(self.a_line(at=fx.ago(minutes=140)))
            self.assertEqual([a["type"] for a in self.of(self.plan(runs, files=files), "forge_start", "forge_lost", "clear_working", "stuck", "work")], ["forge_lost"])

    def test_a_start_that_never_ran_is_no_try_at_the_limit(self):
        """Act took the label off, for the line's write looked failed. The tries before it were real; this one was not."""
        epoch = markers.epoch_of(markers.parse_time(fx.ago(hours=5)))
        before = [fx.comment(markers.run_marker("start", "app", 7, epoch, "new", 2, TASK, run=TICK_RUN) + "\nnote", user=ACTIONS_BOT, at=fx.ago(minutes=270 - n), id=4000 + n) for n in range(2)]
        ran = [chain("st-" + str(n) * 32, "work app#7 new a2", "failed", at=fx.ago(minutes=270 - n), over=fx.ago(minutes=260)) for n in range(2)]
        gone = {"files": {**THERE, "work": False}}
        for minutes, more, said in ((20, gone, planner.FORGE_PENDING), (20, {}, "an agent run is in progress"), (140, gone, None), (140, {}, planner.FORGE_GONE)):
            self.gh.run_ledger(*before, self.a_line(at=fx.ago(minutes=minutes), epoch=epoch))
            p = self.plan(chains=ran, max_fix_attempts=1, **more)
            self.assertEqual(self.of(p, "stuck", "work"), [], (minutes, more))
            if said:
                self.assertEqual(self.waits(p), [said], (minutes, more))
        self.gh.run_ledger(*before, self.a_line(at=fx.ago(minutes=140), epoch=epoch))
        real = chain(ledgerdirect.direct_key(4242), "work app#7 new a2", "failed", at=fx.ago(minutes=139), over=fx.ago(minutes=100))
        self.assertEqual(len(self.of(self.plan(chains=[*ran, real], max_fix_attempts=1), "stuck")), 1, "the same three, had the last one run")

    def test_a_review_that_never_ran_is_no_dead_one(self):
        self.pull()
        words = {"repo": "app", "pr": "12", "sha": SHA, "account": "1", "nonce": "c" * 32}
        text = starts.stamped(markers.review_start_marker("app", 12, SHA, TICK_RUN), "review", words["nonce"], words, forgestarts.row("review", words) + "\nnote")
        self.gh.run_ledger(fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=140), id=4242))
        p = self.plan(review_tries=1)
        self.assertEqual([a["type"] for a in self.of(p, "forge_lost", "stuck", "review")], ["forge_lost", "review"])

    def test_a_line_of_a_repository_that_is_not_named_moves_nothing(self):
        self.gh.items["app"] = [fx.issue(7, ["agent-working"])]
        for minutes in (5, 180):
            self.gh.run_ledger(self.a_line(at=fx.ago(minutes=minutes)))
            self.assertEqual(self.of(self.plan({"site": ("work",)}), "forge_start", "forge_lost"), [])

    def test_a_start_that_never_ran_is_taken_back_and_its_ticket_ready_again(self):
        """Asked for again up to two hours, a run until it is taken back, and no attempt once it is."""
        self.gh.items["app"] = [fx.issue(7, ["agent-ready", "agent-working"])]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=5)), fx.labeled("agent-working", at=fx.ago(hours=4))]
        for minutes, asked, lost in ((119, 1, 0), (125, 0, 0), (136, 0, 1), (60 * 70, 0, 1)):
            self.gh.run_ledger(self.a_line(at=fx.ago(minutes=minutes)))
            p = self.plan()
            self.assertEqual((len(self.of(p, "forge_start")), len(self.of(p, "forge_lost"))), (asked, lost), minutes)
            self.assertEqual(self.of(p, "work", "clear_working", "stuck"), [], minutes)
            self.assertEqual(p["write_repos"], ["app"] if lost or asked else [], "Act's token reaches the ticket it tells")
        self.assertEqual(self.waits(p), [planner.FORGE_GONE])
        self.assertEqual(self.of(self.plan(chains=[chain(ledgerdirect.direct_key(4242), "work app#7 new a2")]), "forge_lost"), [])

        cancel = starts.stamped(markers.run_marker("cancel", "app", 7, EPOCH, run=TICK_RUN), "work", Lines.WORDS["nonce"], None, "never started", cancel=True)
        self.gh.items["app"] = [fx.issue(7, ["agent-ready"])]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=5))]
        self.gh.run_ledger(self.a_line(at=fx.ago(minutes=140)), fx.comment(cancel, user=ACTIONS_BOT, at=fx.ago(minutes=1), id=4300))
        p = self.plan()
        self.assertEqual((self.of(p, "forge_lost"), [a["attempt"] for a in self.of(p, "work")]), ([], [1]), self.waits(p))

    def test_a_label_is_not_called_stale_while_the_lab_did_not_say(self):
        self.gh.items["app"] = [fx.issue(7, ["agent-ready", "agent-working"])]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=30)), fx.labeled("agent-working", at=fx.ago(hours=20))]
        self.assertEqual(len(self.of(self.plan(), "clear_working")), 1)
        p = self.plan(chains=None)
        self.assertEqual(self.of(p, "clear_working", "stuck"), [])
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=110)), fx.labeled("agent-working", at=fx.ago(hours=100))]
        self.assertEqual(len(self.of(self.plan(chains=None), "clear_working")), 1, "not for ever")


class TheLabSays(unittest.TestCase):
    """The fetch step (scripts/lead_tick.py) and what the plan step reads of it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.beside = os.path.join(folder.name, "lead.json")
        self.answers, self.asked = {}, []
        for patch in (mock.patch.object(lead_tick, "_broker", return_value=BROKER), mock.patch.object(lead_tick, "_identity", return_value="token"),
                      mock.patch.object(forgestarts.time, "sleep"), mock.patch.object(brokerclient, "post", self.post)):
            patch.start()
            self.addCleanup(patch.stop)

    def post(self, _broker, path, bearer, body=None, **_more):
        bearer()
        self.asked.append((path, body))
        answer = self.answers[path] if path != "/v1/chain/kept" else self.answers.get(path, (404, {}))
        if isinstance(answer, Exception):
            raise answer
        return answer(body) if callable(answer) else answer

    def fetch(self, runs):
        said = lead_tick.forge_fetch(cfg(runs), self.beside)
        return said, plan_script.forge_inputs(cfg(runs), self.beside)

    def test_nothing_is_asked_while_no_repository_is_named(self):
        said, place = self.fetch({})
        self.assertEqual((said, self.asked, place.on()), ("", [], False))

    def test_what_runs_there_and_which_files_are_there(self):
        going = {**chain("st-" + "1" * 32, "work app#7 new a2"), "home": "x", "why": "", "steps": [{"step": "prepare", "run": 86}, {"step": "finish", "run": None}]}
        self.answers = {"/v1/chain/show": shows(going),
                        "/v1/forge/read": lambda body: (200, {"schema": 1, "status": 200 if body["path"].endswith("/work.yml") else 404, "total": "", "answer": {}})}
        said, place = self.fetch({"app": ("work", "review")})
        self.assertEqual(said, "1 run(s) of ours are going on the lab's forge.")
        self.assertEqual([body["path"] for path, body in self.asked if path == "/v1/forge/read" and "/contents/" in body["path"]],
                         [f"repos/{fx.ORG}/control/contents/.forgejo/workflows/{name}.yml" for name in ("review", "work")])
        self.assertEqual((place.held("work", "app"), len(place.chains)), ("", 1))
        self.assertEqual(forgestarts.as_run(place.chains[0])["forge_ids"], [86])
        self.assertIn("review.yml is not on its default branch", place.held("review", "app"))

    def test_it_asks_for_the_control_repositorys_file_only_where_its_work_is_listed(self):
        opens = f"repos/{fx.ORG}/control/contents/{forgestarts.WORK_OPENS}"
        for there in (404, 200):
            self.answers = {"/v1/chain/show": shows(),
                            "/v1/forge/read": lambda body, there=there: (200, {"schema": 1, "status": there if body["path"] == opens else 200, "total": "", "answer": {}})}
            place = self.fetch({"Control": ("work", "review")})[1]
            self.assertEqual((place.held("work", "control") == "", place.held("review", "control")), (there == 200, ""))
            self.assertIn(opens, [body["path"] for path, body in self.asked if path == "/v1/forge/read"])
        self.asked.clear()
        self.fetch({"control": ("review",), "app": ("work",)})
        self.assertNotIn(opens, [body["path"] for path, body in self.asked if path == "/v1/forge/read"])

    def test_a_lab_that_does_not_say_holds_what_starts_there(self):
        for answer in (brokerclient.NoToken("cut"), OSError("cut"), (404, {}), (200, {}), (200, {"schema": 1, "chains": []}),
                       (200, {"schema": 1, "chains": [{"start": "?"}], "more": False}), (200, {"schema": 1, "chains": [{"start": "st-" + "1" * 32}], "more": False})):
            with self.subTest(answer=answer):
                self.answers = {"/v1/chain/show": answer}
                said, place = self.fetch({"app": ("work",)})
                self.assertIn("did not say", said)
                self.assertIn("did not say", place.held("work", "app"))

    def many(self, count):
        return [chain(f"st-{n:032x}", f"work app#{n + 1} new a1", state="open" if n % 100 == 0 else "over", at=fx.ago(minutes=n + 5), over=None if n % 100 == 0 else fx.ago(minutes=n)) for n in range(count)]

    def listed(self, *answers):
        """The pages it asked for, by what each came after, and what the plan has of them."""
        self.answers, self.asked[:] = {"/v1/chain/show": answers[0], "/v1/forge/read": (200, {"schema": 1, "status": 200, "total": "", "answer": {}})}, []
        said, place = self.fetch({"app": ("work", "review")})
        return said, place, [body["before"] for path, body in self.asked if path == "/v1/chain/show"]

    def test_more_runs_than_fit_in_one_answer_are_read_a_page_after_the_other(self):
        """December 31, 2026, noon: more than 500 in the last 72 hours. The broker answers who asks for all of them at once with nothing, and two rounds started nothing on the lab's forge."""
        for count, pages in ((0, 1), (500, 1), (501, 2), (1200, 3)):
            chains = self.many(count)
            whole = shows(*chains)({"schema": 1, "hours": 72})
            self.assertEqual(whole[0], 200 if count <= 500 else 503, "the broker's own rule for one answer")
            said, place, asked = self.listed(shows(*chains))
            with self.subTest(count=count):
                self.assertEqual(asked, [None, *(chains[500 * n - 1]["start"] for n in range(1, pages)), *([None] if pages > 1 else [])], "and the first once more")
                self.assertEqual([c["start"] for c in place.chains], [c["start"] for c in chains])
                self.assertEqual(said, f"{sum(c['state'] == 'open' for c in chains)} run(s) of ours are going on the lab's forge.")
                self.assertEqual((place.held("work", "app"), place.held("review", "app")), ("", ""))

    def test_a_list_that_changes_while_it_is_read_counts_each_run_once(self):
        """Between the first page and the second one of the second page ends and its ticket's next round begins, and one of the first ends."""
        def turned(before, held):
            if before:
                held.append({**chain("st-" + "f" * 32, "work app#601 new a2", at=fx.ago(minutes=1)), "steps": []})
                held[0].update(state="over", over_at=fx.ago(minutes=0))
                held[600].update(state="over", over_at=fx.ago(minutes=0))
        place = self.listed(shows(*self.many(700), turned=turned))[1]
        self.assertEqual([c["start"] for c in place.chains], ["st-" + "f" * 32, *(c["start"] for c in self.many(700))], "each once, and the one that began since")
        states = {c["start"]: c["state"] for c in place.chains}
        self.assertEqual([states[f"st-{n:032x}"] for n in (0, 100, 600)], ["over", "open", "over"], "as each was read last")
        first = shows(*self.many(700))

        def again(body):                # a page that tells the last run of the one before once more
            status, page = first(body)
            return status, {**page, "chains": [{**self.many(500)[-1], "steps": []}, *page["chains"]]} if body["before"] else page
        self.assertEqual(len(self.listed(again)[1].chains), 700)

        def other(before, held, seen=[]):  # noqa: B006 - one list for the test
            seen.append(before)
            if len(seen) == 3:          # by the time the first page is read again, more began than it holds
                held.extend({**chain(f"st-{n:032x}", f"work app#{n} new a1", at=fx.ago(minutes=1)), "steps": []} for n in range(5000, 5500))
        self.assertIn("the list of its runs changed too much while it was read", self.listed(shows(*self.many(700), turned=other))[0])

    def test_the_round_says_why_nothing_starts_there(self):
        """All of the list or none of it, and the reason where a person reads it: in the round's log and in what waits."""
        good = shows(*self.many(1200))
        self.addCleanup(setattr, forgestarts, "MAX_PAGES", forgestarts.MAX_PAGES)

        def second(answer):
            def page(body):
                if body["before"] is None:
                    return good(body)
                if isinstance(answer, Exception):
                    raise answer
                return answer
            return page

        def gone(before, held):         # the run a page ended with is no longer known
            held[:] = [c for c in held if c["start"] != before]
        for answer, why in ((second((503, {"error": "unavailable"})), "the account broker's answer for page 2 of the list of its runs can't be read (status 503)"),
                            (second(brokerclient.NoToken("the account broker at http://broker is not usable")), "the account broker gave no answer for page 2 of the list of its runs (NoToken)"),
                            (second((200, {"schema": 1, "chains": []})), "page 2 of the list of its runs can't be read (status 200)"),
                            (shows(*self.many(501), turned=gone), "page 2 of the list of its runs can't be read (status 409)"),
                            (lambda _body: good({"schema": 1, "hours": 72, "before": None}), "page 2 of the list of its runs goes no further than the one before"),
                            (lambda _body: (200, {"schema": 1, "chains": [], "more": True}), "page 1 of the list of its runs goes no further"),
                            (shows({**chain("st-" + "1" * 32, "work app#7 new a2"), "state": "asleep"}), "one of its runs can't be understood, and may be going")):
            said, place, _asked = self.listed(answer)
            with self.subTest(why=why):
                self.assertIsNone(place.chains)
                self.assertIn(why, said)
                self.assertTrue(said.startswith("The lab did not say what runs on its forge: ") and said.endswith(". No work, review or scheduled job starts there this tick."), said)
                self.assertIn("reviews wait: not on the forge yet, the lab did not say what runs there this tick: ", place.held("review", "app"))
                self.assertIn(why, place.held("review", "app"))
                self.assertNotIn("http", said)
        forgestarts.MAX_PAGES = 3
        self.assertIn("the list of its runs has more than 3 pages: 1200 read", self.listed(good)[0])

    def test_what_comes_after_its_time_is_not_taken(self):
        """45 seconds for all pages, the broker client's tries and waits too: an answer or a fault after that says that it was late."""
        for last in (shows(), brokerclient.NoToken("cut")):
            now = [0.0]

            def answer(body, last=last, now=now):
                now[0] += 1 if body["before"] is None else 45
                if body["before"] and isinstance(last, Exception):
                    raise last
                return shows(*self.many(501))(body)
            self.answers = {"/v1/chain/show": answer}
            self.assertEqual(forgestarts.shown(BROKER, lambda: "t", 72, clock=lambda now=now: now[0]), (None, "reading the list of its runs took more than 45 seconds: 500 read before that"))
        left = []
        self.answers = {"/v1/chain/show": lambda body: left.append(brokerclient._left()) or shows()(body)}
        self.assertEqual(forgestarts.shown(BROKER, lambda: "t", 72), ([], ""))
        self.assertTrue(0 < left[0] <= 45, "the client's own tries and waits have the same end")
        self.assertEqual(brokerclient._left(), float("inf"))

    def test_the_longest_list_fits_what_the_plan_reads_and_a_larger_one_says_so(self):
        """The plan takes MAX_SHOW_BYTES of the file. One cut short would be no list at all, without a word."""
        steps = [{"step": s, "state": "done", "try": 1, "run": 1234567, "why": None, "since": fx.ago(minutes=5)} for s in ("prepare", "agent", "verify", "tests", "judge", "gate", "decide", "finish")]
        most = 500 * (forgestarts.MAX_PAGES - 1)
        chains = [{**c, "name": f"work a-repository-with-a-long-name#{n + 1000000} changes a12", "steps": steps} for n, c in enumerate(self.many(most))]
        said, place, asked = self.listed(shows(*chains))
        self.assertEqual((len(place.chains), len(asked), place.held("work", "app")), (most, forgestarts.MAX_PAGES, ""), said)
        with mock.patch.object(forgestarts, "MAX_SHOW_BYTES", 100_000):
            said, place, _asked = self.listed(shows(*chains[:1000]))
        self.assertIsNone(place.chains)
        for text in (said, place.held("work", "app")):
            self.assertRegex(text, r"the list of its runs is [0-9]{6} bytes, and the plan reads 100000 at most")

    def test_the_work_the_lab_keeps(self):
        show = {"/v1/chain/show": shows(), "/v1/forge/read": (200, {"schema": 1, "status": 200})}
        good = {"start": KEPT, "name": "work app#7 new a2", "about": {"repo": "app", "issue": "7", "mode": "new"}, "until": "2027-01-05T10:00:00Z", "bytes": 9, "at": "2026-12-22T10:00:00Z"}
        item = {**good, "about": {"repo": "app", "subject": "plane:ACME-7"}, "at": None}
        bad = [None, {}, {**good, "start": "?"}, {**good, "about": None}, {**good, "about": {"repo": "app", "issue": "7; x"}}, {**good, "about": {"repo": 1, "issue": 7}},
               {**good, "about": {"repo": "app", "subject": "anything"}}]
        self.answers = {**show, "/v1/chain/kept": (200, {"schema": 1, "keeps": [good, item, *bad, {**good, "about": {"repo": "app", "issue": 7}, "at": "soon"}]})}
        self.assertEqual(self.fetch({"app": ("work",)})[1].keeps,
                         [{"start": KEPT, "repo": "app", "issue": 7, "subject": "", "at": "2026-12-22T10:00:00Z"}, {"start": KEPT, "repo": "app", "issue": 0, "subject": "plane:ACME-7", "at": ""},
                          {"start": KEPT, "repo": "app", "issue": 7, "subject": "", "at": ""}])
        self.assertIn(("/v1/chain/kept", {"schema": 1}), self.asked)
        for answer in ((404, {}), (200, {}), (200, {"schema": 1, "keeps": {}}), OSError("cut"), brokerclient.NoToken("cut")):
            self.answers = {**show, "/v1/chain/kept": answer}
            said, place = self.fetch({"app": ("work",)})
            self.assertEqual((place.keeps, place.held("work", "app")), ([], ""), "a broker from before it, or one in trouble: nothing kept, nothing held for it")

    def test_a_shadow_gets_what_runs_and_asks_for_no_kept_work(self):
        """tick-shadow.yml: the same file for the plan, by a command that asks nothing a shadow is refused."""
        self.answers = {"/v1/chain/show": shows(), "/v1/forge/read": (200, {"schema": 1, "status": 200}),
                        "/v1/chain/kept": AssertionError("a shadow is refused this"), "/v1/lead/pending": AssertionError("it would take the real tick's turn")}
        with mock.patch.object(lead_tick.config, "load", lambda *_a: cfg({"app": ("work",)})), mock.patch("builtins.print") as said:
            self.assertEqual(lead_tick.main(["runs", self.beside]), 0)
        self.assertEqual([call.args[0] for call in said.call_args_list], ["0 run(s) of ours are going on the lab's forge."])
        self.assertEqual(plan_script.forge_inputs(cfg({"app": ("work",)}), self.beside).held("work", "app"), "")
        self.assertFalse(os.path.exists(self.beside), "no file of the lead's: the plan takes that as nothing said")

    def test_an_earlier_file_is_never_read_for_this_tick(self):
        with open(os.path.join(os.path.dirname(self.beside), forgestarts.FILE), "w", encoding="utf-8") as handle:
            json.dump({"chains": [], "files": THERE}, handle)
        self.answers = {"/v1/chain/show": KeyError("a fault")}
        with self.assertRaises(KeyError):
            lead_tick.forge_fetch(cfg({"app": ("work",)}), self.beside)
        self.assertIn("did not say", plan_script.forge_inputs(cfg({"app": ("work",)}), self.beside).held("work", "app"))


class KeptWork(unittest.TestCase):
    """What the lab keeps for a ticket's next round goes when nobody goes on from it (planner `forge_kept`, act `forge_letgo`)."""
    setUp, of = PlansThem.setUp, staticmethod(PlansThem.of)

    def gone(self, *keeps, chains=()):
        settings = cfg({"app": ("work",)})
        rows = [{"start": f"st-{n:032x}", "repo": "app", "issue": 9, "subject": "", "at": fx.ago(hours=6), **kept} for n, kept in enumerate(keeps, 1)]
        p = planner.build_plan(settings, self.gh, NOW, 2, (), forge=forgestarts.Place(settings, {"chains": list(chains), "files": THERE, "keeps": rows}))
        actions = self.of(p, "forge_letgo")
        self.assertLessEqual(len(actions), 1)
        return [int(start[3:], 16) for start in actions[0]["starts"]] if actions else []

    def merged(self, at, issue=7, subject="", repo="app"):
        self.lines = [*getattr(self, "lines", []), fx.comment(markers.merged_marker(repo, issue, 12, SHA, TICK_RUN, "tick", subject=subject), user=ACTIONS_BOT, at=at, id=700 + len(getattr(self, "lines", [])))]
        self.gh.run_ledger(*self.lines)

    def test_a_closed_ticket_s_goes_and_an_open_one_s_stays(self):
        with mock.patch.object(self.gh, "issue", side_effect=lambda _owner, _repo, number: {"number": number, "state": {9: "closed"}.get(number, "open")}) as asked:
            self.assertEqual(self.gone({}, {"issue": 7}, {"at": ""}, {"issue": 8}), [1, 3])
        self.assertNotIn(mock.call(fx.ORG, "app", 7), asked.mock_calls, "listed as open already")

    def test_one_that_can_t_be_read_stays(self):
        with mock.patch.object(self.gh, "issue", side_effect=GitHubError(502, "GET", "x", "cut")):
            self.assertEqual(self.gone({}), [])
        self.assertEqual(self.gone({"repo": "elsewhere"}, {"issue": 0}), [], "a repository of nobody's here, and no ticket")

    def test_work_that_landed_goes_unless_a_run_goes_on_from_it(self):
        self.merged(fx.ago(hours=2))
        self.assertEqual(self.gone({"issue": 7}, {"issue": 7, "at": fx.ago(hours=1)}, {"issue": 7, "at": ""}), [1], "kept after that merge, or nobody knows when: a later round's")
        self.assertEqual(self.gone({"issue": 7}, chains=[chain("st-" + "e" * 32, "work app#7 fix a1")]), [], "a run of it is going, and may be about to read it")
        self.assertEqual(self.gone({"issue": 7}, chains=[chain("st-" + "e" * 32, "work app#7 fix a1", "over", over=fx.ago(minutes=1))]), [1])

    def test_a_plane_item_s_by_its_own_merge_alone(self):
        item = {"issue": 0, "subject": "plane:ACME-7"}
        self.assertEqual(self.gone(item), [])
        self.merged(fx.ago(hours=2), 0, "plane:ACME-8")
        self.assertEqual(self.gone(item), [])
        self.merged(fx.ago(hours=2), 0, "plane:ACME-7")
        self.assertEqual(self.gone(item), [1])

    def test_nothing_kept_asks_nothing(self):
        with mock.patch.object(self.gh, "issue", side_effect=AssertionError("asked")):
            self.assertEqual(self.gone(), [])

    def test_only_so_many_tickets_are_read_a_tick(self):
        with mock.patch.object(self.gh, "issue", return_value={"state": "closed"}) as asked:
            self.assertEqual(len(self.gone(*[{"issue": 100 + n} for n in range(30)])), planner.FORGE_KEPT_READS)
        self.assertEqual(asked.call_count, planner.FORGE_KEPT_READS)


class TheDoctor(unittest.TestCase):
    def test_a_start_on_the_forge_is_not_a_run_lost_on_github(self):
        import doctor as doctor_script
        from agentlib import doctor as checks
        at = NOW - timedelta(minutes=checks.LOST_AFTER_MINUTES + 30)
        forge = PlansThem.a_line(self, at=markers.iso(at))
        github = fx.started("app", 8, at=markers.iso(at))
        reader = mock.Mock(control_repo="control", now=NOW)
        reader.ledger.return_value = [forge, github]
        reader.window_runs.return_value = [fx.run("tick", "completed", fx.ago(hours=20))]
        found = doctor_script.Collector.lost_starts(reader)
        self.assertEqual([lost["issue"] for lost in found], [8])


if __name__ == "__main__":
    unittest.main()
