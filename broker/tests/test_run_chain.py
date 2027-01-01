"""A ghost's run on the lab forge as a chain of runs: the broker's side
(runchain.py, runfiles.py; docs/security.md, "A run as a chain of runs").

The session store is a stand-in here that says what it is told to say, and
keeps what it was asked: the rows themselves are tested on a real Postgres
(sessions/tests/test_run_chain.py). What these tests hold:

  * who may call each route: the tick `start` and `show`, one file and account
    a start by hand, a home run its own chain's, and nobody a step the table
    does not have (`Routes`, `Hand`, `Home`);
  * what a home run's first job leaves is taken once, by the one job it named,
    within its time (`Take`);
  * a room run is registered and claimed as the step it was started for and no
    other, and what it gets is that step's (`Room`);
  * no start is lost and none is made twice when the forge's or the store's
    answer is (`Keeps`);
  * a file is taken whole, with the hash that was said, or not at all; a
    large one never takes a small one's place (`Streams`);
  * without the configuration nothing changes (`Off`).

Run: python3 -m unittest discover -s broker/tests -v
"""

import dataclasses
import hashlib
import http.client
import http.server
import dataclasses
import json
import os
import socket
import sys
import threading
import time
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions"))        # the real store's rules of what may be asked

import broker  # noqa: E402
import chainrows  # noqa: E402
import forgeruns  # noqa: E402
import forgestart  # noqa: E402
import runchain  # noqa: E402
import runfiles  # noqa: E402
import test_broker  # noqa: E402
from test_broker import sign  # noqa: E402
from test_forge_identity import FORGE, REPO, configured  # noqa: E402
from test_forge_identity import run as forge_run  # noqa: E402
from test_forge_runs import ROOM, RunCase, setUpModule  # noqa: E402,F401
from test_ledger_write import writer  # noqa: E402

START = "st-" + "a" * 32
FILES_URL = "http://agent-broker.example.svc.cluster.local:8093/v1/run/files"
HAND = ".forgejo/workflows/canary-start.yml"
CONFIG = {"businesses": {"example": {"homes": [REPO], "room": ROOM, "kinds": ["work"]}}, "files_url": FILES_URL,
          "storage": {"endpoint": "http://127.0.0.1:9000", "bucket": "agent-runs-example"}}
AT = {"start": START, "step": "prepare", "try": "1"}
GRANT = "g" * 43
REAL_JOB_OF = forgeruns.job_of


def files_of(place: str, kinds=("work",)) -> list:
    return sorted({f".forgejo/workflows/{s.on(machine).workflow}" for kind in kinds for s in runchain.CHAINS[kind].steps.values() if s.place == place
                   for machine in (None, runchain.ARM64)})


def chain_config(**business) -> runchain.ChainConfig:
    data = json.loads(json.dumps(CONFIG))
    data["businesses"]["example"].update(business)
    return runchain.parse_chain_config(json.dumps(data), {"example"})


def sha(text) -> str:
    return hashlib.sha256(text if isinstance(text, bytes) else text.encode()).hexdigest()


class Store:
    """`says[do]`: the answer, or a function of the ask, or a list of them in turn; None: no answer came."""

    def __init__(self):
        self.says, self.asked = {}, []

    def __call__(self, method, path, business, body):
        assert (method, path, business) == ("POST", "/v1/chain", "example")
        # What the real store would refuse, this one does too.
        assert chainrows.check(json.loads(json.dumps(body))) is not None, body
        self.asked.append(body)
        answer = self.says.get(body["do"], {"result": "kept"})
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(body)
        return (0, None) if answer is None else (200, {"schema": 1, **answer})

    def last(self, do) -> dict:
        return [a for a in self.asked if a["do"] == do][-1]

    def count(self, do) -> int:
        return len([a for a in self.asked if a["do"] == do])


class Look:
    def __init__(self):
        self.states, self.starters, self.found, self.lab = {}, {}, ("", "not_there"), True

    def state(self, business, repository, run):
        return self.states.get(run, "going")

    def starter(self, business, repository, run):
        return self.starters.get(run)

    def labelled(self, business, repository, issue, label):
        self.asked_for = (repository, issue, label)
        return self.lab

    def find(self, business, repository, workflow, inputs, since, earlier):
        self.wanted, self.earlier = (repository, workflow, inputs), earlier
        return self.found


def home_run(file="work.yml", **changes) -> dict:
    path = f".forgejo/workflows/{file}"
    return forge_run(**{**dict(workflow_ref=f"{REPO}/{path}@refs/heads/main"), **changes})


class ChainCase(RunCase):
    hand: dict = {}
    kinds: tuple = ("work",)

    def setUp(self):
        super().setUp()
        forge = json.loads(json.dumps(FORGE))
        forge["model_repositories"] = [ROOM]
        forge["repositories"] = [
            {"repository": REPO, "branch": "main", "routes": {"chain": files_of("home", self.kinds), "chain_start": [".forgejo/workflows/tick.yml"],
                                                                  "chain_show": [".forgejo/workflows/schedule.yml"]}},
            {"repository": ROOM, "branch": "main", "routes": {"ticket": files_of("room", self.kinds)}}]
        settings = configured(forge)
        settings["businesses"]["example"]["workflows"][".github/workflows/work.yml"] = ["author", "author-gpt", "author-local", "review-gate", "second-review"]
        settings["businesses"]["example"]["workflows"][".github/workflows/review.yml"] = ["review", "review-gate"]
        self.settings = broker.parse_config(json.dumps(settings))
        self.tick_of("forge")
        self.rows, self.look, self.woken = Store(), Look(), []
        self.broker.run_chain = runchain.RunChain(chain_config(kinds=list(self.kinds), **self.hand), self.rows, lambda **f: self.lines.append(f), lambda: self.woken.append(1), self.look,
                                                  clock=lambda: self.now)
        self.ended = []
        self.broker.run_chain.ended = lambda *a: self.ended.append(a)
        self.broker.run_chain.within = self.broker._chain_within        # as `run_chain_for` sets it
        self.is_step("prepare", "work.yml")

    def chain(self, what, body, claims=None, raw=False):
        """`claims`: of an identity token; or a grant, as it is. Each token is another's: one counts once."""
        if isinstance(claims, dict):
            self.tokens = getattr(self, "tokens", 0) + 1
            claims = {**claims, **({} if "iat" in claims and claims["iat"] != test_broker.NOW - 5 else {"iat": test_broker.NOW - 200 + self.tokens})}
        token = sign(claims, key="forge", kid="forge-1") if isinstance(claims, dict) else claims
        headers = {"authorization": f"Bearer {token}"} if token else {}
        return self.broker.handle("POST", f"/v1/chain/{what}", headers, "192.0.2.9", body if raw else json.dumps(body).encode())[:2]

    def tick_of(self, side):
        """Whose tick counts (test_tick_switch.py has the switch itself)."""
        self.broker.settings = self.settings = dataclasses.replace(
            self.settings, businesses=tuple(dataclasses.replace(b, tick=broker.ticks.Switch(side)) for b in self.settings.businesses))

    def is_step(self, step, file, run="41", on=True, name="work app#7", about=None):
        tie = {"start": START, "step": step, "try": 1, "workflow": file, "repository": REPO, "name": name, "about": {"repo": "app", "issue": "7"} if about is None else about}
        self.rows.says["runs"] = lambda ask: {"runs": {n: tie if n == run else None for n in ask["runs"]}}
        self.rows.says["holder"] = lambda ask: {"start": START, "step": step, "try": 1, "run": run, "on": on} if ask["grant"] == sha(GRANT) else {"refused": "no_grant"}

    def reason(self) -> str:
        return [line for line in self.lines if str(line.get("event")).startswith("chain_")][-1]["reason"]


BEGIN = {"schema": 1, "start": START, "kind": "work", "name": "work app#7", "words": {"repo": "app", "issue": "7"}}


class Routes(ChainCase):
    def test_the_tick_begins_a_chain_from_github_and_from_the_forge(self):
        self.rows.says["begin"] = {"result": "begun"}
        github = writer(".github/workflows/tick.yml")
        github["workflow_ref"] = github["job_workflow_ref"] = writer()["workflow_ref"].replace("work.yml", "tick.yml")
        for claims, home in ((home_run("tick.yml"), REPO), ):
            self.assertEqual(self.chain("start", BEGIN, claims), (200, {"schema": 1, "result": "begun"}), self.lines[-1])
            asked = self.rows.last("begin")
            self.assertEqual((asked["home"], asked["step"], asked["else"], asked["words"]), (home, "prepare", "finish", BEGIN["words"]))
        self.assertEqual(self.woken, [1])
        # GitHub's tick names a control repository on GitHub, which is no home of a chain here: said, never begun.
        self.tick_of("github")
        self.assertEqual(self.chain("start", BEGIN, sign(github)), (409, {"error": "not_there"}), self.lines[-1])

    def test_a_start_names_arm64_or_no_machine_and_its_steps_hear_it_beside_the_words(self):
        self.rows.says["begin"] = {"result": "begun"}
        words = {**BEGIN["words"], "machine": "arm64"}
        self.assertEqual(self.chain("start", {**BEGIN, "words": words}, home_run("tick.yml"))[0], 200, self.lines[-1])
        self.assertEqual(self.rows.last("begin")["words"], words)
        for wrong in ("amd64", "", "other", None, 1, ["arm64"]):
            self.assertEqual(self.chain("start", {**BEGIN, "words": {**words, "machine": wrong}}, home_run("tick.yml"))[0], 400, wrong)
        self.assertEqual(self.rows.count("begin"), 1)
        for said, told in ((words, {"words": BEGIN["words"], "machine": "arm64"}), (BEGIN["words"], {"words": BEGIN["words"]})):
            self.rows.says["open"] = {"kind": "work", "name": "work app#7", "words": said, "failed": None, "waited_seconds": 0, "steps": {}}
            _status, answer = self.broker.run_chain._open("example", "41", {"start": START, "step": "prepare", "try": 1})
            self.assertEqual({k: v for k, v in answer.items() if k in ("words", "machine")}, told, "a review's first step takes no word it doesn't know")

    def test_only_the_tick_that_counts_begins_chains_and_reads_them(self):
        """Both sides' ticks run for a while when the switch turns: each would begin a chain of its own for one ticket."""
        github = writer(".github/workflows/tick.yml")
        github["workflow_ref"] = github["job_workflow_ref"] = writer()["workflow_ref"].replace("work.yml", "tick.yml")
        for side, off, why in (("forge", lambda n: sign({**github, "jti": f"g{n}"}), "githubs_tick_is_off"), ("github", lambda n: home_run("tick.yml"), "forges_tick_is_off"),
                               ("shadow", lambda n: home_run("tick.yml"), "forges_tick_is_off")):
            self.tick_of(side)
            for n, (what, body) in enumerate((("start", BEGIN), ("show", {"schema": 1, "hours": 1}), ("kept", {"schema": 1, "letgo": [START]}))):
                status, answer = self.chain(what, body, off(n))
                self.assertEqual((status, answer["reason"], answer["switch"]), (403, why, side), self.lines[-1])
            self.rows.says["show"] = {"chains": [], "more": False, "kept": {"files": 0, "bytes": 0}}
            self.assertEqual(self.chain("show", {"schema": 1, "hours": 1}, home_run("schedule.yml"))[0], 200, "who only reads is no tick")
        self.assertEqual((self.rows.count("begin"), self.rows.count("letgo")), (0, 0))
        self.assertEqual(self.chain("open", {**AT, "job": "Work", "hold": {}}, home_run())[0], 200, "a chain that goes on asks as before")

    def test_only_the_tick_begins_one(self):
        for claims in (home_run(), home_run("work-finish.yml"), home_run("other.yml"), home_run("tick.yml", actor="forgejo-actions"), home_run("tick.yml", ref="refs/heads/x"),
                       home_run("tick.yml", actor="someone"),
                       forge_run(repository=ROOM, sub=f"repo:{ROOM}:ref:refs/heads/main", workflow_ref=f"{ROOM}/.forgejo/workflows/work.yml@refs/heads/main")):
            self.assertEqual(self.chain("start", BEGIN, claims)[0], 403, claims)
        self.is_step("finish", "work-finish.yml")
        for what in ("start", "open"):
            self.assertEqual(self.chain(what, BEGIN, GRANT)[0], 403, "a grant begins nothing")
        self.assertEqual(self.rows.asked, [])
        self.assertEqual(self.chain("show", {"schema": 1, "hours": 1}, GRANT)[0], 403, "and shows nothing to a file that isn't listed for it")
        self.assertEqual({ask["do"] for ask in self.rows.asked}, {"holder", "runs"}, "whose grant it is, and no list")

    def test_what_a_start_must_say(self):
        for bad in ({"schema": 2}, {"start": "x"}, {"name": ""}, {"name": "a\nb"}, {"words": []}, {"words": {"x": "y" * 13000}}, {"more": 1}):
            self.assertEqual(self.chain("start", {**BEGIN, **bad}, home_run("tick.yml"))[0], 400, bad)
        self.assertEqual(self.chain("start", {**BEGIN, "kind": "other"}, home_run("tick.yml", run_id="77")), (409, {"error": "not_there"}))
        self.assertEqual(self.chain("start", b"{", home_run("tick.yml", run_id="78"), raw=True)[0], 400)
        self.assertEqual(self.rows.asked, [])

    def test_no_answer_of_the_store_is_said_as_such(self):
        self.rows.says["begin"] = None
        self.assertEqual(self.chain("start", BEGIN, home_run("tick.yml"))[0], 503)
        self.rows.says["holder"] = None
        self.assertEqual(self.chain("end", {"to": "stop"}, GRANT)[0], 503)
        self.rows.says["show"] = {"chains": [], "more": True, "kept": {}}
        self.assertEqual(self.chain("show", {"schema": 1, "hours": 0}, home_run("tick.yml", run_id="78"))[0], 503)

    def test_the_tick_reads_all_or_a_page(self):
        step = {"step": "agent", "state": "started", "try": 1, "run": "90", "why": None, "since": "x"}
        self.rows.says["show"] = {"chains": [{"start": START, "steps": [step, {**step, "run": None}]}], "more": True, "kept": {}}
        status, answer = self.chain("show", {"schema": 1, "hours": 360, "kind": "work", "before": None}, home_run("tick.yml"))
        self.assertEqual((status, answer["more"], [s["run"] for s in answer["chains"][0]["steps"]]), (200, True, [90, None]))
        self.assertEqual({k: self.rows.last("show")[k] for k in ("kind", "hours", "before", "home")}, {"kind": "work", "hours": 360, "before": None, "home": REPO})
        self.rows.says["show"] = {"refused": "unknown_start"}
        self.assertEqual(self.chain("show", {"schema": 1, "hours": 1, "before": START}, home_run("tick.yml")), (409, {"error": "unknown_start"}))
        for bad in ({"hours": 361}, {"hours": True}, {"kind": "Work"}, {"kind": 1}, {"before": "x"}, {"home": REPO}):
            self.assertEqual(self.chain("show", {"schema": 1, "hours": 1, **bad}, home_run("tick.yml"))[0], 400, bad)

    def test_the_doctor_s_file_reads_and_begins_nothing(self):
        self.rows.says["show"] = {"chains": [], "more": False, "kept": {}}
        self.assertEqual(self.chain("show", {"schema": 1, "hours": 360, "before": None}, home_run("schedule.yml"))[0], 200, self.lines[-1])
        for what in ("start", "open"):
            self.assertEqual((self.chain(what, BEGIN, home_run("schedule.yml"))[0], self.reason()), (403, "wrong_workflow"))
        self.assertEqual(self.chain("show", {"schema": 1, "hours": 1}, home_run("schedule.yml", actor="forgejo-actions"))[0], 403)
        self.assertEqual(self.chain("show", {"schema": 1, "hours": 1}, home_run("schedule-file.yml"))[0], 403)

    def test_a_token_counts_once(self):
        token = sign(home_run("tick.yml"), key="forge", kid="forge-1")
        self.rows.says["show"] = {"chains": [], "more": False, "kept": {}}
        self.assertEqual(self.chain("show", {"schema": 1, "hours": 5}, token), (200, {"schema": 1, "chains": []}))
        self.assertEqual(self.rows.last("show")["home"], REPO)
        self.assertEqual((self.chain("show", {"schema": 1, "hours": 5}, token)[0], self.reason()), (403, "replayed_token"))


class Take(ChainCase):
    HOLD = {**AT, "job": "Work", "hold": {"ledger": "pass-1", "clone": "pass-2"}}

    def setUp(self):
        super().setUp()
        self.rows.says["open"] = {"words": {"repo": "app"}, "steps": {}}

    def take(self, job="Work", token=None, **more):
        body = {**AT, "run_id": "41", "run_attempt": "1", "job_token": token or self.forge.job(int(more.get("run_id", "41")), job), **more}
        with unittest.mock.patch.object(forgeruns, "job_of", self.job_of):
            return self.chain("take", body)

    def job_of(self, token, keys_url, repository, send=None):
        """The forge of test_forge_runs.py lists the room's jobs; here it is asked for the control repository's."""
        self.assertEqual(repository, REPO)
        return REAL_JOB_OF(token, keys_url, ROOM, send)

    def test_what_open_left_is_taken_by_work_with_its_grant(self):
        self.assertEqual(self.chain("open", self.HOLD, home_run()), (200, {"schema": 1, "held": True}), self.lines[-1])
        self.assertEqual(self.rows.count("open"), 0, "nothing is given yet, and nothing of it is written down")
        status, answer = self.take()
        self.assertEqual((status, answer["held"], answer["words"], answer["start"], answer["files_url"]), (200, self.HOLD["hold"], {"repo": "app"}, START, FILES_URL), self.lines[-1])
        asked = self.rows.last("open")
        self.assertEqual((asked["run"], asked["step"], asked["try"], asked["grant"]), ("41", "prepare", 1, sha(answer["grant"])))
        said = json.dumps(self.lines) + json.dumps(self.rows.asked)
        for secret in (answer["grant"], "pass-1", "pass-2"):
            self.assertNotIn(secret, said)

    def test_five_passes_of_the_longest_kind_go_through(self):
        five = {n: n * 200 for n in "abcde"}
        self.assertEqual(self.chain("open", {**self.HOLD, "hold": five}, home_run()), (200, {"schema": 1, "held": True}), self.lines[-1])
        self.assertEqual(self.take()[1]["held"], five)

    def test_it_is_given_once_even_when_the_answer_broke_off(self):
        self.chain("open", self.HOLD, home_run())
        self.assertEqual(self.take()[0], 200)
        self.assertEqual((self.take(), self.reason()), ((409, {"error": "not_held"}), "given_before"))
        self.assertEqual(self.chain("open", self.HOLD, home_run()), (409, {"error": "not_held"}), "and is not left again")
        self.assertEqual(self.rows.count("open"), 1)

    def test_nobody_else_takes_it(self):
        self.chain("open", self.HOLD, home_run())
        for more, why in (({"job": "Open"}, "another_job"), ({"job": "work"}, "another_job"), ({"token": self.forge.job(42, "Work")}, "another_job"), ({"run_id": "42"}, "never_held"),
                          ({"token": self.forge.job(41, "Work", "forged")}, "job_check_unavailable"), ({"step": "finish"}, "another_step"), ({"try": "2"}, "another_step")):
            self.assertEqual((self.take(**more)[0], self.reason()), (503 if why == "job_check_unavailable" else 409, why), more)
        for more in ({"run_attempt": "2"}, {"run_id": 41}, {"more": 1}):
            self.assertEqual(self.take(**more)[0], 400, more)
        self.assertEqual(self.take()[0], 200, "and none of that spent it")

    def test_it_waits_fifteen_minutes(self):
        self.chain("open", self.HOLD, home_run())
        self.now += 15 * 60 - 1
        self.rows.says["open"] = None
        self.assertEqual((self.take()[0], self.reason()), (503, "store_unavailable"))
        self.rows.says["open"] = {"words": {}, "steps": {}}
        self.now += 1
        self.assertEqual((self.take()[0], self.reason()), (409, "too_late"))

    def test_a_store_that_was_away_has_spent_nothing(self):
        self.chain("open", self.HOLD, home_run())
        self.rows.says["open"] = [None, {"words": {}, "steps": {}}]
        self.assertEqual(self.take()[0], 503)
        self.assertEqual(self.take()[1]["held"], self.HOLD["hold"])

    def test_of_two_at_once_one_gets_it(self):
        self.chain("open", self.HOLD, home_run())
        inside, go = threading.Event(), threading.Event()

        def slow(_ask):
            inside.set()
            go.wait(5)
            return {"words": {}, "steps": {}}
        self.rows.says["open"] = slow
        found = []
        first = threading.Thread(target=lambda: found.append(self.broker.run_chain.take({**AT, "run_id": "41", "run_attempt": "1", "job_token": "x"}, lambda *_: (("41", "Work"), None))[0][0]))
        first.start()
        inside.wait(5)
        self.assertEqual(self.broker.run_chain.take({**AT, "run_id": "41", "run_attempt": "1", "job_token": "x"}, lambda *_: (("41", "Work"), None)), (runchain.NOT_HELD, "given_before"))
        go.set()
        first.join(5)
        self.assertEqual(found, [200])

    def test_open_is_for_the_run_s_own_step_in_its_first_attempt(self):
        for bad in ({"step": "finish"}, {"try": "2"}, {"start": "st-" + "b" * 32}):
            self.assertEqual(self.chain("open", {**self.HOLD, **bad}, home_run())[0], 403, bad)
        self.assertEqual(self.chain("open", self.HOLD, home_run(run_attempt="2"))[0], 403)
        self.assertEqual(self.chain("open", self.HOLD, home_run(run_id="42")), (503, {"error": "not_yet"}))
        for bad in ({"job": "Other"}, {"hold": {"A": "x"}}, {"hold": {"a": ""}}, {"hold": {"a": "x" * 201}}, {"hold": {"a": "x\n"}}, {"hold": {n: "x" for n in "abcdef"}}, {"hold": None}):
            self.assertEqual(self.chain("open", {**self.HOLD, **bad}, home_run())[0], 400, bad)
        self.assertEqual(self.chain("open", self.HOLD, home_run("tick.yml"))[0], 403)
        self.assertEqual((self.take()[0], self.reason()), (409, "never_held"))


class Home(ChainCase):
    def test_what_the_store_refuses_is_said_by_name_or_not_at_all(self):
        for why, expected in (("old_try", 409), ("another_run", 409), ("unknown_run", 503), ("no_grant", 403), ("another_ticket", 403), ("another_step", 403)):
            self.rows.says["end"] = {"refused": why}
            status, answer = self.chain("end", {"to": "stop"}, GRANT)
            self.assertEqual((status, answer["error"]), (expected, why if expected == 409 else "not_yet" if expected == 503 else "forbidden"))

    def test_only_a_grant_of_a_try_that_goes_on(self):
        for what in ("ask", "end", "earlier"):
            for bearer in (None, "x" * 43, "short", home_run()):
                self.assertEqual(self.chain(what, {"to": "stop"}, bearer)[0], 403, (what, bearer))
        self.assertEqual({a["do"] for a in self.rows.asked}, {"holder"})

    def test_a_step_that_is_done_can_only_be_told_the_same_again(self):
        self.is_step("prepare", "work.yml", on=False)
        self.rows.says["end"] = {"result": "same"}
        self.assertEqual(self.chain("end", {"to": "stop"}, GRANT)[0], 200)
        self.assertEqual(self.chain("earlier", {"earlier": "st-" + "e" * 32}, GRANT)[0], 403)
        self.assertEqual(self.broker.run_chain.holder("example", GRANT), (None, runchain.FORBIDDEN))
        self.assertEqual((self.rows.count("end"), self.rows.count("earlier")), (1, 0))

    def test_whose_a_grant_is(self):
        found, _ = self.broker.run_chain.holder("example", GRANT)
        self.assertEqual({k: found[k] for k in ("start", "step", "try", "run", "workflow", "repository", "about")},
                         {"start": START, "step": "prepare", "try": 1, "run": "41", "workflow": "work.yml", "repository": REPO, "about": {"repo": "app", "issue": "7"}})
        self.assertEqual(self.broker.run_chain.holder("example", "x" * 43), (None, runchain.FORBIDDEN))
        self.assertEqual(self.broker.run_chain.holder("example", "x\n"), (None, runchain.FORBIDDEN))
        self.rows.says["holder"] = None
        self.assertEqual(self.broker.run_chain.holder("example", GRANT), (None, runchain.UNAVAILABLE))

    def test_an_earlier_chain_s_results(self):
        self.rows.says["earlier"] = {"files": {"agent": {}}}
        earlier = "st-" + "e" * 32
        status, answer = self.chain("earlier", {"earlier": earlier}, GRANT)
        self.assertEqual((status, answer["start"], self.rows.last("earlier")["earlier"], self.rows.last("earlier")["grant"]), (200, earlier, earlier, sha(answer["grant"])))
        self.rows.says["earlier"] = {"start": earlier, "files": {"agent": {}}}
        status, answer = self.chain("earlier", {"earlier": {"run": "77"}}, GRANT)
        self.assertEqual((status, answer["start"], self.rows.last("earlier")["earlier"]), (200, earlier, "77"))
        for bad in ("x", "77", {"run": earlier}, {"run": 77}, {"run": "77", "more": 1}, {}, None):
            self.assertEqual(self.chain("earlier", {"earlier": bad}, GRANT)[0], 400, bad)

    ASK = {"step": "agent", "purpose": "author", "account": 1, "issue": 7, "files": {"in": {"sha256": sha("x"), "bytes": 5}}}

    def test_a_home_run_asks_for_what_the_table_has_next(self):
        self.rows.says["ask"] = {"step": "agent", "try": 1, "state": "asked", "send": ["in"]}
        status, answer = self.chain("ask", self.ASK, GRANT)
        asked = self.rows.last("ask")
        self.assertEqual((status, answer["send"], sha(answer["grant"])), (200, ["in"], asked["grant"]))
        self.assertEqual((asked["by"], asked["by_try"], asked["run"], asked["place"], asked["then"], asked["else"]), ("prepare", 1, "41", "room", "verify", "finish"))
        self.assertEqual(asked["words"], {"purpose": "author", "account": 1, "issue": 7})
        self.assertEqual(self.woken, [])
        self.rows.says["ask"] = {"step": "agent", "try": 1, "state": "ready", "send": []}
        self.assertIsNone(self.chain("ask", self.ASK, GRANT)[1]["grant"])
        self.assertEqual(self.woken, [1])

    def test_no_other_step_purpose_or_word_can_be_asked_for(self):
        for bad, status in (({"step": "gate"}, 403), ({"step": "verify"}, 403), ({"step": "nope"}, 403), ({"step": 1}, 403), ({"purpose": "second-review"}, 403),
                                                ({"purpose": "tests"}, 403), ({"start": START}, 400), ({"job": "Other"}, 400), ({"account": 0}, 400), ({"account": "1"}, 400),
                                                ({"account": True}, 400), ({"files": {"out": {"sha256": sha("x"), "bytes": 5}}}, 400), ({"files": {"in": {"from": "../x"}}}, 400),
                                                ({"files": {"in": {"sha256": sha("x"), "bytes": 5, "key": "k"}}}, 400), ({"files": []}, 400)):
            self.assertEqual(self.chain("ask", {**self.ASK, **bad}, GRANT)[0], status, bad)
        self.assertEqual(self.rows.count("ask"), 0)

    def test_a_file_that_is_too_big_is_refused_with_its_size(self):
        most = runchain.MAX_IN_BYTES
        self.assertEqual(self.chain("ask", {**self.ASK, "files": {"in": {"sha256": sha("x"), "bytes": most}, "more": {"sha256": sha("y"), "bytes": 1}}}, GRANT),
                         (413, {"error": "too_big", "bytes": most + 1, "limit": most}))
        self.assertEqual(self.rows.count("ask"), 0)

    def test_files_of_an_earlier_step_go_on_by_name(self):
        self.is_step("verify", "work-verify.yml")
        self.rows.says["ask"] = {"step": "tests", "try": 1, "state": "ready", "send": []}
        body = {"step": "tests", "purpose": "tests", "files": {"in": {"from": "agent/in"}, "change": {"from": "agent/out"}}}
        self.assertEqual(self.chain("ask", body, GRANT)[0], 200, self.lines[-1])
        self.assertEqual(self.rows.last("ask")["files"], {"in": {"from": "agent/in/in"}, "change": {"from": "agent/out/out"}})
        self.assertEqual(self.chain("ask", {**body, "account": 1}, GRANT)[0], 400, "a run of files alone has no account")

    def test_an_end_keeps_the_models_work_and_says_so(self):
        self.is_step("finish", "work-finish.yml")
        for said, word in (({"kept": True, "until": "2027-01-05T00:00:00Z", "bytes": 9}, "work_kept"), ({"kept": False, "why": "too_big", "bytes": 99, "limit": 9}, "work_not_kept")):
            self.rows.says["end"] = {"result": "over", "keep": said}
            self.assertEqual(self.chain("end", {"to": "over", "keep": True}, GRANT), (200, {"schema": 1, "result": "over", "keep": said}))
            self.assertEqual(self.rows.last("end")["keep"], ["agent", "agent-lab"], "whichever of them this chain had")
            line = next(entry for entry in reversed(self.lines) if entry.get("event") == "run_chain")
            self.assertEqual((line["result"], line["start"], line["bytes"], line.get("why")), (word, START, said["bytes"], said.get("why")))
        for bad in ({"to": "stop", "keep": True}, {"to": "over", "keep": False}, {"to": "over", "keep": ["agent"]}):
            self.assertEqual(self.chain("end", bad, GRANT)[0], 400, bad)
        self.rows.says["end"] = {"result": "over"}
        self.chain("end", {"to": "over"}, GRANT)
        self.assertNotIn("keep", self.rows.last("end"))

    def test_the_tick_reads_whose_work_is_kept_and_lets_it_go(self):
        self.rows.says["keeps"], self.rows.says["letgo"] = {"keeps": [{"start": START}]}, {"gone": [START]}
        self.assertEqual(self.chain("kept", {"schema": 1}, home_run("tick.yml")), (200, {"schema": 1, "keeps": [{"start": START}]}))
        self.assertEqual(self.rows.last("keeps")["home"], REPO)
        self.assertEqual(self.chain("kept", {"schema": 1, "letgo": [START]}, home_run("tick.yml")), (200, {"schema": 1, "gone": [START]}))
        self.assertEqual((self.rows.last("letgo")["home"], self.rows.last("letgo")["starts"], self.rows.last("letgo")["ticket"]), (REPO, [START], None))
        for bad in ({}, {"schema": 1, "letgo": []}, {"schema": 1, "letgo": "all"}, {"schema": 1, "letgo": ["st-1"]}, {"schema": 1, "home": REPO}):
            self.assertEqual(self.chain("kept", bad, home_run("tick.yml"))[0], 400, bad)
        self.assertEqual((self.chain("kept", {"schema": 1}, home_run())[0], self.chain("kept", {"schema": 1}, GRANT)[0]), (403, 403), "a chain's own run is no planner")

    def test_a_run_ends_its_chain_only_where_the_table_says(self):
        self.rows.says["end"] = {"result": "over"}
        self.assertEqual(self.chain("end", {"to": "stop", "why": "Nothing to DO!"}, GRANT)[0], 200)
        self.assertEqual((self.rows.last("end")["why"], self.rows.last("end")["next"]), ("nothing to do", None))
        self.assertEqual(self.ended, [("example", "41", "prepare")])
        self.assertEqual(self.chain("end", {"to": "over"}, GRANT)[0], 403)
        self.is_step("finish", "work-finish.yml")
        self.assertEqual(self.chain("end", {"to": "over"}, GRANT)[0], 200)
        self.assertEqual(self.chain("end", {"to": "stop"}, GRANT)[0], 403)
        for bad in ({"to": "gate"}, {}, {"to": "over", "step": "finish"}, {"to": "over", "why": 1}, []):
            self.assertEqual(self.chain("end", bad, GRANT)[0], 400, bad)

    def test_the_last_step_hands_the_next_round_over(self):
        self.rows.says["end"] = {"result": "over"}
        again = {"start": "st-" + "c" * 32, "name": "work app#7 fix", "words": {"repo": "app", "issue": "7", "round": "2"}}
        self.assertEqual(self.chain("end", {"to": "over", "next": again}, GRANT)[0], 403, "only the last step")
        self.is_step("finish", "work-finish.yml")
        self.assertEqual(self.chain("end", {"to": "over", "next": again}, GRANT)[0], 200)
        self.assertEqual(self.rows.last("end")["next"], {**again, "step": "prepare", "else": "finish"})
        for bad in ({**again, "kind": "work"}, {**again, "start": "x"}, {**again, "words": 1}, {"start": again["start"]}, "x"):
            self.assertEqual(self.chain("end", {"to": "over", "next": bad}, GRANT)[0], 400, bad)
        self.assertEqual(self.chain("end", {"to": "stop", "next": again}, GRANT)[0], 400)
        self.assertEqual(self.rows.count("end"), 1)

    def test_a_stop_leaves_words_for_the_last_step(self):
        self.rows.says["end"] = {"result": "stopped"}
        self.assertEqual(self.chain("end", {"to": "stop"}, GRANT)[0], 200)
        self.assertNotIn("words", self.rows.last("end"), "a store that knows none is asked as before")
        self.assertEqual(self.chain("end", {"to": "stop", "words": {"state": "blocked"}}, GRANT)[0], 200)
        self.assertEqual(self.rows.last("end")["words"], {"state": "blocked"})
        for bad in ({"to": "stop", "words": {"x": "y" * runchain.MAX_WORDS}}, {"to": "stop", "words": None}, {"to": "over", "words": {}}, {"to": "wait", "for": None, "seconds": 60, "words": {}}):
            self.assertEqual(self.chain("end", bad, GRANT)[0], 400, bad)

    def test_a_home_run_waits_without_a_runner(self):
        self.rows.says["wait"] = [{"result": "waits"}, {"refused": "waited_long"}]
        commit = "example-forge/app@" + "c" * 40
        self.assertEqual(self.chain("end", {"to": "wait", "for": commit, "seconds": 180}, GRANT), (200, {"schema": 1, "result": "waits"}))
        self.assertEqual({k: self.rows.last("wait")[k] for k in ("for", "seconds", "run", "step", "try")}, {"for": commit, "seconds": 180, "run": "41", "step": "prepare", "try": 1})
        self.assertEqual(self.ended, [("example", "41", "prepare")])
        self.assertEqual(self.chain("end", {"to": "wait", "for": None, "seconds": 180}, GRANT), (409, {"error": "waited_long"}))
        for bad in ({"for": "app"}, {"seconds": 5}, {"seconds": 3600}, {"seconds": True}, {"why": "x"}):
            self.assertEqual(self.chain("end", {"to": "wait", "for": commit, "seconds": 180, **bad}, GRANT)[0], 400, bad)
        self.rows.says["woke"], self.woken[:] = {"woken": 1}, []
        self.assertTrue(self.broker.run_chain.checks_done("example", ["example-forge/app"], "c" * 40))
        self.assertEqual((self.rows.count("woke"), self.woken), (0, [1]), "the webhook waits for no store: the keeper tells it")
        self.broker.run_chain.tell_checks("example")
        self.assertEqual(self.rows.last("woke")["for"], commit)

    def test_checks_that_ended_while_the_step_was_looking_wake_it_once(self):
        self.rows.says.update(wait={"result": "waits"}, woke={"woken": 0})
        chain, wait = self.broker.run_chain, {"to": "wait", "for": "example-forge/app@" + "c" * 40, "seconds": 180}

        def told() -> list:
            before = self.rows.count("woke")
            chain.tell_checks("example")
            return [a["for"] for a in self.rows.asked if a["do"] == "woke"][before:]

        def ended(*names):
            return chain.checks_done("example", names or ["example-forge/app"], "c" * 40)
        self.assertTrue(ended("example-forge/app", "example/app"))
        self.assertEqual(told(), [wait["for"], "example/app@" + "c" * 40])
        self.assertEqual(told(), [], "nobody waited")
        self.chain("end", {**wait, "for": "example-forge/app@" + "d" * 40}, GRANT)
        self.assertEqual(told(), [], "another commit's")
        self.chain("end", wait, GRANT)
        self.rows.says["woke"] = {"woken": 1}
        self.assertEqual(told(), [wait["for"]])
        self.chain("end", wait, GRANT)
        self.assertEqual(told(), [], "once, or it would never wait")
        ended()
        self.assertEqual(told(), [wait["for"]])
        self.chain("end", wait, GRANT)
        self.assertEqual(told(), [], "one that woke somebody is used up")
        self.rows.says["woke"] = {"woken": 0}
        ended()
        told()
        self.now += runchain.CHECKS_KEPT_SECONDS + 1
        self.chain("end", wait, GRANT)
        self.assertEqual(told(), [], "long ago: the step saw it itself")
        self.rows.says["woke"] = None
        ended()
        self.assertEqual((len(told()), told()), (1, []), "no answer is no harm: the step looks again at its time")
        self.assertFalse(chain.checks_done("example", ["no name"], "c" * 40))
        self.assertFalse(chain.checks_done("another", ["example-forge/app"], "c" * 40))
        for n in range(runchain.MOST_CHECKS_KEPT + 5):
            last = chain.checks_done("example", ["example-forge/app"], f"{n:040x}")
        self.assertFalse(last)

    def test_a_word_that_is_used_up_wakes_nobody_twice(self):
        chain, name = self.broker.run_chain, "example-forge/app@" + "c" * 40

        def woke(_ask):                         # the step woken by it waits again before the store's answer is here
            chain._missed("example", name)
            return {"woken": 1}
        self.rows.says["woke"] = woke
        chain.checks_done("example", ["example-forge/app"], "c" * 40)
        chain.tell_checks("example")
        chain.tell_checks("example")
        self.assertEqual(self.rows.count("woke"), 1)

    def test_many_words_at_once_hold_no_start_up(self):
        def slow(_ask):
            self.now += 0.9
            return {"woken": 0}
        self.rows.says["woke"] = slow
        for n in range(8):
            self.broker.run_chain.checks_done("example", ["example-forge/app"], f"{n:040x}")
        for told, again in ((3, True), (6, True), (8, False)):
            self.woken.clear()
            self.broker.run_chain.tell_checks("example")
            self.assertEqual((self.rows.count("woke"), bool(self.woken)), (told, again))

    def test_a_chain_s_own_runs_are_nobody_s_checks(self):
        done = lambda repository, workflow: self.broker.run_chain.checks_done("example", [repository], "c" * 40, (repository, workflow))  # noqa: E731
        self.assertEqual([done(REPO, "work-verify.yml"), done(ROOM.upper(), "gate.yml"), done(REPO, "ci.yml"), done("example-forge/app", "work-verify.yml"), done(REPO, "gate.yml")],
                         [False, False, True, True, True], "a file of the room's name in the control repository is its own")

    def test_the_keeper_tells_the_store_which_checks_ended_before_it_starts_what_is_due(self):
        self.rows.says.update(woke={"woken": 1}, take={"steps": []}, watch={"steps": []}, sweep={"keys": []})
        self.broker.run_chain.checks_done("example", ["example-forge/app"], "c" * 40)
        self.rows.asked.clear()
        runchain.Keeper(self.broker.run_chain, None, self.look, None, lambda **f: None).once()
        self.assertEqual([a["do"] for a in self.rows.asked][:2], ["woke", "take"])


class Hand(ChainCase):
    hand = {"hand_start": {"workflow": HAND, "actors": {"builder": 12}, "targets": ["sandbox"]}}

    def by(self, **changes) -> dict:
        return home_run("canary-start.yml", **{"actor": "builder", **changes})

    BODY = {**BEGIN, "words": {"repo": "sandbox", "issue": "7"}}

    def test_one_account_starts_one_target_by_hand(self):
        self.rows.says["begin"] = {"result": "begun"}
        self.look.starters["41"] = ("builder", 12)
        self.assertEqual(self.chain("start", self.BODY, self.by())[0], 200, self.lines[-1])
        self.tick_of("github")
        self.assertEqual(self.chain("start", self.BODY, self.by())[0], 200, "by hand it is nobody's tick")
        self.tick_of("forge")
        self.assertEqual(self.chain("start", {**self.BODY, "words": {"repo": "app"}}, self.by(iat=test_broker.NOW - 6))[0], 403)

    def test_nobody_else_and_nothing_else(self):
        self.look.starters.update({"41": ("builder", 13), "43": None})
        for claims, why, status in ((self.by(), "wrong_actor", 403), (self.by(run_id="43"), "forge_away", 503), (self.by(actor="other"), "wrong_actor", 403),
                                    (self.by(actor="forgejo-actions"), "started_by_a_job", 403), (self.by(event_name="push"), "wrong_event", 403),
                                    (home_run(actor="builder"), "wrong_workflow", 403), (self.by(ref="refs/heads/x"), "wrong_ref", 403)):
            self.assertEqual((self.chain("start", self.BODY, claims)[0], self.reason()), (status, why), claims)
        self.assertEqual(self.chain("show", {"schema": 1, "hours": 1}, self.by(run_id="44"))[0], 403)
        self.assertEqual(self.chain("open", {**AT, "job": "Work", "hold": {}}, self.by(run_id="45"))[0], 403)
        self.assertEqual(self.rows.asked, [])


class Lab(ChainCase):
    """A run that reads the lab: only for a listed repository's ticket that the tick said so of, and that has the label now."""
    hand = {"lab": {"example/app": 7}}
    ASK = {"step": "agent-lab", "purpose": "author", "account": 1, "issue": 7, "files": {}}

    def ticket(self, **about):
        self.is_step("prepare", "work.yml")
        says = self.rows.says["runs"]

        def runs(ask):
            found = says(ask)
            for tie in found["runs"].values():
                if tie:
                    tie["about"] = {"repo": "app", "issue": "7", **about}
            return found
        self.rows.says["runs"] = runs
        self.rows.says["ask"] = {"step": "agent-lab", "try": 1, "state": "ready", "send": []}

    def test_all_three_hold(self):
        self.ticket(lab="yes")
        self.assertEqual(self.chain("ask", self.ASK, GRANT)[0], 200)
        self.assertEqual(self.look.asked_for, ("example/app", "7", 7))
        self.assertEqual((self.rows.last("ask")["step"], self.rows.last("ask")["then"]), ("agent-lab", "verify"))

    def test_none_of_them_is_the_asker_s_word(self):
        for about in ({}, {"lab": "no"}, {"lab": True}, {"lab": "yes", "repo": "other"}, {"lab": "yes", "issue": "../7"}, {"lab": "yes", "repo": None}):
            self.ticket(**about)
            self.assertEqual(self.chain("ask", {**self.ASK}, GRANT), (409, {"error": "not_lab"}), about)
        self.assertEqual(self.chain("ask", {**self.ASK, "lab": "yes"}, GRANT), (409, {"error": "not_lab"}))
        self.ticket(lab="yes")
        self.look.lab = False
        self.assertEqual(self.chain("ask", self.ASK, GRANT), (409, {"error": "not_lab"}))
        self.look.lab = None
        self.assertEqual(self.chain("ask", self.ASK, GRANT)[0], 503, "the forge did not say: never a yes")
        self.assertEqual(self.rows.count("ask"), 0)

    def test_the_plain_step_is_for_every_chain_but_a_lab_tickets(self):
        for about, answer in (({}, 200), ({"lab": "no"}, 200), ({"lab": "yes"}, 409), ({"lab": "yes", "repo": "other"}, 409)):
            self.ticket(**about)
            status, said = self.chain("ask", {**self.ASK, "step": "agent"}, GRANT)
            self.assertEqual((status, said.get("error")), (answer, "lab_only" if answer == 409 else None), about)
        self.ticket(lab="yes")
        for label in (False, None):
            self.look.lab = label
            self.assertEqual(self.chain("ask", {**self.ASK, "step": "agent"}, GRANT), (409, {"error": "lab_only"}), "the label is off, or the forge did not say: still not without the lab")
        self.assertEqual(self.rows.count("ask"), 2)

    def test_a_lab_tickets_other_steps_go_on(self):
        self.is_step("verify", "work-verify.yml", about={"repo": "app", "issue": "7", "lab": "yes"})
        self.rows.says["ask"] = {"step": "gate", "try": 1, "state": "ready", "send": []}
        self.assertEqual(self.chain("ask", {"step": "gate", "purpose": "review-gate", "account": 1, "files": {}}, GRANT)[0], 200)

    def test_nobody_s_without_the_list(self):
        self.broker.run_chain.config = chain_config()
        self.ticket(lab="yes")
        self.assertEqual(self.chain("ask", self.ASK, GRANT), (409, {"error": "not_lab"}))

    def test_the_list_is_strict(self):
        for bad in ([], {"app": 7}, {"example/app": "7"}, {"example/app": True}, {"example/app": 0}, {"example/app": 1, "Other/App": 2}):
            with self.assertRaises(runchain.ChainConfigError, msg=bad):
                chain_config(lab=bad)


class Limited(ChainCase):
    """A second control repository, let in for some kinds of chain on some repositories and for nothing else (forgeid.py `may`),
    beside the business's own, which is as before."""
    TRIAL = f"{REPO.split('/')[0]}/trial-control"
    hand = {"homes": [REPO, TRIAL], "hand_start": {"workflow": HAND, "actors": {"builder": 12}, "targets": ["sandbox", "app"], "kinds": ["work"]}}
    ONLY = {"kinds": ["work"], "repositories": ["sandbox"]}
    OURS = {**BEGIN, "name": "work sandbox#7", "words": {"repo": "sandbox", "issue": "7"}}

    def setUp(self):
        super().setUp()
        self.limit(self.ONLY)
        self.broker.sessions = broker.SessionsRelay("http://sessions.sessions.svc.cluster.local:8080/v1/append", __file__)

    def limit(self, only):
        forge = json.loads(json.dumps(FORGE))
        files = files_of("home")
        files.append(".forgejo/workflows/desk.yml")                 # a file no chain has
        routes = {"chain": files, "ledger_pass": files, "chain_start": [".forgejo/workflows/tick.yml"]}
        forge["repositories"] = [{"repository": REPO, "branch": "main", "routes": routes}, {"repository": self.TRIAL, "branch": "main", "routes": routes, "only": only}]
        self.settings = broker.parse_config(json.dumps(configured(forge)))
        self.tick_of("forge")

    def run_of(self, file="work.yml", home="", ref="refs/heads/main", **changes) -> dict:
        home = home or self.TRIAL
        return home_run(file, **{**dict(repository=home, ref=ref, sub=f"repo:{home}:ref:{ref}", workflow_ref=f"{home}/.forgejo/workflows/{file}@{ref}"), **changes})

    def step(self, step, file, repo="sandbox", home=""):
        self.is_step(step, file)
        row = self.rows.says["runs"]
        self.rows.says["runs"] = lambda ask: {"runs": {n: tie and {**tie, "repository": home or self.TRIAL, "name": f"work {repo}#7", "about": {"repo": repo}} for n, tie in row(ask)["runs"].items()}}

    def test_it_begins_its_kinds_on_its_repositories(self):
        self.rows.says["begin"] = {"result": "begun"}
        self.look.starters["41"] = ("builder", 12)
        tick, hand = self.run_of("tick.yml"), self.run_of("canary-start.yml", actor="builder")
        for claims in (tick, hand):
            self.assertEqual(self.chain("start", self.OURS, claims)[0], 200, self.lines[-1])
            self.assertEqual(self.chain("start", {**self.OURS, "words": {"repo": "SandBox"}}, claims)[0], 200 if claims is tick else 403)
        asked = self.rows.count("begin")
        for claims in (tick, hand):
            for change in ({"words": {"repo": "app"}}, {"words": {}}, {"words": None}, {"words": {"repo": ["sandbox"]}}, {"kind": "review"}, {"kind": None}):
                self.assertEqual((self.chain("start", {**self.OURS, **change}, claims)[0], self.reason()), (403, "outside_its_limit"), change)
        self.limit({"kinds": ["review"], "repositories": ["sandbox"]})
        self.assertEqual((self.chain("start", self.OURS, tick)[0], self.reason()), (403, "outside_its_limit"), "of no kind it may start")
        clock = self.run_of("tick.yml", ref="main", event_name="schedule", actor="forgejo-actions", ref_type="")
        self.assertEqual((self.chain("start", self.OURS, clock)[0], self.reason()), (403, "wrong_event"), "nobody started it")
        self.assertEqual(self.rows.count("begin"), asked)
        # While GitHub's tick is the one that counts, a start by hand goes and is held to the limit; its own tick starts nothing.
        self.limit(self.ONLY)
        self.tick_of("github")
        self.assertEqual((self.chain("start", self.OURS, tick)[0], self.reason()), (403, "forges_tick_is_off"))
        self.assertEqual((self.chain("start", {**self.OURS, "words": {"repo": "app"}}, hand)[0], self.reason()), (403, "outside_its_limit"))
        self.assertEqual(self.rows.count("begin"), asked)
        self.assertEqual(self.chain("start", self.OURS, hand)[0], 200, self.lines[-1])
        self.limit(self.ONLY)
        # The business's own is held to nothing of it.
        for changes in ({}, {"words": {"repo": "app"}}):
            self.assertEqual(self.chain("start", {**self.OURS, **changes}, self.run_of("tick.yml", home=REPO))[0], 200)
        self.assertEqual(self.chain("start", self.OURS, {**clock, **{k: v.replace(self.TRIAL, REPO) for k, v in clock.items() if isinstance(v, str)}})[0], 200)

    def test_it_reads_an_earlier_round_of_its_own_ticket_and_nothing_else(self):
        """A round that goes on asks for the one before it by a run's number, and what that run was about is the store's word."""
        FIRST = {"start": "st-" + "e" * 32, "step": "finish", "try": 1, "name": "work sandbox#7", "workflow": "work-finish.yml", "repository": self.TRIAL, "about": {"repo": "sandbox", "issue": "7"}}
        earlier, asked = unittest.mock.Mock(return_value=(200, {"files": {}})), {"earlier": {"run": "30"}}

        def ask(body, first, about=None, home="", step="prepare", file="work.yml"):
            """(status, reason, did it reach the chain's own part)."""
            self.step(step, file, home=home)
            row = self.rows.says["runs"]
            self.rows.says["runs"] = lambda said: None if first == "away" else {"runs": {n: first if n == "30" else tie and {**tie, "about": about or {"repo": "sandbox", "issue": "7"}}
                                                                                          for n, tie in row(said)["runs"].items()}}
            if first == "away":
                holder = {"start": START, "step": step, "try": 1, "run": "41", "workflow": file, "repository": self.TRIAL, "about": {"repo": "sandbox", "issue": "7"}}
                with unittest.mock.patch.object(self.broker.run_chain, "holder", lambda *_a, **_k: (holder, None)):
                    return self.chain("earlier", body, GRANT)[0], self.reason(), earlier.called
            earlier.reset_mock()
            return self.chain("earlier", body, GRANT)[0], self.reason(), earlier.called
        no = (403, "outside_its_limit", False)
        with unittest.mock.patch.object(self.broker.run_chain, "earlier", earlier), unittest.mock.patch.dict(runchain.HOME_KINDS, {"review-report.yml": "review"}):
            self.assertEqual(ask(asked, FIRST), (200, "ok", True), "an earlier round of the same ticket")
            self.assertEqual(ask(asked, {**FIRST, "about": {"repo": "SandBox", "issue": "7", "subject": "item-1"}}), (200, "ok", True), "a start by hand may leave the subject out")
            for what, changes in (("another ticket", {"about": {"repo": "sandbox", "issue": "8"}}), ("another repository", {"about": {"repo": "app", "issue": "7"}}),
                                  ("another control repository", {"repository": REPO}), ("a chain of a kind outside the limit", {"workflow": "review-report.yml"}),
                                  ("a room's run", {"repository": ROOM, "workflow": "work.yml"}), ("a file of no chain", {"workflow": "tick.yml"}),
                                  ("no ticket", {"about": {"repo": "sandbox"}}), ("no word of it", {"about": None}), ("a ticket that is none", {"about": {"repo": "sandbox", "issue": 7}})):
                self.assertEqual(ask(asked, {**FIRST, **changes}), no, what)
            self.assertEqual(ask(asked, None), no, "a run the store doesn't know")
            self.assertEqual(ask(asked, "away")[::2], (503, False), "a store that doesn't answer is asked again")
            # By a start, or by anything that is no number: refused before the store is asked about it.
            for other in ("st-" + "e" * 32, {"run": 30}, {"run": "030"}, {"run": "30", "repo": "sandbox"}, {"start": FIRST["start"]}, ["30"], None):
                self.assertEqual(ask({"earlier": other}, FIRST), no, other)
                self.assertEqual(self.rows.last("runs")["runs"], ["41"], "only who asks was looked up")
            # What the run says about itself changes nothing.
            self.assertEqual(ask({**asked, "repo": "sandbox", "issue": "7"}, {**FIRST, "about": {"repo": "sandbox", "issue": "8"}}), no)
            # Its own chain: with no ticket, or outside the limit, it has no earlier round.
            for about in ({"repo": "sandbox"}, {"repo": "sandbox", "issue": "0"}, {"repo": "app", "issue": "7"}):
                self.assertEqual(ask(asked, {**FIRST, "about": about}, about=about), no, about)
            plane = {"repo": "sandbox", "issue": "0", "subject": "item-1"}
            self.assertEqual(ask(asked, {**FIRST, "about": plane}, about=plane), (200, "ok", True), "a ticket with no number has its subject")
            self.assertEqual(ask(asked, {**FIRST, "about": {**plane, "subject": "item-2"}}, about=plane), no)
            self.limit({"kinds": ["review"], "repositories": ["sandbox"]})
            self.assertEqual(ask(asked, FIRST), no, "of a kind it may no longer run")
            self.assertEqual(ask(asked, {**FIRST, "workflow": "review-report.yml"}), no, "nor is the ended one's kind enough")
            self.limit(self.ONLY)
            self.assertEqual(ask({"earlier": FIRST["start"]}, FIRST, home=REPO), (200, "ok", True), "the business's own is as before")

    def test_it_sees_no_list_of_chains_and_takes_its_own_runs(self):
        self.rows.says.update(show={"chains": [], "more": False}, earlier={"refused": "unknown_start"}, open={"kind": "work", "steps": {}})
        # The list says each chain's name and not which repository it was about.
        self.assertEqual((self.chain("show", {"schema": 1, "hours": 1}, self.run_of("tick.yml"))[0], self.reason()), (403, "outside_its_limit"))
        self.assertEqual(self.rows.count("show"), 0)
        self.assertEqual(self.chain("show", {"schema": 1, "hours": 1}, self.run_of("tick.yml", home=REPO))[0], 200)
        self.assertEqual(self.rows.last("show")["home"], REPO)
        # Nor whose work is kept, nor may it let any of it go: it names those chains by their starts alone.
        self.rows.says.update(keeps={"keeps": []}, letgo={"gone": []})
        for asked, do in (({"schema": 1}, "keeps"), ({"schema": 1, "letgo": ["st-" + "b" * 32]}, "letgo")):
            self.assertEqual((self.chain("kept", asked, self.run_of("tick.yml"))[0], self.reason(), self.rows.count(do)), (403, "outside_its_limit", 0), do)
            self.assertEqual((self.chain("kept", asked, self.run_of("tick.yml", home=REPO))[0], self.rows.last(do)["home"]), (200, REPO), do)
        # No ended chain's results by its start: the store doesn't say which repository that one was about.
        self.step("judge", "work-judge.yml")
        self.assertEqual((self.chain("earlier", {"earlier": "st-" + "b" * 32}, GRANT)[0], self.reason()), (403, "outside_its_limit"))
        self.assertEqual(self.rows.count("earlier"), 0)
        self.step("judge", "work-judge.yml", home=REPO)
        self.chain("earlier", {"earlier": "st-" + "b" * 32}, GRANT)
        self.assertEqual(self.rows.last("earlier")["run"], "41", "the business's own asks the store")
        # A run of the other repository can't be opened by its number, nor taken by a job of this one.
        self.step("prepare", "work.yml", home=REPO)
        self.assertEqual(self.a_pass(["forge_read"], "chain", "work.yml")[0], 403)
        self.assertEqual(self.chain("open", {**AT, "job": "Work", "hold": {}}, self.run_of(home=REPO))[0], 200, self.lines[-1])
        asked = []
        with unittest.mock.patch.object(forgeruns, "job_of", lambda _t, _k, repository, _a: asked.append(repository) or (None, "another_run")):
            self.assertEqual(self.chain("take", {**AT, "run_id": "41", "run_attempt": "1", "job_token": "of the other's job"})[0], 409)
        self.assertEqual(asked, [REPO], "the forge is asked about the run's own repository")

    def test_a_clone_is_of_a_repository_inside_its_limit(self):
        """A token that reads the ticket's repository (forgeclone.py): held to the limit as it is now, not as it was when the chain began."""
        given = []
        self.broker.clones = unittest.mock.Mock(give=lambda *asked: given.append(asked) or ("t" * 40, int(self.now) + 1800, "minted"))
        self.assertIsNotNone(self.broker.homes.replace("example", {"sandbox": "forge", "app": "forge"}, 1, self.now))

        def clone(home=""):
            self.tokens = getattr(self, "tokens", 0) + 1
            claims = {**self.run_of(home=home), "iat": test_broker.NOW - 150 + self.tokens}
            return self.broker.handle("POST", broker.forgeclone.CLONE_ROUTE, {"authorization": f"Bearer {sign(claims, key='forge', kid='forge-1')}"}, "192.0.2.9", b'{"schema": 1}')[0], self.lines[-1]["reason"]
        self.step("prepare", "work.yml")
        self.assertEqual((clone(), [asked[3].split("/")[1] for asked in given]), ((200, "minted"), ["sandbox"]))
        for only in ({"kinds": ["work"], "repositories": ["app"]}, {"kinds": ["review"], "repositories": ["sandbox"]}):
            self.limit(only)
            self.assertEqual(clone(), (403, "outside_its_limit"), only)
        self.limit(self.ONLY)
        self.step("prepare", "work.yml", repo="app")
        self.assertEqual((clone(), len(given)), ((403, "outside_its_limit"), 1))
        self.step("prepare", "work.yml", repo="app", home=REPO)
        self.assertEqual((clone(REPO), len(given)), ((200, "minted"), 2), "the business's own is held to nothing of it")

    def test_a_run_of_what_its_limit_no_longer_has_takes_nothing(self):
        """A chain that began before the limit was made narrower: its words, files and grant stay where they are."""
        self.rows.says["open"] = {"kind": "work", "steps": {}, "words": {"repo": "sandbox"}}
        opened = lambda: self.chain("open", {**AT, "job": "Work", "hold": {"ledger": "p"}}, self.run_of())[0]
        taken = lambda: self.chain("take", {**AT, "run_id": "41", "run_attempt": "1", "job_token": "work's own"})
        mine = unittest.mock.patch.object(forgeruns, "job_of", lambda *_a: (("41", "Work"), None))
        self.step("prepare", "work.yml")
        with mine:
            for only in ({"kinds": ["work"], "repositories": ["other"]}, {"kinds": ["review"], "repositories": ["sandbox"]}):
                self.limit({"kinds": ["work"], "repositories": ["sandbox"]})
                self.assertEqual(opened(), 200, self.lines[-1])
                self.limit(only)
                self.assertEqual((taken()[0], self.reason()), (403, "outside_its_limit"), only)
                self.assertEqual(opened(), 403, only)
            self.assertEqual(self.rows.count("open"), 0, "the store gave no grant")
            self.limit({"kinds": ["work"], "repositories": ["sandbox"]})
            status, answer = taken()
        self.assertEqual((status, answer["held"], answer["words"]), (200, {"ledger": "p"}, {"repo": "sandbox"}), "and nothing was spent")

    def test_a_next_round_is_a_start(self):
        self.rows.says["end"] = {"result": "over"}
        again = {"start": "st-" + "b" * 32, "name": "work sandbox#7", "words": {"repo": "sandbox"}}
        self.step("finish", "work-finish.yml")
        self.assertEqual(self.chain("end", {"to": "over", "next": again}, GRANT)[0], 200, self.lines[-1])
        ended = self.rows.count("end")
        for other in ({"repo": "app"}, {}, {"repo": ["sandbox"]}, "sandbox"):
            self.assertEqual((self.chain("end", {"to": "over", "next": {**again, "words": other}}, GRANT)[0], self.reason()), (403, "outside_its_limit"), other)
        self.assertEqual(self.rows.count("end"), ended, "the store was not asked")
        self.limit({"kinds": ["review"], "repositories": ["sandbox"]})
        self.assertEqual((self.chain("end", {"to": "over", "next": again}, GRANT)[0], self.reason()), (403, "outside_its_limit"))
        self.assertEqual(self.chain("end", {"to": "over"}, GRANT)[0], 200, "but a chain can always end")

    def test_a_step_asks_the_room_for_its_own_repository_and_no_session(self):
        body = {"step": "gate", "purpose": "review-gate", "account": 1, "files": {}}
        self.rows.says["ask"] = {"result": "asked", "state": "asked", "send": [], "try": 1}
        self.step("judge", "work-judge.yml")
        for more in ({}, {"repository": f"{REPO.split('/')[0]}/Sandbox", "issue": 7}):
            self.assertEqual(self.chain("ask", {**body, **more}, GRANT)[0], 200, self.lines[-1])
        asked = self.rows.count("ask")
        for more in ({"repository": f"{REPO.split('/')[0]}/agents"}, {"repository": "elsewhere/sandbox"}, {"repository": 1}, {"session_anchor": ""}, {"acts": 0}, {"google": None},
                     {"session_anchor": "github:1#7"}):
            self.assertEqual((self.chain("ask", {**body, **more}, GRANT)[0], self.reason()), (403, "outside_its_limit"), more)
        # The step whose pod may read the lab (#5138): not for a limited repository, though the list, the tick and the label all say yes.
        self.broker.run_chain.config = chain_config(**{**self.hand, "lab": {"example/sandbox": 7}})
        lab = {"step": "agent-lab", "purpose": "author", "account": 1, "issue": 7, "files": {}}
        for home, (status, reason) in ((self.TRIAL, (403, "outside_its_limit")), (REPO, (200, "asked"))):
            self.step("prepare", "work.yml", home=home)
            row = self.rows.says["runs"]
            self.rows.says["runs"] = lambda ask, row=row: {"runs": {n: tie and {**tie, "about": {"repo": "sandbox", "issue": "7", "lab": "yes"}} for n, tie in row(ask)["runs"].items()}}
            self.assertEqual((self.chain("ask", lab, GRANT)[0], self.reason()), (status, reason), home)
        asked += 1
        # A chain that began before the limit was this narrow.
        self.step("judge", "work-judge.yml", repo="app")
        self.assertEqual((self.chain("ask", body, GRANT)[0], self.reason()), (403, "outside_its_limit"))
        self.assertEqual(self.rows.count("ask"), asked)

    def a_pass(self, kinds, scope, file, **claims):
        self.tokens = getattr(self, "tokens", 0) + 1
        token = sign(self.run_of(file, **{"iat": test_broker.NOW - 200 + self.tokens, **claims}), key="forge", kid="forge-1")
        return self.broker.handle("POST", broker.LEDGER_PASS_ROUTE, {"authorization": f"Bearer {token}"}, "192.0.2.9", json.dumps({"schema": 1, "kinds": kinds, "scope": scope}).encode())[:2]

    def test_its_passes_are_about_its_repositories(self):
        self.step("finish", "work-finish.yml")
        status, answer = self.a_pass(["forge_read", "forge_issue"], "chain", "work-finish.yml")
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(self.broker.prove_pass(answer["pass"], "forge_issue", self.now).scope.repos, ("sandbox",))
        # Its ledgers are its own, and count for nobody else (`other_repository`): so it has them, in a chain of its kinds.
        ledgers = [self.a_pass([kind], None, "work-finish.yml") for kind in ("ledger", "ledger_read")]
        self.assertEqual([status for status, _answer in ledgers], [200, 200], self.lines[-1])
        self.assertEqual({self.broker.prove_pass(given["pass"], kind, self.now).repository for (_s, given), kind in zip(ledgers, ("ledger", "ledger_read"))}, {self.TRIAL})
        self.assertEqual((self.a_pass(["ledger"], None, "canary-start.yml")[0], self.lines[-1]["decision"]), (403, "refused"), "no step of a chain")
        self.step("finish", "work-finish.yml", repo="app")
        self.assertEqual((self.a_pass(["forge_read"], "chain", "work-finish.yml")[0], self.lines[-1]["reason"]), (403, "outside_its_limit"))
        self.limit({"kinds": ["review"], "repositories": ["sandbox"]})
        self.step("prepare", "work.yml")
        self.assertEqual((self.a_pass(["forge_read"], "chain", "work.yml")[0], self.lines[-1]["reason"]), (403, "outside_its_limit"), "of no kind it may run")
        self.assertEqual((self.a_pass(["forge_read"], {"repos": ["sandbox"], "issue": None, "pull": None, "subject": None}, "desk.yml")[0], self.lines[-1]["reason"]), (403, "outside_its_limit"), "no step of a chain")
        self.assertEqual((self.a_pass(["ledger"], None, "work.yml")[0], self.lines[-1]["reason"]), (403, "outside_its_limit"))
        with self.assertRaises(broker.Refused):
            self.broker.prove_pass(ledgers[0][1]["pass"], "ledger", self.now)
        # Were the business's own ever limited, the ledgers would be the whole business's.
        self.limit({"kinds": ["work"], "repositories": ["sandbox"]})
        business = next(b for b in self.broker.settings.businesses if b.forge)
        self.assertTrue(broker._within(business, self.TRIAL, "forge", "work", "ledger", None))
        self.assertFalse(broker._within(dataclasses.replace(business, repository="example/" + self.TRIAL.split("/")[1]), self.TRIAL, "forge", "work", "ledger", None))
        # A limit made narrower holds for a pass given before it.
        for only in ({"kinds": ["work"], "repositories": ["other"]}, {"kinds": ["review"], "repositories": ["sandbox"]}):
            self.limit(only)
            with self.assertRaises(broker.Refused) as refused:
                self.broker.prove_pass(answer["pass"], "forge_issue", self.now)
            self.assertEqual(refused.exception.reason, "outside_its_limit", only)

    def test_a_branch_s_copy_of_the_file_gets_nothing(self):
        """A job can push a branch with the real file under its own name and run it there; Forgejo signs which branch it was."""
        self.rows.says["begin"] = {"result": "begun"}
        self.step("judge", "work-judge.yml")
        self.broker.egress = unittest.mock.Mock()           # it has a forge to read
        def at(ref, file, **more):
            return self.run_of(file, ref=ref, **more)
        branch, pull = "refs/heads/evil", "refs/pull/1/head"
        for claims, why in ((lambda f: at(branch, f), "wrong_ref"), (lambda f: at(branch, f, actor="forgejo-actions"), "started_by_a_job"), (lambda f: at(branch, f, event_name="push"), "wrong_event"),
                            (lambda f: at(pull, f, event_name="pull_request", ref_type="", base_ref="main", head_ref="evil"), "wrong_event"),
                            (lambda f: dict(self.run_of(f), event_name="push"), "wrong_event"), (lambda f: dict(self.run_of(f), actor="forgejo-actions"), "started_by_a_job"),
                            (lambda f: dict(self.run_of(f), actor="someone"), "wrong_actor")):
            before = len(self.lines)
            self.assertEqual(self.a_pass(["forge_read"], "chain", "work.yml", **{k: v for k, v in claims("work.yml").items() if k != "iat"})[0], 403)
            self.assertEqual(self.lines[-1]["reason"], why)
            self.assertEqual((self.chain("start", self.OURS, claims("tick.yml"))[0], self.reason()), (403, why))
            self.assertEqual((self.chain("open", {"start": START, "step": "judge", "try": "1", "job": "Work", "hold": {}}, claims("work.yml"))[0], self.reason()), (403, why))
            self.tokens += 1
            read = self.broker.handle("POST", broker.forgereads.READ_ROUTE, {"authorization": "Bearer " + sign({**claims("work.yml"), "iat": test_broker.NOW - 200 + self.tokens}, key="forge", kid="forge-1")},
                                      "192.0.2.9", json.dumps({"schema": 1, "path": f"/repos/{REPO.split('/')[0]}/sandbox"}).encode())[0]
            self.assertEqual(read, 403)
            said = [(line["event"], line["reason"]) for line in self.lines[before:] if line.get("decision") == "refused"]
            self.assertEqual(said, [("sessions_ledger_pass", why), ("chain_start", why), ("chain_open", why), ("forge_read", why)], "that route is a tick's, of main")
        # And a limited repository's own tick, of main and by the engine: its routes hold no tick's (forgeid.py LIMITED_ROUTES).
        for file in ("tick.yml", "work.yml"):
            self.tokens += 1
            token = "Bearer " + sign({**self.run_of(file), "iat": test_broker.NOW - 200 + self.tokens}, key="forge", kid="forge-1")
            read = self.broker.handle("POST", broker.forgereads.READ_ROUTE, {"authorization": token}, "192.0.2.9", json.dumps({"schema": 1, "path": f"/repos/{REPO.split('/')[0]}/sandbox"}).encode())[0]
            self.assertEqual((read, self.lines[-1]["reason"]), (403, "wrong_workflow"), file)
        self.assertEqual((self.rows.count("begin"), self.rows.count("runs")), (0, 0), "nothing was even looked up")


class Room(ChainCase):
    AGENT = {"start": START, "step": "agent", "try": "1"}

    def register(self, step=None, file="work.yml", **changes):
        claims = forge_run(**{**dict(repository=ROOM, sub=f"repo:{ROOM}:ref:refs/heads/main", workflow_ref=f"{ROOM}/.forgejo/workflows/{file}@refs/heads/main"), **changes})
        return self.ask(sign(claims, key="forge", kid="forge-1"), body=json.dumps(step or self.AGENT).encode())[:2]

    def claim(self, token, step=None, job="Agent", run_id="41", **more):
        body = {"run_id": run_id, "run_attempt": "1", "job_token": self.forge.job(int(run_id), job), **(step or self.AGENT), **more}
        return self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {token}"}, "192.0.2.10", json.dumps(body).encode())[:2]

    def setUp(self):
        super().setUp()
        self.rows.says["register"] = {"result": "registered", "kind": "work", "words": {"purpose": "author", "account": 1}}
        self.rows.says["claim"] = {"result": "claimed", "in": {"in": {"sha256": sha("x"), "bytes": 5, "key": "never/said"}}}

    def test_a_room_run_is_registered_from_its_row_and_claims_its_files(self):
        self.assertEqual(self.register()[1]["registered"], True, self.last())
        self.assertEqual({k: self.rows.last("register")[k] for k in ("start", "step", "try", "place", "run")}, {"start": START, "step": "agent", "try": 1, "place": "room", "run": "41"})
        status, answer = self.claim(self.api.add("model-1", 1))
        self.assertEqual((status, answer["token"]), (200, test_broker.ACCOUNT_ONE), self.last())
        chain = answer["chain"]
        self.assertEqual((chain["start"], chain["step"], chain["try"], chain["files_url"]), (START, "agent", "1", FILES_URL))
        self.assertEqual((chain["in"], chain["out"]), ({"in": {"sha256": sha("x"), "bytes": 5}}, runchain.OUT_BYTES))
        self.assertEqual((self.rows.last("claim")["grant"], self.rows.last("claim")["pod"]), (sha(chain["grant"]), "model-1"))
        self.assertNotIn(chain["grant"], json.dumps(self.lines))

    def test_a_chains_run_is_offered_the_lab_as_a_run_of_the_room(self):
        with (unittest.mock.patch.object(self.broker.ghost_sessions, "grant_for", return_value={"grant": "g"}) as given,
              unittest.mock.patch.object(self.broker.lab_reads, "offered", return_value=("pods",)) as offered):
            self.register()
            status, answer = self.claim(self.api.add("model-1", 1))
        self.assertEqual((status, answer["session"]), (200, {"grant": "g", "index": False, "links": True, "lab": ["pods"]}), self.last())
        self.assertEqual((given.call_args.args[-1], offered.call_args.args[-1]), (ROOM, ROOM))

    def test_a_pod_that_reads_the_lab_is_for_its_own_step_and_no_other(self):
        step = {**self.AGENT, "step": "agent-lab"}
        sites = self.broker.forge_runs.config.sites
        sites["example"] = dataclasses.replace(sites["example"], lab_account="shell-lab")
        self.assertEqual(self.register(step, "work-lab.yml")[1]["registered"], True, self.last())
        for pod, asks in ((self.api.add("model-1", 1), step), (self.api.add("lab-1", 2, account="shell-lab"), self.AGENT)):
            self.assertEqual(self.claim(pod, asks, job="Agent (lab)")[0], 403)
            self.assertEqual(self.last()["reason"], "another_account")
        plain = {"run_id": "41", "run_attempt": "1", "purpose": "author", "job_token": self.forge.job(41, "Agent")}
        self.assertEqual(self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {self.api.add('lab-1', 2, account='shell-lab')}"}, "x", json.dumps(plain).encode())[0], 403)
        self.assertEqual(self.last()["reason"], "another_account")
        self.assertEqual(self.rows.count("claim"), 0)
        self.assertEqual(self.claim(self.api.add("lab-1", 2, account="shell-lab"), step, job="Agent (lab)")[0], 200, self.last())
        sites["example"] = dataclasses.replace(sites["example"], lab_account="")
        self.assertEqual((self.claim(self.api.add("lab-2", 3, account="shell-lab"), step, job="Agent (lab)")[0], self.last()["reason"]), (403, "not_a_run_pod"))

    def test_a_chain_begun_for_arm64_has_its_own_files_and_pods_there(self):
        """2026-12-25: arm64 places are another machine. What asks for no machine gets an amd64 one, and each pod takes the jobs of its own kind alone."""
        sites = self.broker.forge_runs.config.sites
        sites["example"] = dataclasses.replace(sites["example"], arm64_account="forge-arm64")
        plain = self.rows.says["register"]
        self.assertEqual(self.register(file="work-arm64.yml")[0], 403, "the start named no machine")
        self.rows.says["register"] = {**plain, "machine": "arm64"}
        self.assertEqual(self.register(run_id="43")[0], 403, "and this one is not for an amd64 machine")
        self.assertEqual(self.register(file="work-arm64.yml", run_id="42")[0], 200, self.last())
        self.assertTrue(self.broker.run_chain.serves("example", ROOM, "work-arm64.yml"))
        self.assertFalse(self.broker.run_chain.serves("example", ROOM, "work-lab-arm64.yml"))
        job = "Agent (arm64)"
        self.assertEqual((self.claim(self.api.add("model-1", 1), job=job, run_id="42")[0], self.last()["reason"]), (403, "another_machine"))
        self.assertEqual(self.rows.count("claim"), 0, "nothing of the run is spent")
        self.assertEqual(self.claim(self.api.add("arm-1", 2, account="forge-arm64"), job=job, run_id="42")[0], 200, self.last())
        self.rows.says["register"] = plain
        self.assertEqual(self.register(run_id="44")[1]["registered"], True, self.last())
        self.assertEqual((self.claim(self.api.add("arm-2", 3, account="forge-arm64"), run_id="44")[0], self.last()["reason"]), (403, "another_machine"))
        self.assertEqual(self.claim(self.api.add("model-2", 4), run_id="44")[0], 200, self.last())
        sites["example"] = dataclasses.replace(sites["example"], arm64_account="")
        self.assertEqual((self.claim(self.api.add("arm-3", 5, account="forge-arm64"), job=job, run_id="42")[0], self.last()["reason"]), (403, "not_a_run_pod"))

    def test_the_run_can_not_say_what_it_is_for(self):
        for more in ({"purpose": "review-gate"}, {"account": 2}, {"job": "Other"}):
            self.assertEqual(self.register({**self.AGENT, **more})[0], 403, more)
            self.now += 1
        self.assertEqual(self.rows.count("register"), 0)

    def test_a_run_of_a_chain_s_file_that_names_no_step_is_refused(self):
        for words in ({"purpose": "author", "account": 1, "job": "Agent"}, {"purpose": "author", "account": 2, "job": "Other"}):
            self.now += 1
            self.assertEqual(self.register(words), (403, {"error": "forbidden"}), words)
            self.assertEqual(self.last()["reason"], "names_no_step")
        self.assertTrue(self.broker.run_chain.serves("example", ROOM.upper(), "work.yml"), "the forge takes both for one repository")
        self.assertFalse(self.broker.run_chain.serves("example", REPO, "work.yml"))
        self.assertFalse(self.broker.run_chain.serves("example", ROOM, "other.yml"))

    def test_a_step_s_run_is_of_its_own_file_only(self):
        self.assertEqual(self.register(file="gate.yml")[0], 403)
        self.rows.says["register"] = {"refused": "another_run"}
        self.assertEqual(self.register(run_id="42"), (409, {"error": "another_run"}))
        self.assertEqual(self.claim(self.api.add("model-1", 1))[0], 409, "nothing was registered")

    def test_a_claim_names_the_step_and_never_a_purpose(self):
        self.register()
        pod = self.api.add("model-1", 1)
        for bad in ({"purpose": "author"}, {"try": "9"}, {"step": "../x"}, {"start": "x"}):
            self.assertEqual(self.claim(pod, {**self.AGENT, **bad})[0], 403, bad)
        self.assertEqual(self.claim(pod, job="Other"), (409, {"error": "not_registered"}), "the row's own job alone was registered")
        self.assertEqual(self.claim(pod)[0], 200)

    def test_a_chain_s_run_is_no_plain_run_and_the_other_way_round(self):
        self.register()
        body = {"run_id": "41", "run_attempt": "1", "job_token": self.forge.job(41, "Agent"), "purpose": "author"}
        self.assertEqual(self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {self.api.add('model-1', 1)}"}, "192.0.2.10", json.dumps(body).encode())[:2],
                         (409, {"error": "not_registered"}))

    def test_a_chain_s_purpose_without_its_step_is_worth_nothing(self):
        self.rows.says["register"] = {"result": "registered", "kind": "work", "words": {"purpose": "tests"}}
        step, pod = {"start": START, "step": "tests", "try": "1"}, self.api.add("model-1", 1)
        self.assertEqual(self.register(step, "tests.yml")[0], 200, self.last())
        body = {"run_id": "41", "run_attempt": "1", "job_token": self.forge.job(41, "Tests"), "purpose": "chain"}
        self.assertEqual(self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {pod}"}, "192.0.2.10", json.dumps(body).encode())[:2], (403, {"error": "forbidden"}))
        self.assertEqual(self.claim(pod, step, "Tests")[0], 200, "and it took nothing from the run")

    def test_the_tests_get_files_and_nothing_else(self):
        self.rows.says["register"] = {"result": "registered", "kind": "work", "words": {"purpose": "tests"}}
        step = {"start": START, "step": "tests", "try": "1"}
        self.assertEqual(self.register(step, "tests.yml")[0], 200, self.last())
        status, answer = self.claim(self.api.add("model-1", 1), step, "Tests")
        self.assertEqual((status, list(answer)), (200, ["chain"]), self.last())

    def test_registered_twice_is_said_the_same(self):
        self.register()
        self.assertEqual(self.register(iat=test_broker.NOW - 6), (200, {"registered": True}))

    def test_the_claim_s_lost_answer_is_asked_for_with_the_same_grant(self):
        self.register()
        self.rows.says["claim"] = [None, {"result": "claimed", "in": {}}]
        self.assertEqual(self.claim(self.api.add("model-1", 1))[0], 200)
        grants = [a["grant"] for a in self.rows.asked if a["do"] == "claim"]
        self.assertEqual((len(grants), len(set(grants))), (2, 1))


STEP = {"start": START, "step": "agent", "try": 1, "turn": 1, "kind": "work", "place": "room", "home": REPO, "run": None, "started_at": "2026-12-22T10:00:00Z", "earlier": ["70"]}


class Keeps(unittest.TestCase):
    def setUp(self):
        self.rows, self.look, self.lines, self.sent, self.gone = Store(), Look(), [], [], []
        self.answer, self.rows.says["take"] = ("started", 90), [{"steps": [STEP]}, {"steps": []}]
        self.rows.says["watch"], self.rows.says["sweep"] = {"steps": []}, {"keys": []}
        log = lambda **f: self.lines.append(f)  # noqa: E731
        chain = runchain.RunChain(chain_config(), self.rows, log, look=self.look)

        class Starter:
            def start(_, business, kind, repo, inputs):
                self.sent.append((kind, repo, inputs))
                return self.answer
        self.keeper = runchain.Keeper(chain, Starter(), self.look, lambda key: self.gone.append(key) or key != "stays", log, clock=lambda: 1000.0)

    def test_a_start_for_arm64_is_of_that_machines_file_and_looked_for_there(self):
        """The room's steps alone: a home step and one that reads the lab have no place there. Unknown words are amd64."""
        for step, place, machine, file in (("agent", "room", "arm64", "work-arm64.yml"), ("tests", "room", "arm64", "tests-arm64.yml"), ("gate", "room", "arm64", "gate-arm64.yml"),
                                           ("second-review", "room", "arm64", "second-review-arm64.yml"), ("agent-lab", "room", "arm64", "work-lab.yml"),
                                           ("verify", "home", "arm64", "work-verify.yml"), ("agent", "room", "riscv", "work.yml"), ("agent", "room", None, "work.yml")):
            with self.subTest(step=step, machine=machine):
                row = {**STEP, "step": step, "place": place, **({"machine": machine} if machine else {})}
                self.sent, self.rows.says["take"], self.rows.says["watch"] = [], [{"steps": [row]}, {"steps": []}], {"steps": [row]}
                self.keeper.once()
                self.assertEqual([kind for kind, _repo, _inputs in self.sent], [f"chain:{file}"])
                self.assertEqual((self.rows.last("sent")["workflow"], self.look.wanted[1]), (file, file))
                self.assertIn(f"chain:{file}", forgestart.STARTS)
        started = runchain.allowed(self.keeper.chain.site("example"))
        self.assertEqual({kind for kind in started if kind.endswith("-arm64.yml")}, {f"chain:{name}-arm64.yml" for name in ("work", "tests", "gate", "second-review")})
        self.assertTrue(all(started[kind] == {ROOM} for kind in started if kind.endswith("-arm64.yml")))

    def test_a_long_queue_never_keeps_what_got_lost_waiting(self):
        self.answer, self.rows.says["take"] = ("refused", 0), {"steps": [STEP] * 10}
        self.keeper.changed.clear()
        self.keeper.once()
        self.assertEqual(self.rows.count("take"), runchain.MOST_BATCHES)
        self.assertEqual(self.rows.count("watch"), 1)
        self.assertTrue(self.keeper.changed.is_set(), "and the rest comes at once")

    def test_what_is_due_is_started_and_its_number_written_down(self):
        self.keeper.once()
        self.assertEqual(self.sent, [("chain:work.yml", ROOM, {"start": START, "step": "agent", "try": "1"})])
        kept = self.rows.last("sent")
        self.assertEqual((kept["run"], kept["repository"], kept["workflow"], kept["proved"], kept["turn"]), ("90", ROOM, "work.yml", "answer", 1))

    def test_a_lost_answer_is_looked_for_and_never_started_again_unseen(self):
        for lost in (("away", 0), ("started", 0)):
            self.answer, self.rows.asked = lost, []
            self.rows.says["take"] = [{"steps": [STEP]}, {"steps": []}]
            self.keeper.once()
            self.assertEqual((self.rows.count("sent"), self.rows.count("unsent")), (0, 0), lost)
        self.rows.says["watch"] = {"steps": [STEP]}
        self.keeper.clock = lambda: runchain._moment(STEP["started_at"]) + 60
        self.look.found = ("", "forge_away")
        self.keeper.once()
        self.assertEqual((self.rows.count("sent"), self.rows.count("unsent")), (0, 0), "the forge did not say")
        self.look.found = ("", "unsure")
        self.keeper.once()
        self.assertEqual(self.rows.count("unsent"), 0, "not yet")
        self.look.found = ("91", "found")
        self.keeper.once()
        self.assertEqual((self.rows.last("sent")["run"], self.rows.last("sent")["proved"], self.rows.count("unsent")), ("91", "inputs", 0))
        self.assertEqual(self.look.wanted, (ROOM, "work.yml", {"start": START, "step": "agent", "try": "1"}))
        self.assertEqual(self.look.earlier, ["70"])
        self.look.found = ("", "not_there")
        self.keeper.once()
        self.assertEqual(self.rows.last("unsent")["why"], "not_there")
        self.keeper.clock = lambda: runchain._moment(STEP["started_at"]) + runchain.UNSURE_SECONDS + 1
        for word, times in (("forge_away", 1), ("unsure", 2)):      # a full room can't hold a chain for ever
            self.look.found = ("", word)
            self.keeper.once()
            self.assertEqual(self.rows.count("unsent"), times, word)
        self.keeper.clock = lambda: runchain._moment(STEP["started_at"]) + runchain.AWAY_SECONDS + 1
        self.look.found = ("", "forge_away")
        self.keeper.once()
        self.assertEqual(self.rows.count("unsent"), 3, "nor can a list that never answers")

    def test_a_refused_start_is_tried_again_later(self):
        self.answer = ("no_workflow", 0)
        self.keeper.once()
        self.assertEqual((self.rows.last("unsent")["why"], self.rows.last("unsent")["seconds"]), ("no_workflow", runchain.AGAIN_SECONDS))

    def test_the_number_is_said_again_when_the_store_was_away(self):
        self.rows.says["sent"] = [None, None, {"result": "kept"}]
        self.keeper.once()
        self.assertEqual((self.rows.count("sent"), len(self.sent)), (3, 1))

    def test_a_run_that_ended_is_told_and_one_that_goes_is_looked_at_later(self):
        self.rows.says["watch"] = {"steps": [{**STEP, "run": "90"}]}
        self.keeper.once()
        self.assertEqual((self.rows.count("ended"), self.rows.last("look")["seconds"], self.rows.last("look")["turn"]), (0, runchain.STILL_SECONDS, 1))
        for state, why in (("ended:failure", "the run ended: failure"), ("ended:success", "the run ended: success"), ("gone", "the run is gone")):
            self.look.states["90"] = state
            self.keeper.once()
            self.assertEqual(self.rows.last("ended")["why"], why)
        self.look.states["90"], count = "away", self.rows.count("ended")
        self.keeper.once()
        self.assertEqual(self.rows.count("ended"), count, "no word of the forge ends no run")

    def test_kept_work_is_copied_and_said_only_once_the_storage_made_it(self):
        made, now = [], [1000.0]
        self.keeper.clock, self.keeper.copy = (lambda: now[0]), lambda key, to: made.append((key, to)) or to != "kept/b"
        self.rows.says["copies"] = {"copies": [{"from": "a", "to": "kept/a"}, {"from": "b", "to": "kept/b"}], "lost": [START]}
        self.rows.says["copied"] = {"result": "kept"}
        self.keeper.once()
        self.assertEqual((made, self.rows.count("copied"), self.rows.last("copied")["key"]), ([("a", "kept/a"), ("b", "kept/b")], 1, "kept/a"))
        self.assertEqual([(line["result"], line.get("start"), line.get("why")) for line in self.lines if line["result"] in ("copy_failed", "work_not_kept")],
                         [("work_not_kept", START, "never_copied"), ("copy_failed", None, None)])
        self.keeper.once()
        self.assertEqual(self.rows.count("copies"), 1, "once a minute")
        now[0] += runchain.COPY_SECONDS
        self.keeper.once()
        self.assertEqual(self.rows.count("copies"), 2)

    def test_a_closed_ticket_s_kept_work_is_let_go(self):
        self.rows.says["letgo"] = {"gone": [START]}
        self.keeper.chain.ticket_closed("example", "app", "7")
        self.keeper.chain.ticket_closed("another", "app", "8")
        self.keeper.once()
        self.keeper.once()
        self.assertEqual((self.rows.count("letgo"), self.rows.last("letgo")["ticket"], self.rows.last("letgo")["starts"]), (1, {"repo": "app", "issue": "7"}, None))
        self.assertIn({"event": "run_chain", "result": "work_let_go", "business": "example", "starts": [START], "by": "event"}, self.lines)

    def test_a_slow_storage_never_keeps_the_starts_waiting(self):
        now = [1000.0]
        self.keeper.clock, self.keeper.swept = (lambda: now[0]), -10000.0

        def slow(key):
            now[0] += 10
            return self.gone.append(key) or True
        self.keeper.delete, self.rows.says["sweep"] = slow, {"keys": [f"r/{n}" for n in "abcdef"]}
        self.keeper.sweep("example")
        self.assertEqual((self.gone, self.rows.last("swept")["keys"]), (["r/a", "r/b"], ["r/a", "r/b"]))

    def test_only_what_the_storage_deleted_is_said_deleted(self):
        self.keeper.swept = -10000.0
        self.rows.says["sweep"] = {"keys": ["r/a", "stays"]}
        self.keeper.once()
        self.assertEqual((self.gone, self.rows.last("swept")["keys"]), (["r/a", "stays"], ["r/a"]))
        self.keeper.once()
        self.assertEqual(self.rows.count("sweep"), 1)

    def test_one_part_that_fails_leaves_the_others(self):
        self.rows.says["take"] = {"wrong": 1}
        self.keeper.once()
        self.assertEqual([(line["part"], line["reason"]) for line in self.lines], [("starts", "KeyError")])
        self.assertEqual(self.rows.count("watch"), 1)


class Forge(unittest.TestCase):
    """What the forge says of runs, in 15.0.13's own form."""
    INPUTS = {"start": START, "step": "agent", "try": "1"}

    def look(self, answers):
        found = runchain.ForgeLook({"example": "http://forge"}, "/none", lambda *a: answers.pop(0) if isinstance(answers, list) else answers)
        old = runchain.forgewake.account
        runchain.forgewake.account = lambda *_: ("forge-engine", "x")
        self.addCleanup(setattr, runchain.forgewake, "account", old)
        return found

    def row(self, **more) -> dict:
        return {"id": 90, "workflow_id": "work.yml", "trigger_user": {"id": 3, "login": "forge-engine"}, "created": "2026-12-22T10:00:01Z", "status": "running",
                "event_payload": json.dumps({"inputs": self.INPUTS}), **more}

    def runs(self, *rows):
        return 200, json.dumps({"workflow_runs": list(rows)}).encode()

    def find(self, answers, since=0.0, earlier=()):
        return self.look(answers).find("example", ROOM, "work.yml", self.INPUTS, since, earlier)

    def test_the_run_the_engine_started_with_these_inputs(self):
        self.assertEqual(self.find([self.runs(self.row())]), ("90", "found"))
        for other in ({"trigger_user": {"id": -2, "login": "forgejo-actions"}}, {"trigger_user": None}, {"workflow_id": "gate.yml"},
                      {"event_payload": json.dumps({"inputs": {**self.INPUTS, "try": "2"}})}, {"event_payload": json.dumps({"inputs": {**self.INPUTS, "more": "1"}})}):
            self.assertEqual(self.find([self.runs(self.row(**other))]), ("", "not_there"), other)
        for unread in ({"id": "90"}, {"event_payload": "x"}, {"event_payload": None}, {"event_payload": "{}"}, {"event_payload": json.dumps({"inputs": None})}):
            self.assertEqual(self.find([self.runs(self.row(**unread))]), ("", "unsure"), unread)
            self.assertEqual(self.find([self.runs(self.row(**unread), self.row(id=91))]), ("91", "found"), "a readable one still counts")

    def test_whether_a_run_is_running(self):
        """What a lab read asks of a run on the forge (labreads.py)."""
        def running(status, document):
            return self.look((status, document if isinstance(document, bytes) else json.dumps(document).encode())).running("example", ROOM, "90")
        self.assertIs(running(200, self.row()), True)
        for word in ("success", "failure", "cancelled", "skipped", "waiting", "blocked"):
            self.assertIs(running(200, self.row(status=word)), False, word)
        self.assertIs(running(404, b""), False)
        for status, said in ((500, b""), (0, b""), (403, b""), (200, b"x"), (200, []), (200, self.row(status=None)), (200, self.row(status="unknown")), (200, self.row(id=91))):
            self.assertIsNone(running(status, said), said)

    def test_who_set_a_label_last_and_under_which_number(self):
        def change(who, on=True, label=7, **more):
            return {"type": "label", "body": "1" if on else "", "user": {"login": who} if who else None, "label": {"id": label, "name": "lab"}, **more}

        def said(*rows, has=(7,), whole=None):
            return self.look([(200, json.dumps([{"id": n, "name": "lab"} for n in has]).encode()), whole or (200, json.dumps(rows).encode())]).labelled("example", "example/app", "7", 7)
        note = {"type": "comment", "body": "1", "user": {"login": "forgejo-actions"}, "label": None}
        self.assertIs(said(change("someone"), note), True)
        self.assertIs(said(change("forgejo-actions"), change("someone", on=False), change("someone")), True)
        self.assertIs(said(change("someone"), change("someone", on=False), change("Forgejo-Actions")), False, "the last one counts")
        self.assertIs(said(change("someone"), change("forgejo-actions", on=False)), True, "one taken off is none set")
        self.assertIs(said(change("someone", label=9)), False, "another label that has the name now")
        self.assertIs(said(change("someone"), has=(9,)), False)
        self.assertIs(said(change(None)), False, "nobody known set it")
        self.assertIs(said(change("someone"), *[note] * 120, change("forgejo-actions")), False, "behind many others")
        self.assertIs(said(whole=(200, b"null")), False)
        for away in ((500, b""), (200, b'[{"type": "la'), (200, b"{}")):
            self.assertIsNone(said(whole=away), "what it can't read may hold the one that counts")
        self.assertIs(self.look([(404, b"")]).labelled("example", "example/app", "7", 7), False)
        self.assertIsNone(self.look([(502, b"")]).labelled("example", "example/app", "7", 7))

    def test_a_run_from_before_is_not_this_one(self):
        noon = runchain._moment("2026-12-22T12:00:00Z")
        self.assertEqual(self.find([self.runs(self.row())], since=noon), ("", "not_there"), "older than the start")
        self.assertEqual(self.find([self.runs(self.row())], earlier=["90"]), ("", "not_there"), "the same try's run before it waited")
        self.assertEqual(self.find([self.runs(self.row(id=95), self.row())], earlier=["95"]), ("90", "found"))

    def test_not_there_is_said_only_when_the_forge_showed_it_all(self):
        self.assertEqual(self.find([(500, b"")]), ("", "forge_away"))
        self.assertEqual(self.find([(200, b"[]")]), ("", "unsure"))
        self.assertEqual(self.find([(200, self.runs(self.row())[1][:-9])]), ("", "unsure"), "longer than it reads")
        full = self.runs(*[self.row(id=n, workflow_id="x.yml") for n in range(1, runchain.LOOK_PAGE + 1)])
        self.assertEqual(self.find([full, (502, b"")]), ("", "forge_away"))
        self.assertEqual(self.find([full] * runchain.LOOK_PAGES), ("", "unsure"), "more runs than it reads")
        self.assertEqual(self.find([full], since=runchain._moment("2026-12-22T11:00:00Z")), ("", "not_there"))

    def test_a_run_s_state(self):
        for answer, state in (((200, b'{"status": "success"}'), "ended:success"), ((200, b'{"status": "running"}'), "going"), ((200, b'{"status": "blocked"}'), "going"),
                              ((404, b""), "gone"), ((403, b""), "away"), ((200, b"{}"), "away"), ((200, b"x"), "away")):
            self.assertEqual(self.look([answer]).state("example", ROOM, "90"), state)


DONE = {"run": "41", "step": "agent"}


class Bucket(http.server.BaseHTTPRequestHandler):
    """An object storage that checks what it was told of a file, as S3 does."""
    def do_PUT(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        good = hashlib.sha256(raw).hexdigest() == self.headers["x-amz-content-sha256"] and "AWS4-HMAC-SHA256" in self.headers["Authorization"]
        if source := self.headers.get("x-amz-copy-source"):
            signed = "x-amz-copy-source" in self.headers["Authorization"].split("SignedHeaders=")[1].split(",")[0].split(";")
            found = self.server.objects.get(source) if signed and good else None
            if found is not None:
                self.server.objects[self.path] = found
            return self.say(200 if source.endswith("late") or found is not None else 404, b"<CopyObjectResult><ETag/></CopyObjectResult>" if found is not None else b"<Error/>")
        if good or self.server.careless:
            self.server.objects[self.path] = raw
        self.say(200 if good or self.server.careless else 400)

    def do_GET(self):
        raw = self.server.objects.get(self.path)
        self.say(404 if raw is None else 200, raw or b"")

    def do_DELETE(self):
        self.say(204 if self.server.objects.pop(self.path, None) is not None else 404)

    def say(self, status, raw=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_a):
        pass


class Streams(unittest.TestCase):
    def setUp(self):
        self.bucket = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Bucket)
        self.bucket.objects, self.bucket.careless = {}, False
        self.rows, self.lines, self.kept = Store(), [], []
        storage = runfiles.Storage(f"http://127.0.0.1:{self.bucket.server_address[1]}", "agent-runs-example", "us-east-1", lambda: ("key", "secret"), broker.sigv4_headers)
        self.files = runfiles.Files(storage, lambda do, **f: (self.rows("POST", "/v1/chain", "example", {"schema": 1, "do": do, **f})[1]), lambda **f: self.lines.append(f),
                                    self.kept.append, sha, {"session": 100, "out": 1000}, large=1, small=2)
        self.server = broker.Server(("127.0.0.1", 0), self.files, handler=runfiles.FileHandler, **runfiles.LIMITS)
        for server in (self.bucket, self.server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        self.rows.says["put"] = lambda ask: {"key": f"r/{ask['name']}", "kept": False, "way": runfiles.way_of(ask["name"])}
        self.rows.says["kept"] = {"result": "kept", "state": "result", "done": DONE}

    def call(self, method, path, body=None, headers=None, grant=GRANT):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        self.addCleanup(connection.close)
        try:
            connection.request(method, f"/v1/run/files/{path}", body, {**({"Authorization": f"Bearer {grant}"} if grant else {}), **(headers or {})})
        except (BrokenPipeError, ConnectionResetError):
            pass                            # refused before the last byte: its answer says why, as `run_chain.py` reads it
        answer = connection.getresponse()
        return answer.status, answer.read(), answer

    def put(self, path, body, said=None, **more):
        status, raw, _ = self.call("PUT", path, body, {"X-Sha256": said or sha(body), **more})
        return status, json.loads(raw)

    def test_the_storage_copies_a_file_itself(self):
        storage = self.files.storage
        self.bucket.objects["/agent-runs-example/t/st/x"] = b"work"
        self.assertTrue(storage.copy("t/st/x", "kept/t/st/x"))
        self.assertEqual(self.bucket.objects["/agent-runs-example/kept/t/st/x"], b"work")
        self.assertEqual([storage.copy("t/none", "kept/none"), storage.copy("t/late", "kept/late")], [False, False], "a failure told after a 200 is one")

    def test_a_file_goes_in_and_comes_out_as_it_was(self):
        body = os.urandom(900)
        self.assertEqual(self.put("agent/out", body), (200, {"stored": True}))
        self.assertEqual((self.rows.last("put")["grant"], self.rows.last("put")["bytes"], self.rows.last("kept")["key"]), (sha(GRANT), 900, "r/out"))
        self.assertEqual(self.bucket.objects, {"/agent-runs-example/r/out": body})
        self.rows.says["file"] = {"key": "r/out", "bytes": 900, "sha256": sha(body)}
        status, raw, answer = self.call("GET", "agent/out")
        self.assertEqual((status, raw, answer.headers["X-Sha256"]), (200, body, sha(body)))
        self.assertEqual((self.rows.last("file")["way"], self.kept), ("out", [DONE]))
        self.assertNotIn(GRANT, json.dumps(self.lines))
        for _ in range(100):                # counted once the last byte has gone
            if self.files.observed()["out"]:
                break
            time.sleep(0.02)
        self.assertEqual(self.files.observed()["bytes"], 1800)

    def test_other_bytes_than_were_said_are_no_file(self):
        self.assertEqual(self.put("agent/out", b"abc", sha("abd"))[0], 503)
        self.bucket.careless = True             # a storage that checks nothing changes nothing
        self.assertEqual(self.put("agent/out", b"abc", sha("abd")), (400, {"error": "other_hash"}))
        self.assertEqual((self.rows.count("kept"), self.kept), (0, []))

    def test_too_big_is_refused_with_its_size_before_a_byte_is_read(self):
        self.assertEqual(self.put("agent/out", b"x" * 1001), (413, {"error": "too_big", "bytes": 1001, "limit": 1000}))
        self.assertEqual(self.put("agent/session", b"x" * 101)[0], 413)
        self.assertEqual(self.rows.asked, [])

    def test_a_request_that_is_not_one(self):
        self.assertEqual(self.call("PUT", "agent/out", b"x", {})[0], 400)
        self.assertEqual(self.call("PUT", "agent/out", iter([b"x"]), {"X-Sha256": sha("x")})[0], 400, "chunked")
        for path in ("agent", "agent/../out", "Agent/out", "agent/out?x=1", "agent/out/x"):
            self.assertEqual(self.call("GET", path)[0], 404, path)
        for grant in (None, "short", "g" * 44):
            self.assertEqual(self.call("GET", "agent/in", grant=grant)[0], 403)
        self.assertEqual(self.rows.asked, [])

    def test_a_head_that_is_too_long_is_not_read(self):
        for more in ({f"X-Pad-{n}": "x" * 1000 for n in range(20)}, {"X-Pad": "x" * 60_000}):
            self.assertEqual(self.call("GET", "agent/in", headers=more)[0], 431)
        self.rows.says["file"] = {"refused": "no_such_file"}
        self.assertEqual(self.call("GET", "agent/in", headers={"X-Pad": "x" * 8000})[0], 404)
        self.assertEqual(self.rows.count("file"), 1)

    def test_what_the_store_refuses(self):
        for why, status, word in (("no_grant", 403, "forbidden"), ("not_yours", 403, "forbidden"), ("other_bytes", 409, "other_bytes"), ("too_many", 429, "too_many")):
            self.rows.says["put"] = {"refused": why}
            self.assertEqual(self.put("agent/out", b"x"), (status, {"error": word}))
        self.rows.says["put"] = None
        self.assertEqual(self.put("agent/out", b"x")[0], 503)
        self.rows.says["file"] = {"refused": "no_such_file"}
        self.assertEqual(self.call("GET", "agent/in")[0], 404)
        self.assertEqual((self.bucket.objects, self.files.busy), ({}, {"large": 0, "small": 0}))

    def test_a_half_sent_file_is_none_and_frees_its_place(self):
        with socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5) as half:
            half.sendall(f"PUT /v1/run/files/agent/out HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {GRANT}\r\nX-Sha256: {sha('x')}\r\nContent-Length: 500\r\n\r\nabc".encode())
            for _ in range(100):
                if self.files.busy["small"]:
                    break
                time.sleep(0.02)
        for _ in range(100):
            if not self.files.busy["small"]:
                break
            time.sleep(0.05)
        self.assertEqual((self.files.busy["small"], self.rows.count("kept"), self.bucket.objects), (0, 0, {}))

    def test_large_streams_take_no_small_one_s_place_and_say_busy(self):
        self.files.most["out"] = 10 ** 9
        self.assertEqual(self.files.enter(runfiles.SMALL_BYTES + 1), "large")
        self.assertEqual(self.call("PUT", "agent/out", None, {"X-Sha256": sha("x"), "Content-Length": str(runfiles.SMALL_BYTES + 1), "Expect": "100-continue"})[0], 503)
        self.assertEqual(self.put("agent/session", b"x")[0], 200)
        self.files.leave("large")
        self.assertEqual(self.files.observed()["refused_busy"], 1)

    def test_a_file_that_is_there_already_is_not_sent_again(self):
        self.rows.says["put"] = {"key": "r/out", "kept": True, "way": "out"}
        self.assertEqual(self.put("agent/out", b"abc"), (200, {"stored": True}))
        self.assertEqual(self.bucket.objects, {})


class Scanners(ChainCase):
    """The scan of a scheduled job, in the room."""
    kinds = ("work", "schedule")
    AGENT, register, claim = Room.AGENT, Room.register, Room.claim

    def test_the_scanners_pods_take_a_scan_and_nothing_else_does(self):
        """They read whole repositories with open tools: a model's session never goes to one, and no model's pod gets a scan's files."""
        scan = {"start": START, "step": "scan", "try": "1"}
        sites = self.broker.forge_runs.config.sites
        self.rows.says["register"] = {"result": "registered", "kind": "schedule", "words": {"purpose": "scan"}}
        self.rows.says["claim"] = {"result": "claimed", "in": {"work": {"sha256": sha("x"), "bytes": 5, "key": "never/said"}}}
        self.assertEqual(self.register(scan, "scan.yml")[1]["registered"], True, self.last())
        self.assertEqual((self.claim(self.api.add("model-1", 1), scan, job="Scan")[0], self.last()["reason"]), (403, "another_account"), "no scanners' account: no scan is claimed")
        sites["example"] = dataclasses.replace(sites["example"], scan_account="forge-scan")
        self.assertEqual((self.claim(self.api.add("model-1", 1), scan, job="Scan")[0], self.last()["reason"]), (403, "another_account"))
        pod = self.api.add("scan-1", 2, account="forge-scan")
        self.assertEqual((self.claim(pod)[0], self.last()["reason"]), (403, "another_account"), "a model's step")
        plain = {"run_id": "41", "run_attempt": "1", "purpose": "author", "job_token": self.forge.job(41, "Agent")}
        self.assertEqual(self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {pod}"}, "x", json.dumps(plain).encode())[0], 403)
        self.assertEqual(self.last()["reason"], "another_account")
        self.assertEqual(self.rows.count("claim"), 0, "nothing of the run is spent")
        status, answer = self.claim(pod, scan, job="Scan")
        self.assertEqual((status, set(answer)), (200, {"chain"}), self.last())      # its files: no account, no key, no session
        self.assertEqual([name for chain in runchain.CHAINS.values() for name, step in chain.steps.items() if step.scanners], ["scan"])


class Schedule(ChainCase):
    """A scheduled job as a chain: `prepare`, the model in the room, `file`."""
    kinds = ("work", "schedule")
    hand = {"hand_start": {"workflow": HAND, "actors": {"builder": 12}, "targets": ["sandbox"]}}
    BEGIN = {"schema": 1, "start": START, "kind": "schedule", "name": "schedule shift-doctor", "words": {"schedule": "shift-doctor", "account": "1"}}
    MODEL = {"start": START, "step": "model", "try": "1"}

    def step(self, name):
        self.is_step(name, {"prepare": "schedule.yml", "scanned": "schedule-scanned.yml", "file": "schedule-file.yml", "report": "schedule-report.yml"}[name], name="schedule shift-doctor", about={})

    def test_the_tick_begins_it_and_every_failure_goes_to_the_filing_step(self):
        self.rows.says["begin"] = {"result": "begun"}
        self.assertEqual(self.chain("start", self.BEGIN, home_run("tick.yml"))[0], 200, self.lines[-1])
        asked = self.rows.last("begin")
        self.assertEqual((asked["kind"], asked["step"], asked["else"], asked["words"]), ("schedule", "prepare", "file", self.BEGIN["words"]))
        # Not its own files, not a job's dispatch, and not by hand: the hand's list is of targets of work.
        self.look.starters["41"] = ("builder", 12)
        for claims in (home_run("schedule.yml"), home_run("schedule-file.yml"), home_run("tick.yml", actor="forgejo-actions"), home_run("canary-start.yml", actor="builder")):
            self.assertEqual(self.chain("start", self.BEGIN, claims)[0], 403, claims)
        self.assertEqual(self.rows.count("begin"), 1)

    def test_a_first_step_with_nothing_to_do_closes_it_or_asks_for_the_model(self):
        self.step("prepare")
        self.rows.says["end"], self.rows.says["ask"] = {"result": "over"}, {"step": "model", "try": 1, "state": "asked", "send": ["in"]}
        for to in ("over", "stop"):
            self.assertEqual(self.chain("end", {"to": to, "why": "not due any more"}, GRANT)[0], 200, to)
        ask = {"step": "model", "purpose": "schedule", "account": 2, "session_anchor": "st-1", "files": {"in": {"sha256": sha("x"), "bytes": 5}}}
        for purpose in ("schedule", "schedule-local"):
            self.assertEqual(self.chain("ask", {**ask, "purpose": purpose}, GRANT)[0], 200, self.lines[-1])
        asked = self.rows.last("ask")
        self.assertEqual((asked["by"], asked["place"], asked["then"], asked["else"]), ("prepare", "room", "file", "file"))
        for bad in ({"purpose": "author"}, {"purpose": "review-gate"}, {"purpose": "tests"}, {"step": "agent"}, {"step": "file"}, {"step": "prepare"}):
            self.assertEqual(self.chain("ask", {**ask, **bad}, GRANT)[0], 403, bad)
        self.assertEqual(self.rows.count("ask"), 2)

    def test_what_needs_no_model_goes_straight_to_the_filing_file(self):
        """A room that is gone would keep a model's run waiting for a day: the shift doctor's findings don't go through one."""
        self.step("prepare")
        self.rows.says["ask"] = {"step": "report", "try": 1, "state": "asked", "send": ["state"]}
        ask = {"step": "report", "purpose": "report", "files": {"state": {"sha256": sha("x"), "bytes": 5}}}
        status, answer = self.chain("ask", ask, GRANT)
        self.assertEqual((status, answer["send"], len(answer["grant"])), (200, ["state"], 43), self.lines[-1])
        asked = self.rows.last("ask")
        self.assertEqual((asked["place"], asked["then"], asked["else"], asked["words"]), ("home", None, "file", {"purpose": "report"}))
        # The store takes no other form: only a room's step has one after it, and none is its own way out.
        self.assertNotIn(asked["step"], (asked["else"], asked["then"]))
        for bad in ({"purpose": "schedule"}, {"purpose": "tests"}, {"step": "model"}, {"step": "file"}):
            self.assertEqual(self.chain("ask", {**ask, **bad}, GRANT)[0], 403, bad)
        for more in ({"account": 1}, {"session_anchor": "st-1"}, {"acts": 1}):
            self.assertEqual(self.chain("ask", {**ask, **more}, GRANT)[0], 400, more)
        self.assertEqual(self.rows.count("ask"), 1)
        for name in ("file", "report"):
            self.step(name)
            self.assertEqual(self.chain("ask", ask, GRANT)[0], 403, "a step that files starts nothing")

    def test_the_scanners_get_files_alone_and_larger_ones_and_hand_on_to_home(self):
        self.step("prepare")
        self.rows.says["ask"] = {"step": "scan", "try": 1, "state": "asked", "send": ["work"]}
        most = runchain.MAX_SCAN_IN_BYTES
        ask = {"step": "scan", "purpose": "scan", "files": {"work": {"sha256": sha("x"), "bytes": most}}}
        self.assertEqual(self.chain("ask", ask, GRANT)[0], 200, self.lines[-1])
        asked = self.rows.last("ask")
        self.assertEqual((asked["place"], asked["then"], asked["else"], asked["words"]), ("room", "scanned", "file", {"purpose": "scan"}))
        self.assertEqual(self.chain("ask", {**ask, "files": {"work": {"sha256": sha("x"), "bytes": most + 1}}}, GRANT), (413, {"error": "too_big", "bytes": most + 1, "limit": most}))
        # The larger size is this step's alone, and it is given nothing that names an account.
        self.assertEqual(self.chain("ask", {"step": "model", "purpose": "schedule", "account": 1, "files": ask["files"]}, GRANT)[1].get("limit"), runchain.MAX_IN_BYTES)
        for more in ({"account": 1}, {"session_anchor": "st-1"}, {"google": ["a"]}):
            self.assertEqual(self.chain("ask", {**ask, **more}, GRANT)[0], 400, more)
        self.assertIn("scan", runchain.FILES_ONLY)
        # Between the two rooms: the model and nothing else.
        self.step("scanned")
        self.assertEqual(self.chain("ask", ask, GRANT)[0], 403)
        self.assertEqual(self.chain("ask", {"step": "report", "purpose": "report", "files": {}}, GRANT)[0], 403)
        self.assertEqual(self.chain("end", {"to": "over", "why": "no"}, GRANT)[0], 403)
        self.assertEqual(self.chain("ask", {"step": "model", "purpose": "schedule-local", "account": 1, "files": {"scan": {"sha256": sha("f"), "bytes": 9}}}, GRANT)[0], 200, self.lines[-1])

    def test_the_filing_step_ends_it_with_its_receipt_and_asks_for_nothing(self):
        for name in ("file", "report"):
            with self.subTest(step=name):
                self.ends(name)

    def ends(self, name):
        self.step(name)
        self.rows.says["end"] = {"result": "over"}
        receipt = "run 812 asked 3 in forge issues 100431 100432"
        self.assertEqual(self.chain("end", {"to": "over", "why": receipt}, GRANT)[0], 200)
        self.assertEqual(self.rows.last("end")["why"], receipt, "word for word: the tick reads it")
        self.assertEqual(self.chain("end", {"to": "stop"}, GRANT)[0], 403)
        self.assertEqual(self.chain("ask", {"step": "model", "purpose": "schedule", "account": 1, "files": {}}, GRANT)[0], 403)

    def test_no_step_of_it_begins_another_schedule_or_reads_an_ended_one(self):
        """The store tells tickets apart by `repo`, `issue` and `subject`, and a schedule has none: to it, any other would be the same one's next round."""
        again = {"start": "st-" + "c" * 32, "name": "schedule goal-keeper", "words": {"schedule": "goal-keeper", "account": "1"}}
        for name in ("prepare", "file", "report"):
            self.step(name)
            self.assertEqual(self.chain("end", {"to": "over", "next": again}, GRANT)[0], 403, name)
            self.assertEqual(self.chain("earlier", {"earlier": "st-" + "e" * 32}, GRANT)[0], 403, name)
        self.assertEqual((self.rows.count("end"), self.rows.count("earlier")), (0, 0))

    def test_a_room_s_run_never_claims_the_report(self):
        self.pod = self.api.add("model-1", 1)
        self.rows.says["register"] = {"result": "registered", "kind": "schedule", "words": {"purpose": "report"}}
        claims = forge_run(repository=ROOM, sub=f"repo:{ROOM}:ref:refs/heads/main", workflow_ref=f"{ROOM}/.forgejo/workflows/schedule.yml@refs/heads/main")
        self.now += 1
        body = json.dumps({**self.MODEL, "step": "report"}).encode()
        self.assertEqual(self.ask(sign({**claims, "iat": self.now - 5}, key="forge", kid="forge-1"), body=body)[0], 403)

    def test_nothing_of_it_is_kept_for_a_next_round(self):
        self.step("file")
        self.assertEqual((self.chain("end", {"to": "over", "keep": True}, GRANT)[0], self.rows.count("end")), (403, 0))
        self.assertEqual(self.chain("end", {"to": "over"}, GRANT)[0], 200)

    def test_the_model_s_run_is_claimed_as_a_schedule_s_and_as_nothing_else(self):
        self.rows.says["claim"] = {"result": "claimed", "in": {"in": {"sha256": sha("x"), "bytes": 5, "key": "never/said"}}}
        claims = forge_run(repository=ROOM, sub=f"repo:{ROOM}:ref:refs/heads/main", workflow_ref=f"{ROOM}/.forgejo/workflows/schedule.yml@refs/heads/main")

        def register(kind="schedule", purpose="schedule", step=None):
            self.rows.says["register"] = {"result": "registered", "kind": kind, "words": {"purpose": purpose, "account": 1}}
            self.now += 1
            return self.ask(sign({**claims, "iat": self.now - 5}, key="forge", kid="forge-1"), body=json.dumps(step or self.MODEL).encode())[0]

        def claim(job):
            body = {"run_id": "41", "run_attempt": "1", "job_token": self.forge.job(41, job), **self.MODEL}
            return self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {self.pod}"}, "192.0.2.10", json.dumps(body).encode())[:2]

        self.pod = self.api.add("model-1", 1)
        self.assertEqual(register(purpose="author"), 403, "a purpose the business's schedule.yml has not")
        self.assertEqual(register(kind="work", step={**self.MODEL, "step": "agent"}), 403, "another kind's step, of another file")
        self.assertEqual(register(), 200, self.last())
        self.assertEqual(claim("gate")[0], 409, "the job `Model` alone was registered")
        status, answer = claim("Model")
        self.assertEqual((status, answer["token"], answer["chain"]["step"]), (200, test_broker.ACCOUNT_ONE, "model"), self.last())


class Configuration(unittest.TestCase):
    def test_every_step_s_file_is_one_the_engine_may_start(self):
        straight = []
        for kind, chain in runchain.CHAINS.items():
            files = [s.workflow for s in chain.steps.values() if s.place == "home"]
            self.assertEqual(len(files), len(set(files)), "a home file is one step")
            for name, step in chain.steps.items():
                start = forgestart.STARTS[runchain.start_kind(step.workflow)]
                self.assertEqual(start.workflow, step.workflow)
                self.assertEqual(set(start.inputs), {"start", "step", "try"})
                for other in (*step.asks, *([step.then] if step.then else [])):
                    # In turn: what comes from the room is looked at by a home step. Straight on to another home step goes only what
                    # has a purpose of its own there, and it is never where a failure goes (the store refuses that).
                    if chain.steps[other].place == step.place:
                        straight.append((kind, name, other))
                        after = chain.steps[other]
                        self.assertEqual((step.place, bool(after.purposes), after.job, after.then, other != chain.last), ("home", True, "", "", True))
                self.assertEqual(bool(step.job and step.purposes and step.then), step.place == "room", name)
                self.assertFalse(step.place == "room" and step.asks, f"{name}: a room step asks for nothing")
                reached, ahead = set(), [name]                  # through home steps alone: no round without a room's result in it
                while ahead:
                    ahead = [o for at in ahead for o in chain.steps[at].asks if chain.steps[o].place == "home" and o not in reached]
                    reached.update(ahead)
                self.assertNotIn(name, reached)
            self.assertTrue(chain.steps[chain.last].ends)
        self.assertEqual(straight, [("schedule", "prepare", "report")])
        self.assertEqual([kind for kind, chain in runchain.CHAINS.items() if chain.rounds], ["work"], "only a ticket has a next round")

    def test_a_file_that_is_wrong_stops_the_broker(self):
        def bad(change):
            data = json.loads(json.dumps(CONFIG))
            change(data)
            with self.assertRaises(runchain.ChainConfigError):
                runchain.parse_chain_config(json.dumps(data), {"example"})
        one = lambda data: data["businesses"]["example"]  # noqa: E731
        good = {"workflow": HAND, "actors": {"builder": 12}, "targets": ["sandbox"]}
        for change in (lambda d: d.pop("storage"), lambda d: d.update(more=1), lambda d: d["businesses"].update(other=one(d)), lambda d: one(d).update(room=REPO),
                       lambda d: one(d).update(homes=[]), lambda d: one(d).update(kinds=["x"]), lambda d: d.update(files_url="http://elsewhere/x"),
                       lambda d: d["storage"].update(bucket="A"), lambda d: d["storage"].update(endpoint="http://x/y"),
                       *(lambda d, m=m: one(d).update(hand_start={**good, **m}) for m in ({"workflow": ".github/workflows/x.yml"}, {"actors": {"forge-engine": 3}}, {"actors": {"b": True}},
                                                                                         {"actors": {}}, {"targets": []}, {"targets": ["../x"]}, {"more": 1}, {"kinds": []}, {"kinds": ["review"]}, {"kinds": "work"}))):
            bad(change)
        site = chain_config(hand_start=good).sites["example"]
        self.assertEqual((site.hand_ids, site.hand_targets, site.hand_workflow), ((("builder", 12),), ("sandbox",), HAND))
        self.assertEqual(site.hand_kinds, ("work",), "a work chain and no other, unless it says so")

    def test_what_the_engine_may_start_and_where(self):
        kinds = runchain.allowed(chain_config().sites["example"])
        self.assertEqual(kinds["chain:work.yml"], {REPO, ROOM})
        self.assertEqual((kinds["chain:gate.yml"], kinds["chain:work-finish.yml"]), ({ROOM}, {REPO}))


class Wired(ChainCase):
    def test_a_store_s_answer_cut_short_is_none(self):
        class Short(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.wfile.write(b"HTTP/1.1 " + self.path[1:4].encode() + b" X\r\nTransfer-Encoding: chunked\r\n\r\n20\r\n{\"steps\"")

            def log_message(self, *_):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Short)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for status in (200, 503):
            with self.assertRaises(broker.SessionsError):
                broker._ghost_store_send("POST", f"http://127.0.0.1:{server.server_address[1]}/{status}", {}, b"{}", 5)

    def test_the_oldest_chain_is_seen_behind_many_newer_ones(self):
        def row(key, state="open", at="2026-12-22T10:00:00Z"):
            return {"start": key, "home": "example/agents", "name": "x", "state": state, "why": "gone" if state == "failed" else None, "created_at": at, "over_at": None}
        pages = {None: {"chains": [row("n1"), row("n2")], "more": True, "kept": {}}, "n2": {"chains": [row("old", at="2026-12-20T10:00:00Z"), row("bad", "failed")], "more": False, "kept": {}}}

        class Chain:
            taken_twice = ()

            def ask_store(self, _business, _do, **more):
                return pages[more["before"]]
        said = runchain.observed(Chain(), "example", {}, runchain._moment("2026-12-22T10:00:00Z"))
        self.assertEqual((said["open"], said["oldest_seconds"], [c["start"] for c in said["failed"]]), (3, 172800, ["bad"]))
        self.assertEqual((said["no_room"], said["not_kept"]), (0, []), "a store from before the word")
        full = [{**row(f"f{n}", "over"), "not_kept": "no_room"} for n in range(30)]
        others = [{**row(why, "over"), "not_kept": why} for why in ("too_big", "never_copied", "no_result", "no_ticket")]
        pages = {None: {"chains": full + others, "more": False, "kept": {}}}
        said = runchain.observed(Chain(), "example", {}, runchain._moment("2026-12-22T10:00:00Z"))
        self.assertEqual((said["no_room"], [c["why"] for c in said["not_kept"]]), (30, ["too_big", "never_copied"]))

    def test_the_listener_writes_down_a_request_that_failed(self):
        server, _keeper = broker.run_chain_for(self.broker, chain_config(), {"example": "http://127.0.0.1:9"}, ("127.0.0.1", 0))
        self.addCleanup(server.server_close)
        try:
            raise KeyError("x")
        except KeyError:
            server.handle_error(None, ("192.0.2.9", 1))
        self.assertEqual((self.lines[-1]["event"], self.lines[-1]["reason"]), ("error", "KeyError"))


REVIEW = {"schema": 1, "start": START, "kind": "review", "name": "review app#100012 " + "a" * 40, "words": {"repo": "app", "pr": "100012", "sha": "a" * 40, "author_family": "gpt"}}


class Review(ChainCase):
    """A pull request's review is a chain of its own; each room file serves both kinds."""
    kinds = ("work", "review")

    def setUp(self):
        super().setUp()
        self.rows.says["ask"] = {"step": "gate", "try": 1, "state": "ready", "send": []}

    def asks(self, step, purpose, **more):
        return self.chain("ask", {"step": step, "purpose": purpose, "account": 1, "files": {"work": {"from": "gate/work"}}, **more}, GRANT)[0]

    def test_it_begins_with_the_read_and_every_failure_goes_to_the_report(self):
        self.rows.says["begin"] = {"result": "begun"}
        self.assertEqual(self.chain("start", REVIEW, home_run("tick.yml")), (200, {"schema": 1, "result": "begun"}), self.lines[-1])
        self.assertEqual({k: self.rows.last("begin")[k] for k in ("kind", "step", "else", "words", "name")},
                         {"kind": "review", "step": "read", "else": "report", "words": REVIEW["words"], "name": REVIEW["name"]})

    def test_it_begins_only_where_the_setting_names_it(self):
        self.broker.run_chain.config = chain_config()
        self.assertEqual(self.chain("start", REVIEW, home_run("tick.yml")), (409, {"error": "not_there"}))

    def test_each_home_step_asks_for_its_own_next_step_alone(self):
        for step, file, asked, purpose in (("read", "review.yml", "gate", "review-gate"), ("decide", "review-decide.yml", "second-review", "review")):
            self.is_step(step, file)
            self.assertEqual(self.asks(asked, purpose), 200, self.lines[-1])
            self.assertEqual({k: self.rows.last("ask")[k] for k in ("step", "then", "else")}, {"step": asked, "then": "decide" if asked == "gate" else "report", "else": "report"})
            for other, what in (("agent", "author"), ("tests", "tests"), ("second-review" if step == "read" else "gate", "review"), (asked, "author"), (asked, "second-review")):
                self.assertEqual(self.asks(other, what), 403, (step, other, what))
        self.is_step("report", "review-report.yml")
        self.assertEqual([self.asks(step, what) for step, what in (("gate", "review-gate"), ("second-review", "review"))], [403, 403])

    def test_only_the_report_ends_it(self):
        self.rows.says["end"] = {"result": "over"}
        for step, file, over, stop in (("read", "review.yml", 403, 200), ("decide", "review-decide.yml", 403, 200), ("report", "review-report.yml", 200, 403)):
            self.is_step(step, file)
            self.assertEqual([self.chain("end", {"to": to}, GRANT)[0] for to in ("over", "stop")], [over, stop], step)

    def test_no_step_of_it_begins_another_round_or_reads_an_earlier_one(self):
        self.rows.says["end"] = self.rows.says["earlier"] = {"result": "over"}
        self.is_step("report", "review-report.yml", name=REVIEW["name"])
        again = {"start": "st-" + "c" * 32, "name": REVIEW["name"], "words": REVIEW["words"]}
        self.assertEqual(self.chain("end", {"to": "over", "next": again}, GRANT)[0], 403)
        self.assertEqual(self.chain("earlier", {"earlier": "st-" + "e" * 32}, GRANT)[0], 403)
        self.assertEqual((self.rows.count("end"), self.rows.count("earlier")), (0, 0))

    def test_a_work_run_s_decision_is_not_a_review_s(self):
        self.is_step("decide", "work-decide.yml")
        self.assertEqual((self.asks("second-review", "review"), self.asks("second-review", "second-review")), (403, 200))

    def test_the_second_reader_gets_a_review_s_account(self):
        step = {"start": START, "step": "second-review", "try": "1"}
        claims = forge_run(repository=ROOM, sub=f"repo:{ROOM}:ref:refs/heads/main", workflow_ref=f"{ROOM}/.forgejo/workflows/second-review.yml@refs/heads/main")
        for number, (purpose, expected) in enumerate((("review", 200), ("author", 403))):
            self.rows.says["register"] = {"result": "registered", "kind": "review", "words": {"purpose": purpose, "account": 1}}
            token = sign({**claims, "run_id": str(41 + number)}, key="forge", kid="forge-1")
            self.assertEqual(self.ask(token, body=json.dumps(step).encode())[0], expected, self.last())

    def test_a_claim_for_another_chain_gets_no_account(self):
        """The store says whose step a run is (its `_mine`): the broker tells it the run's proven number, and a refusal gives nothing."""
        self.rows.says["register"] = {"result": "registered", "kind": "review", "words": {"purpose": "review", "account": 1}}
        self.rows.says["claim"] = {"refused": "another_run"}
        step = {"start": START, "step": "second-review", "try": "1"}
        claims = forge_run(repository=ROOM, sub=f"repo:{ROOM}:ref:refs/heads/main", workflow_ref=f"{ROOM}/.forgejo/workflows/second-review.yml@refs/heads/main")
        self.assertEqual(self.ask(sign(claims, key="forge", kid="forge-1"), body=json.dumps(step).encode())[0], 200, self.last())
        other = "st-" + "b" * 32
        body = {"run_id": "41", "run_attempt": "1", "job_token": self.forge.job(41, "Second review"), **step, "start": other}
        answer = self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {self.api.add('model-1', 1)}"}, "192.0.2.10", json.dumps(body).encode())[:2]
        self.assertEqual(answer, (409, {"error": "another_run"}))
        self.assertEqual((self.rows.last("claim")["start"], self.rows.last("claim")["run"]), (other, "41"))


class Off(RunCase):
    def test_nothing_changes_without_a_configuration(self):
        for what in ("start", "show", "open", "take", "ask", "end", "earlier"):
            self.assertEqual(self.broker.handle("POST", f"/v1/chain/{what}", {"authorization": "Bearer x"}, "192.0.2.9", b"{}")[0], 404)
        self.assertEqual(self.broker.handle("GET", "/v1/chain/show", {}, "192.0.2.9", b"")[0], 405)
        # A run that names a start is what it was: a request with words nobody knows.
        body = json.dumps({"start": START, "step": "agent", "try": "1"}).encode()
        self.assertEqual(self.ask(sign(forge_run(), key="forge", kid="forge-1"), body=body)[0], 403)
        self.assertEqual(self.register()[0], 200)
        self.assertEqual(self.claim(self.api.add("model-1", 1))[0], 200)


del RunCase             # imported to build on, not to run again here

if __name__ == "__main__":
    unittest.main()
