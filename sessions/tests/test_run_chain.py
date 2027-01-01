"""A ghost's run on the lab forge as a chain of runs (docs/sessions.md, "The
run chain"; chainrows.py; migration 115): the rows move forward only, every
ask may be sent twice, a grant opens its own files alone, what got lost is
found, and what a run was started for never changes.

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_run_chain.py -v
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import sys
import unittest
from unittest import mock
import uuid
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import chainrows  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN  # noqa: E402

HOME, ROOM = "bromigos/agents", "bromigos/ghost-runs"
WORDS = {"repo": "app", "issue": "7"}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def new_start() -> str:
    return "st-" + uuid.uuid4().hex


class Checks(unittest.TestCase):
    def test_only_the_exact_form_is_an_ask(self):
        good = {"schema": 1, "do": "sent", "start": "st-" + "a" * 32, "step": "agent", "try": 1, "turn": 1, "run": "5", "repository": ROOM, "workflow": "work.yml", "proved": "answer"}
        self.assertEqual(chainrows.check(good), good)
        for bad in ({"schema": 2}, {"do": "drop"}, {"do": None}, {"start": "12"}, {"start": good["start"] + "\n"}, {"step": "Agent"}, {"try": 0}, {"try": 4}, {"try": "1"},
                    {"try": True}, {"run": 5}, {"run": "0"}, {"repository": "x"}, {"workflow": "../work.yml"}, {"proved": "said"}, {"more": 1}):
            self.assertIsNone(chainrows.check({**good, **bad}), bad)
        self.assertIsNone(chainrows.check({k: v for k, v in good.items() if k != "try"}))
        self.assertIsNone(chainrows.check([]))

    def test_what_comes_back_from_the_room_is_always_looked_at(self):
        ask = {"schema": 1, "do": "ask", "start": "st-" + "a" * 32, "by": "prepare", "by_try": 1, "run": "5", "step": "agent", "place": "room", "then": "verify",
               "else": "finish", "words": {}, "files": {}, "grant": "0" * 64, "seconds": 60}
        self.assertIsNotNone(chainrows.check(ask))
        self.assertIsNone(chainrows.check({**ask, "then": None}))
        self.assertIsNone(chainrows.check({**ask, "place": "home"}))
        self.assertIsNotNone(chainrows.check({**ask, "place": "home", "then": None}))
        for same in ({"then": "agent"}, {"else": "agent"}):
            self.assertIsNone(chainrows.check({**ask, **same}), "no step comes after itself")

    def test_the_files_of_an_ask(self):
        ok = {"sha256": "0" * 64, "bytes": 1}
        for good in ({}, {"in": ok}, {"in": {**ok, "shared": "app@" + "b" * 40}}, {"change": {"from": "agent/out/out"}}):
            self.assertTrue(chainrows._files(good), good)
        for bad in (None, [], {"In": ok}, {"in": {}}, {"in": {**ok, "bytes": 0}}, {"in": {**ok, "bytes": True}}, {"in": {**ok, "shared": "app"}}, {"in": {**ok, "key": "x"}},
                    {"in": {"from": "agent/out"}}, {"in": {"from": "agent/up/out"}}, {"in": {"from": 1}}, {"in": {"from": "agent/out/out", **ok}},
                    {f"f{n}": ok for n in range(7)}):
            self.assertFalse(chainrows._files(bad), bad)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class RunChain(T.DatabaseCase):
    def setUp(self):
        self.start, self.run_number = new_start(), int(uuid.uuid4().int % 10 ** 12) + 1
        self.shift = timedelta(0)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant_id())
            for table in ("run_chain", "run_chain_object"):       # each test looks at its own chains alone
                conn.execute(f"DELETE FROM {table}")

    def tenant_id(self, slug="bromigos"):
        return next(t.id for t in self.config.tenants.values() if t.slug == slug) if isinstance(self.config.tenants, dict) else next(
            t.id for t in self.config.tenants if t.slug == slug)

    # ---- asking, over the port as the broker does; `later` moves the clock

    def post(self, body, token="writer_broker", tenant="bromigos"):
        return self.writer.handle("POST", "/v1/chain", {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": tenant}, "192.0.2.1",
                                  json.dumps(body).encode())[:2]

    def do(self, what, **more):
        body = {"schema": 1, "do": what, **more}
        if self.shift:
            asked = chainrows.check(body)
            self.assertIsNotNone(asked, body)
            with self.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, self.tenant_id())
                return chainrows.answer(conn, self.tenant_id(), asked, datetime.now(timezone.utc) + self.shift)
        status, answer = self.post(body)
        self.assertEqual(status, 200, (body, answer))
        return answer if isinstance(answer, dict) else json.loads(answer)

    def at(self, step, number=1, start=None):
        return {"start": start or self.start, "step": step, "try": number}

    def begin(self, start=None, **more):
        return self.do("begin", **{**dict(start=start or self.start, home=HOME, kind="work", name="work app#7 new a3", words=WORDS, step="prepare"), "else": "finish", **more})

    def new_run(self) -> str:
        self.run_number += 1
        return str(self.run_number)

    def go(self, step, number=1, start=None, repository=HOME) -> str:
        """The row is taken and the forge answers: the run it started."""
        taken = {(s["start"], s["step"], s["try"]): s["turn"] for s in self.do("take", most=20)["steps"]}
        self.assertIn((start or self.start, step, number), taken)
        run = self.new_run()
        self.assertEqual(self.do("sent", **self.at(step, number, start), turn=taken[(start or self.start, step, number)], run=run, repository=repository, workflow="work.yml", proved="answer")["result"], "kept")
        return run

    def on(self, step, number=1, start=None) -> str:
        """As `go`, and its job took it: from here an end without a result is one of its tries."""
        run = self.go(step, number, start)
        self.do("open", **self.at(step, number, start), run=run, grant=sha(f"on {run}"), seconds=3600)
        return run

    def fail_all(self, step) -> str:
        """A room step out of its tries: the run of the chain's last step."""
        for number in (1, 2, 3):
            self.do("ended", **self.at(step, number), run=self.to_claimed(number, step=step)[0], why="failure")
        return self.go("finish")

    def go_all(self, start) -> str:
        """As `go`, when other chains' rows may have been taken along: started here by number alone."""
        self.do("take", most=20)
        run = self.new_run()
        self.do("sent", **self.at("prepare", start=start), turn=1, run=run, repository=HOME, workflow="work.yml", proved="answer")
        return run

    def ask(self, by, run, step="agent", files=None, then="verify", number=1, start=None, grant=None, words=None):
        self.last = grant or sha(uuid.uuid4().hex)
        return self.do("ask", **{"start": start or self.start, "by": by, "by_try": number, "run": run, "step": step, "place": "room", "then": then, "else": "finish",
                                 "words": words or {"purpose": "author"}, "files": {"in": {"sha256": sha("in"), "bytes": 9}} if files is None else files,
                                 "grant": self.last, "seconds": 3600})

    def send(self, grant, step, name, text, size=None):
        put = self.do("put", grant=grant, step=step, name=name, sha256=sha(text), bytes=size or len(text))
        return put if put.get("refused") else self.do("kept", grant=grant, step=step, name=name, key=put["key"], sha256=sha(text))

    def to_agent(self, start=None):
        """A chain whose agent step is ready."""
        self.begin(start)
        run = self.go("prepare", start=start)
        self.ask("prepare", run, start=start, files={"in": {"sha256": sha("in"), "bytes": 2}})
        self.assertEqual(self.send(self.last, "agent", "in", "in")["state"], "ready")
        return run

    def to_claimed(self, number=1, start=None, step="agent"):
        """The agent's run is registered and its model job has claimed: (run, grant)."""
        run, grant = self.go(step, number, start, ROOM), sha(uuid.uuid4().hex)
        self.assertEqual(self.do("register", **self.at(step, number, start), place="room", run=run)["result"], "registered")
        claimed = self.do("claim", **self.at(step, number, start), run=run, pod="forge-run-x1", grant=grant, seconds=3600)
        self.assertEqual(claimed["result"], "claimed", claimed)
        return run, grant

    def show(self, **more):
        return self.do("show", **{"home": None, "kind": None, "hours": 0, "before": None, "most": 200, **more})

    def states(self, start=None):
        chain = next(c for c in self.show()["chains"] if c["start"] == (start or self.start))
        return {s["step"]: (s["state"], s["try"]) for s in chain["steps"]}

    # ---- the straight way

    def test_a_chain_from_start_to_end(self):
        self.assertEqual(self.begin()["result"], "begun")
        self.assertEqual(self.begin()["result"], "same")
        self.assertEqual(self.begin(words={"repo": "other"})["refused"], "asked_differently")
        prepare = self.go("prepare")
        opened = self.do("open", **self.at("prepare"), run=prepare, grant=sha("g0"), seconds=3600)
        self.assertEqual((opened["words"], opened["name"], opened["failed"]), (WORDS, "work app#7 new a3", None))
        self.assertEqual(self.ask("prepare", prepare, files={"in": {"sha256": sha("in"), "bytes": 2}}), {"schema": 1, "step": "agent", "try": 1, "state": "asked", "send": ["in"]})
        self.assertEqual(self.do("take", most=20)["steps"], [], "a step without its files is not started")
        kept = self.send(self.last, "agent", "in", "in")
        self.assertEqual((kept["state"], kept["done"]), ("ready", {"run": prepare, "step": "prepare"}))
        self.assertEqual(self.send(self.last, "agent", "in", "in"), kept, "said again to who lost it")
        self.assertEqual(self.states(), {"prepare": ("result", 1), "agent": ("ready", 1)})
        run, grant = self.to_claimed()
        self.assertEqual(self.do("file", grant=grant, step="agent", way="in", name="in")["sha256"], sha("in"))
        self.send(grant, "agent", "session", "words")
        self.assertEqual(self.states()["agent"], ("claimed", 1))
        self.assertEqual(self.send(grant, "agent", "out", "work")["state"], "result")
        # The next step is there in the same moment, and the grant is no more.
        self.assertEqual(self.states(), {"prepare": ("result", 1), "agent": ("result", 1), "verify": ("ready", 1)})
        for name in ("out", "session", "more"):
            self.assertEqual(self.do("put", grant=grant, step="agent", name=name, sha256=sha("x"), bytes=1)["refused"], "no_grant")
        # Whoever lost the last answers asks again and hears the same.
        said = self.do("put", grant=grant, step="agent", name="out", sha256=sha("work"), bytes=4)
        self.assertTrue(said["kept"])
        again = {"step": "agent", "name": "out", "key": said["key"], "sha256": sha("work")}
        for _ in range(2):
            self.assertEqual({k: v for k, v in self.do("kept", grant=grant, **again).items() if k != "schema"}, {"result": "kept", "state": "result", "done": {"run": run, "step": "agent"}})
        self.assertIsNone(self.send(grant, "agent", "session", "words")["done"], "the words completed nothing, then or now")
        for other in ({"grant": sha("nobody")}, {"grant": grant, "sha256": sha("x")}, {"grant": grant, "name": "session"}, {"grant": grant, "key": "r/other"}):
            self.assertEqual(self.do("kept", **{**again, **other})["refused"], "no_grant", other)
        self.assertEqual(self.do("file", grant=grant, step="agent", way="in", name="in")["refused"], "no_grant")
        verify = self.go("verify")
        opened = self.do("open", **self.at("verify"), run=verify, grant=sha("g1"), seconds=3600)
        self.assertEqual(opened["steps"]["agent"]["files"]["out"]["out"], {"sha256": sha("work"), "bytes": 4, "kept": True, "run": run})
        self.assertEqual(self.do("file", grant=sha("g1"), step="agent", way="out", name="out")["bytes"], 4)
        # The tests get what is there already, by name: nothing is sent, so the step is ready at once.
        self.assertEqual(self.ask("verify", verify, "tests", {"in": {"from": "agent/in/in"}, "change": {"from": "agent/out/out"}}, then="judge")["state"], "ready")
        # The asking run is done with that, and reads no more.
        self.assertEqual(self.do("open", **self.at("verify"), run=verify, grant=sha("g2"), seconds=3600)["refused"], "over")
        self.assertEqual(self.do("file", grant=sha("g1"), step="agent", way="out", name="out")["refused"], "no_grant")
        tests = self.go("tests", repository=ROOM)
        self.do("register", **self.at("tests"), place="room", run=tests)
        self.assertEqual(sorted(self.do("claim", **self.at("tests"), run=tests, pod="p", grant=sha("g3"), seconds=3600)["in"]), ["change", "in"])
        self.send(sha("g3"), "tests", "out", "green")
        judge = self.go("judge")
        self.assertEqual(self.do("end", **self.at("judge"), run=judge, to="stop", why="tests: red", next=None)["result"], "stopped")
        finish = self.go("finish")
        self.assertEqual(self.do("end", **self.at("finish"), run=finish, to="stop", why=None, next=None)["refused"], "the_last_step")
        self.assertEqual(self.do("end", **self.at("finish"), run=finish, to="over", why=None, next=None)["result"], "over")
        self.assertEqual(self.show()["chains"], [])
        # Every run of the chain is tied to the one start, under the name the start had.
        ties = self.do("runs", runs=[prepare, run, verify, tests, judge, finish, "999999999999999"])["runs"]
        self.assertIsNone(ties.pop("999999999999999"))
        self.assertEqual({(t["start"], t["name"]) for t in ties.values()}, {(self.start, "work app#7 new a3")})
        self.assertEqual([ties[r]["step"] for r in (prepare, run, verify, tests, judge, finish)], ["prepare", "agent", "verify", "tests", "judge", "finish"])
        self.assertEqual((ties[run]["repository"], ties[finish]["repository"]), (ROOM, HOME))
        self.assertEqual([t["about"] for t in ties.values()], [WORDS] * 6, "the ticket is the start's, at every step")

    def test_the_machine_a_start_named_is_said_with_each_step_and_is_no_part_of_the_ticket(self):
        self.assertEqual(self.begin(words={**WORDS, "machine": "arm64"})["result"], "begun")
        (row,) = self.do("take", most=20)["steps"]
        self.assertEqual((row["step"], row["machine"]), ("prepare", "arm64"))
        self.shift = timedelta(minutes=30)
        (lost,) = [s for s in self.do("watch", most=20)["steps"] if s["start"] == self.start]
        self.shift = timedelta(0)
        self.assertEqual(lost["machine"], "arm64")
        (shown,) = [c for c in self.show()["chains"] if c["start"] == self.start]
        self.assertEqual(shown["machine"], "arm64")
        # The next round may say another, or none: which machine it needs is asked anew each time.
        self.assertEqual(chainrows._about({**WORDS, "machine": "arm64"}), WORDS)
        other = new_start()
        self.begin(start=other)
        (row,) = self.do("take", most=20)["steps"]
        self.assertNotIn("machine", row)
        self.assertNotIn("machine", next(c for c in self.show()["chains"] if c["start"] == other))

    # ---- who may do what

    def test_only_the_broker_asks(self):
        body = {"schema": 1, "do": "show", "home": None, "kind": None, "hours": 0, "before": None, "most": 1}
        for token in T.TOKEN_FILES:
            if token.startswith("writer_") and not token.startswith("writer_broker"):
                self.assertNotEqual(self.post(body, token=token)[0], 200, token)

    def test_a_chain_is_its_own_companys(self):
        self.to_agent()
        others = [t.slug for t in (self.config.tenants.values() if isinstance(self.config.tenants, dict) else self.config.tenants) if t.slug != "bromigos"]
        self.assertTrue(others)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant_id(others[0]))
            self.assertEqual(chainrows.answer(conn, self.tenant_id(others[0]), {"schema": 1, "do": "show", "home": None, "kind": None, "hours": 0, "before": None, "most": 200})["chains"], [])
            self.assertEqual(conn.execute("SELECT count(*) FROM run_chain_step").fetchone()[0], 0)

    def test_a_claims_grant_opens_its_own_step_alone(self):
        self.to_agent()
        _run, grant = self.to_claimed()
        other = new_start()
        self.to_agent(other)
        _run2, grant2 = self.to_claimed(start=other)
        self.send(grant2, "agent", "session", "secret")
        for step, way, name, why in (("agent", "out", "session", "not_yours"), ("prepare", "in", "in", "not_yours"), ("agent", "in", "session", "no_such_file")):
            self.assertEqual(self.do("file", grant=grant, step=step, way=way, name=name)["refused"], why)
        self.assertEqual(self.do("put", grant=grant, step="verify", name="out", sha256=sha("x"), bytes=1)["refused"], "not_yours")
        self.send(grant, "agent", "out", "mine")
        self.assertEqual(self.states(other)["agent"], ("claimed", 1), "one chain's result is never another's")

    def test_an_askers_grant_only_brings_what_it_said(self):
        self.begin()
        self.ask("prepare", self.go("prepare"), files={"in": {"sha256": sha("in"), "bytes": 2}})
        put = lambda **more: self.do("put", **{**dict(grant=self.last, step="agent", name="in", sha256=sha("in"), bytes=2), **more})  # noqa: E731
        self.assertEqual(put(sha256=sha("other"))["refused"], "other_bytes")
        self.assertEqual(put(bytes=3)["refused"], "other_bytes")
        self.assertEqual(put(name="out")["refused"], "not_yours")
        self.assertEqual(self.do("file", grant=self.last, step="agent", way="in", name="in")["refused"], "not_yours")
        self.assertEqual(self.do("kept", grant=self.last, step="agent", name="in", key="k/1", sha256=sha("in"))["refused"], "other_bytes")

    def test_a_readers_grant_writes_nothing(self):
        self.begin()
        run = self.go("prepare")
        self.do("open", **self.at("prepare"), run=run, grant=sha("r"), seconds=3600)
        self.assertEqual(self.do("put", grant=sha("r"), step="prepare", name="out", sha256=sha("x"), bytes=1)["refused"], "not_yours")

    def test_a_grant_runs_out(self):
        self.to_agent()
        _run, grant = self.to_claimed()
        self.shift = timedelta(hours=1, minutes=1)
        self.assertEqual(self.do("file", grant=grant, step="agent", way="in", name="in")["refused"], "no_grant")

    def test_a_result_is_left_once_and_by_name_once(self):
        self.to_agent()
        _run, grant = self.to_claimed()
        self.do("put", grant=grant, step="agent", name="session", sha256=sha("one"), bytes=3)       # began, and never came
        self.assertEqual(self.send(grant, "agent", "session", "two")["result"], "kept")
        self.assertEqual(self.do("put", grant=grant, step="agent", name="session", sha256=sha("three"), bytes=5)["refused"], "other_bytes")
        self.assertTrue(self.do("put", grant=grant, step="agent", name="session", sha256=sha("two"), bytes=3)["kept"], "the same again is no other")
        for n in range(20):
            last = self.do("put", grant=grant, step="agent", name="out", sha256=sha(str(n)), bytes=1)
        self.assertEqual(last["refused"], "too_many", "a hostile job can't fill the storage")

    # ---- a run says who it is, and only the one the broker started counts

    def test_another_run_and_an_old_try_get_nothing(self):
        self.to_agent()
        run = self.go("agent", repository=ROOM)
        for what, more in (("register", {"place": "room"}), ("claim", {"pod": "p", "grant": sha("a"), "seconds": 60})):
            self.assertEqual(self.do(what, **self.at("agent"), run="1", **more)["refused"], "another_run")
            self.assertEqual(self.do(what, **self.at("agent", 2), run=run, **more)["refused"], "old_try")
            self.assertEqual(self.do(what, **self.at("nothing"), run=run, **more)["refused"], "unknown")
        self.assertEqual(self.do("claim", **self.at("agent"), run=run, pod="p", grant=sha("a"), seconds=60)["refused"], "not_registered")
        self.do("register", **self.at("agent"), place="room", run=run)
        self.assertEqual(self.do("claim", **self.at("agent"), run=run, pod="p", grant=sha("a"), seconds=60)["result"], "claimed")
        self.assertEqual(self.do("claim", **self.at("agent"), run=run, pod="q", grant=sha("b"), seconds=60)["refused"], "claimed_before")
        self.assertEqual(self.do("open", **self.at("agent"), run=run, grant=sha("c"), seconds=60)["refused"], "another_step", "a room's run reads as a home run never")
        prepare = self.do("runs", runs=[run])["runs"][run]
        self.assertEqual(prepare["step"], "agent")

    def test_a_home_run_registers_as_no_room_run(self):
        self.begin()
        run = self.go("prepare")
        self.assertEqual(self.do("register", **self.at("prepare"), place="room", run=run)["refused"], "another_step")
        self.assertEqual(self.do("claim", **self.at("prepare"), run=run, pod="p", grant=sha("a"), seconds=60)["refused"], "another_step")

    def test_what_a_run_was_started_for_never_changes(self):
        self.begin()
        run = self.go("prepare")
        other = new_start()
        self.begin(other)
        self.do("take", most=20)
        said = dict(turn=1, run=run, repository=HOME, workflow="work.yml", proved="inputs")
        self.assertEqual(self.do("sent", **self.at("prepare", start=other), **said)["refused"], "another_start")
        self.assertEqual(self.do("sent", **self.at("prepare"), **said)["result"], "same")
        self.assertEqual(self.do("sent", **self.at("prepare"), **{**said, "run": "77"})["refused"], "another_run")
        for change in ("UPDATE run_chain_run SET name = 'x'", "DELETE FROM run_chain_run"):
            with self.assertRaises(Exception) as raised, self.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, self.tenant_id())
                conn.execute(change)
            self.assertIn("permission denied", str(raised.exception))

    # ---- what got lost

    def test_a_start_is_taken_by_one_only(self):
        self.begin()
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            taken = [s for answer in pool.map(lambda _n: self.do("take", most=20), range(8)) for s in answer["steps"]]
        self.assertEqual(len(taken), 1)
        self.assertEqual((taken[0]["home"], taken[0]["kind"], taken[0]["place"]), (HOME, "work", "home"))

    def test_a_start_whose_answer_was_lost_is_looked_at_and_can_go_again(self):
        self.begin()
        self.do("take", most=20)
        self.assertEqual(self.do("watch", most=20)["steps"], [], "not at once")
        self.shift = timedelta(minutes=2)
        seen = self.do("watch", most=20)["steps"]
        self.assertEqual([(s["step"], s["run"], s["state"]) for s in seen], [("prepare", None, "started")])
        self.assertEqual(self.do("open", **self.at("prepare"), run="5", grant=sha("o"), seconds=60)["refused"], "unknown_run")
        self.assertEqual(self.do("unsent", **self.at("prepare"), turn=1, why="not_there", seconds=5)["result"], "waits")
        self.assertEqual(self.do("take", most=20)["steps"], [])
        self.shift += timedelta(seconds=10)
        self.assertEqual([(s["step"], s["try"]) for s in self.do("take", most=20)["steps"]], [("prepare", 1)], "no try was spent")

    def test_a_forge_that_takes_nothing_for_six_hours_fails_the_step(self):
        self.to_agent()
        for turn, hours in enumerate((0, 3, 5.9), 1):
            self.shift = timedelta(hours=hours)
            self.assertEqual([s["turn"] for s in self.do("take", most=20)["steps"]], [turn])
            self.assertEqual(self.do("unsent", **self.at("agent"), turn=turn, why="room_closed", seconds=60)["result"], "waits")
        self.shift = timedelta(hours=6.1)
        self.do("take", most=20)
        self.assertEqual(self.do("unsent", **self.at("agent"), turn=3, why="room_closed", seconds=60)["refused"], "old_try", "said of the time before")
        self.assertEqual(self.do("unsent", **self.at("agent"), turn=4, why="room_closed", seconds=60)["result"], "failed")
        self.shift = timedelta(0)
        self.assertEqual(self.states()["agent"][0], "failed")
        self.assertEqual(self.states()["finish"], ("ready", 1), "the last step says it on")

    def test_a_run_that_ended_without_a_result_goes_again_three_times(self):
        self.to_agent()
        for number in (1, 2, 3):
            run, grant = self.to_claimed(number)
            self.send(grant, "agent", "session", f"try {number}")
            self.assertEqual(self.do("ended", **self.at("agent", number), run="4", why="failure")["refused"], "old_try", "another run's end is not this one's")
            self.assertEqual(self.do("ended", **self.at("agent", number), run=run, why="failure")["result"], "again" if number < 3 else "failed")
            self.assertEqual(self.do("put", grant=grant, step="agent", name="out", sha256=sha("late"), bytes=4)["refused"], "no_grant", "the dead try's run writes nothing")
            self.assertEqual(self.do("ended", **self.at("agent", number), run=run, why="failure")["refused"], "old_try", "said twice, counted once")
        self.assertEqual(self.states(), {"prepare": ("result", 1), "agent": ("failed", 3), "finish": ("ready", 1)})
        finish = self.go("finish")
        opened = self.do("open", **self.at("finish"), run=finish, grant=sha("f"), seconds=60)
        self.assertEqual(opened["failed"], {"step": "agent", "why": "3 tries: failure"})

    def test_what_was_asked_for_can_not_be_said_otherwise_once_it_goes(self):
        self.begin()
        run = self.go("prepare")
        self.assertEqual(self.do("ask", **{"start": self.start, "by": "prepare", "by_try": 1, "run": run, "step": "finish", "place": "room", "then": "verify", "else": "judge", "words": {},
                                           "files": {}, "grant": sha("z"), "seconds": 60})["refused"], "asked_differently", "where its own failure goes")
        self.assertEqual(self.ask("prepare", run, files={})["state"], "ready")
        self.assertEqual(self.ask("prepare", run, files={})["state"], "ready")
        self.do("end", **self.at("finish"), run=self.fail_all("agent"), to="over", why=None, next=None)
        self.assertEqual(self.ask("prepare", run, files={})["step"], "agent", "also once the chain is over")
        for other in ({"files": {"in": {"sha256": sha("x"), "bytes": 1}}}, {"files": {}, "then": "judge"}, {"files": {}, "words": {"purpose": "other"}}):
            self.assertEqual(self.ask("prepare", run, **other)["refused"], "asked_differently", other)

    def test_a_stop_and_an_input_said_again(self):
        self.begin()
        run = self.on("prepare")
        self.ask("prepare", run, files={"in": {"sha256": sha("in"), "bytes": 2}, "more": {"sha256": sha("more"), "bytes": 4}})
        old = self.last
        self.assertIsNone(self.send(old, "agent", "in", "in")["done"])
        self.do("ended", **self.at("prepare"), run=run, why="failure")
        second = self.on("prepare", 2)
        self.ask("prepare", second, number=2, files={"in": {"sha256": sha("in"), "bytes": 2}, "more": {"sha256": sha("more"), "bytes": 4}})
        self.assertEqual(self.send(self.last, "agent", "more", "more")["done"], {"run": second, "step": "prepare"})
        self.assertIsNone(self.send(old, "agent", "in", "in")["done"], "the first run finished nothing")
        self.go("agent", repository=ROOM)
        other = new_start()
        self.begin(other)
        run = self.on("prepare", start=other)
        stop = dict(self.at("prepare", start=other), run=run, to="stop", why="too big", next=None)
        self.assertEqual(self.do("end", **stop)["result"], "stopped")
        held = self.do("holder", grant=sha(f"on {run}"))
        self.assertEqual((held["run"], held["on"], self.do("end", **stop)["result"]), (run, False, "same"))
        for more in ({"else": "judge"}, {"step": "finish", "else": "judge"}):
            self.assertEqual(self.begin(other, **more)["refused"], "asked_differently", more)

    def test_a_run_whose_job_never_began_is_none_of_its_tries(self):
        self.to_agent()
        self.assertIsNone(self.show()["chains"][0]["waiting_since"], "ready, and nothing in the way")
        since = None
        for number in range(1, 40):
            run = self.go("agent", repository=ROOM)
            if number % 2:
                self.do("register", **self.at("agent"), place="room", run=run)      # its gate went, and no pod came
            self.assertEqual(self.do("ended", **self.at("agent"), run=run, why="failure"), {"schema": 1, "result": "again", "try": 1})
            self.assertEqual(self.do("take", most=20)["steps"], [], "a little later")
            since = since or self.show()["chains"][0]["waiting_since"]
            self.assertEqual((bool(since), self.show()["chains"][0]["waiting_since"]), (True, since), "the same moment all along")
            self.shift += timedelta(minutes=min(number, 10))
        self.assertLess(self.shift, chainrows.HELD_MOST, "as long as a start the forge won't take")
        self.shift = chainrows.HELD_MOST + timedelta(minutes=1)
        self.assertEqual(self.do("ended", **self.at("agent"), run=self.go("agent", repository=ROOM), why="cancelled")["result"], "failed")
        self.assertEqual(self.states()["finish"], ("ready", 1))
        opened = self.do("open", **self.at("finish"), run=self.go("finish"), grant=sha("ff"), seconds=60)
        self.assertEqual(opened["failed"], {"step": "agent", "why": "no job of it began for 6 hours: cancelled"})

    def test_the_hours_count_from_the_start_and_not_from_the_first_end(self):
        self.to_agent()
        run = self.go("agent", repository=ROOM)
        since = self.show()["chains"][0]["waiting_since"]
        self.shift = timedelta(hours=5)
        self.assertEqual(self.do("ended", **self.at("agent"), run=run, why="cancelled")["result"], "again")
        self.assertEqual(self.show()["chains"][0]["waiting_since"], since)
        self.shift = timedelta(hours=6, minutes=1)
        self.assertEqual(self.do("ended", **self.at("agent"), run=self.go("agent", repository=ROOM), why="cancelled")["result"], "failed")

    def test_a_try_that_began_and_died_starts_the_waiting_anew(self):
        self.to_agent()
        self.do("ended", **self.at("agent"), run=self.go("agent", repository=ROOM), why="cancelled")
        self.shift = timedelta(minutes=2)
        run, _grant = self.to_claimed()
        self.assertIsNone(self.show()["chains"][0]["waiting_since"])
        self.shift = chainrows.HELD_MOST
        self.assertEqual(self.do("ended", **self.at("agent"), run=run, why="failure")["try"], 2)
        self.shift += timedelta(minutes=5)
        self.assertEqual(self.do("ended", **self.at("agent", 2), run=self.go("agent", 2, repository=ROOM), why="cancelled")["result"], "again")

    def test_the_new_try_begins_with_no_result(self):
        self.to_agent()
        run, grant = self.to_claimed()
        self.send(grant, "agent", "session", "half")
        self.do("ended", **self.at("agent"), run=run, why="failure")
        _run, grant = self.to_claimed(2)
        self.assertEqual(self.send(grant, "agent", "session", "whole")["result"], "kept")

    def test_a_result_is_the_bytes_that_came(self):
        """Three sends of `out` at once, A, B and A again: only the last one's own bytes count, never the first's word for them."""
        self.to_agent()
        _run, grant = self.to_claimed()
        first, _b, last = (self.do("put", grant=grant, step="agent", name="out", sha256=sha(t), bytes=1)["key"] for t in ("A", "B", "A"))
        self.assertNotEqual(first, last)
        self.assertEqual(self.do("kept", grant=grant, step="agent", name="out", key=first, sha256=sha("A"))["refused"], "other_bytes")
        self.assertEqual(self.do("kept", grant=grant, step="agent", name="out", key=last, sha256=sha("A"))["state"], "result")

    def test_registering_again_and_again_hides_nothing(self):
        self.to_agent()
        run = self.go("agent", repository=ROOM)
        self.shift = timedelta(minutes=1, seconds=50)
        self.do("register", **self.at("agent"), place="room", run=run)
        self.shift = timedelta(minutes=2, seconds=5)
        self.do("register", **self.at("agent"), place="room", run=run)
        self.assertEqual([s["run"] for s in self.do("watch", most=20)["steps"]], [run])

    def test_a_claim_whose_answer_was_lost(self):
        self.to_agent()
        run = self.go("agent", repository=ROOM)
        self.do("register", **self.at("agent"), place="room", run=run)
        ask = dict(self.at("agent"), run=run, pod="p", grant=sha("c"), seconds=60)
        self.assertEqual(self.do("claim", **ask), self.do("claim", **ask))
        for other in ({"pod": "q"}, {"grant": sha("d")}):
            self.assertEqual(self.do("claim", **{**ask, **other})["refused"], "claimed_before")

    def test_a_late_answer_of_the_time_before(self):
        self.begin()
        self.do("take", most=20)
        self.do("unsent", **self.at("prepare"), turn=1, why="away", seconds=5)
        self.shift = timedelta(seconds=6)
        self.do("take", most=20)
        said = dict(self.at("prepare"), repository=HOME, workflow="work.yml", proved="answer")
        self.assertEqual(self.do("sent", **said, turn=1, run=self.new_run())["refused"], "old_try")
        self.assertEqual(self.do("sent", **said, turn=2, run=self.new_run())["result"], "kept")

    def test_the_same_ask_again_keeps_what_came(self):
        self.begin()
        run = self.go("prepare")
        files = {"in": {"sha256": sha("in"), "bytes": 2}, "more": {"sha256": sha("more"), "bytes": 4}}
        self.assertEqual(self.ask("prepare", run, files=files)["send"], ["in", "more"])
        first = self.last
        self.send(first, "agent", "in", "in")
        self.assertEqual(self.ask("prepare", run, files=files)["send"], ["more"])
        self.assertEqual(self.send(first, "agent", "more", "more")["state"], "ready")

    def test_a_result_and_the_runs_end_at_once(self):
        """The run's last act is its result: whichever of the two is told first, the step has one outcome."""
        for _ in range(8):
            start = new_start()
            self.to_agent(start)
            run, grant = self.to_claimed(start=start)
            key = self.do("put", grant=grant, step="agent", name="out", sha256=sha("o"), bytes=1)["key"]
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                kept = pool.submit(self.do, "kept", grant=grant, step="agent", name="out", key=key, sha256=sha("o"))
                ended = pool.submit(self.do, "ended", **self.at("agent", start=start), run=run, why="success")
            state = self.states(start)
            if "refused" in ended.result():
                self.assertEqual((state["agent"], state["verify"], kept.result()["result"]), (("result", 1), ("ready", 1), "kept"))
            else:
                self.assertEqual((state["agent"], "verify" in state), (("ready", 2), False))
                self.assertIn("refused", kept.result())

    def test_a_step_whose_result_and_failure_go_to_the_last_one(self):
        self.to_agent()
        _run, grant = self.to_claimed()
        self.send(grant, "agent", "out", "work")
        self.assertEqual(self.ask("verify", self.go("verify"), "tests", files={}, then="finish")["state"], "ready")
        for number in (1, 2, 3):
            self.do("ended", **self.at("tests", number), run=self.to_claimed(number, step="tests")[0], why="failure")
        self.assertEqual(self.states()["finish"], ("ready", 1))
        for number in (1, 2, 3):
            self.do("ended", **self.at("finish", number), run=self.on("finish", number), why="failure")
        self.assertEqual(self.show()["chains"], [], "and nothing comes after it")

    def test_the_last_steps_failure_fails_the_chain(self):
        self.begin()
        for number in (1, 2, 3):
            self.do("ended", **self.at("prepare", number), run=self.on("prepare", number), why="failure")
        for number in (1, 2, 3):
            self.do("ended", **self.at("finish", number), run=self.on("finish", number), why="cancelled")
        self.assertEqual(self.show()["chains"], [], "no longer going")
        chain = self.show(hours=48)["chains"][0]
        self.assertEqual((chain["state"], chain["why"]), ("failed", "finish: 3 tries: cancelled"))
        self.shift = timedelta(days=3)
        self.assertEqual(self.show(hours=48)["chains"], [])

    def test_what_is_shown(self):
        self.begin()
        self.begin(new_start(), home="bromigos/other")
        self.assertEqual([c["home"] for c in self.show(home=HOME)["chains"]], [HOME])
        self.assertEqual((len(self.show()["chains"]), self.show()["more"]), (2, False))
        self.assertEqual((len(self.show(most=1)["chains"]), self.show(most=1)["more"]), (1, True), "a part is never taken for the whole")

    # ---- asked again

    def test_an_ask_said_again_and_said_anew(self):
        self.begin()
        run = self.on("prepare")
        first = {"in": {"sha256": sha("one"), "bytes": 3}}
        self.ask("prepare", run, files=first)
        old = self.last
        key = self.do("put", grant=old, step="agent", name="in", sha256=sha("one"), bytes=3)["key"]
        # The asker's run died before its file came; its next try packs other bytes, and those count.
        self.do("ended", **self.at("prepare"), run=run, why="failure")
        self.assertEqual(self.do("kept", grant=old, step="agent", name="in", key=key, sha256=sha("one"))["refused"], "no_grant", "too late")
        self.assertEqual(self.states()["agent"], ("asked", 1))
        again = self.go("prepare", 2)
        self.assertEqual(self.ask("prepare", again, number=2, files={"in": {"sha256": sha("two"), "bytes": 3}})["send"], ["in"])
        self.assertEqual(self.do("put", grant=old, step="agent", name="in", sha256=sha("one"), bytes=3)["refused"], "no_grant")
        self.assertEqual(self.send(self.last, "agent", "in", "two")["state"], "ready")
        # Its answer got lost: the same ask finds the step already there.
        self.assertEqual(self.ask("prepare", again, number=2, files={"in": {"sha256": sha("two"), "bytes": 3}})["state"], "ready")
        self.assertEqual(self.ask("prepare", again, "gate", number=2)["refused"], "over", "and asks for nothing else")
        _run, grant = self.to_claimed()
        self.send(grant, "agent", "out", "work")
        self.assertEqual(self.ask("prepare", again, number=2, files={"in": {"sha256": sha("two"), "bytes": 3}})["state"], "result", "however far it has gone")

    def test_one_try_says_it_once(self):
        """Two asks of one try that differ: which came last nobody can say, so the second changes nothing."""
        self.begin()
        run = self.go("prepare")
        self.ask("prepare", run, files={"in": {"sha256": sha("one"), "bytes": 3}})
        first = self.last
        self.assertEqual(self.ask("prepare", run, files={"in": {"sha256": sha("two"), "bytes": 3}})["refused"], "asked_differently")
        self.assertEqual(self.send(first, "agent", "in", "one")["state"], "ready")

    def test_one_run_asks_for_one_step(self):
        self.begin()
        run = self.go("prepare")
        self.ask("prepare", run)
        self.assertEqual(self.ask("prepare", run, "gate")["refused"], "asked_differently")
        self.assertEqual(self.ask("prepare", run, files={"x": {"from": "agent/out/out"}})["refused"], "no_such_file")
        self.assertEqual(self.states()["agent"], ("asked", 1))

    def test_a_room_run_asks_for_nothing(self):
        self.to_agent()
        run, _grant = self.to_claimed()
        self.assertEqual(self.ask("agent", run, "gate", files={"x": {"from": "agent/in/in"}})["refused"], "another_step")

    def test_a_chain_never_goes_back(self):
        self.to_agent()
        _run, grant = self.to_claimed()
        self.send(grant, "agent", "out", "work")
        run = self.go("verify")
        self.assertEqual(self.ask("verify", run, "tests", files={}, then="prepare")["refused"], "asked_differently")
        self.assertEqual(self.ask("verify", run, "tests", files={}, then="judge")["state"], "ready")

    def test_the_same_ask_for_a_grant_again(self):
        self.begin()
        run = self.go("prepare")
        ask = dict(self.at("prepare"), run=run, grant=sha("g"), seconds=60)
        self.assertEqual(self.do("open", **ask), self.do("open", **ask))

    def test_many_sends_at_once_count(self):
        self.to_agent()
        _run, grant = self.to_claimed()
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            put = list(pool.map(lambda n: self.do("put", grant=grant, step="agent", name="out", sha256=sha(str(n)), bytes=1), range(24)))
        self.assertEqual(len([p for p in put if "key" in p]), chainrows.MOST_PUTS)

    def test_two_chains_with_the_same_checkouts_in_other_orders(self):
        def bring(n):
            start = new_start()
            self.begin(start)
            return start
        pairs = [bring(n) for n in range(8)]
        runs = [self.go_all(start) for start in pairs]
        trees = [("a", {"sha256": sha("a"), "bytes": 1, "shared": "app@" + "1" * 40}), ("b", {"sha256": sha("b"), "bytes": 1, "shared": "app@" + "2" * 40})]
        body = lambda n: {"start": pairs[n], "by": "prepare", "by_try": 1, "run": runs[n], "step": "agent", "place": "room", "then": "verify", "else": "finish",  # noqa: E731
                          "words": {}, "files": dict(trees if n % 2 else reversed(trees)), "grant": sha(pairs[n]), "seconds": 60}
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            self.assertEqual({a["state"] for a in pool.map(lambda n: self.do("ask", **body(n)), range(8))}, {"asked"})

    def test_a_step_given_up_waits_for_nobody(self):
        self.begin()
        run = self.go("prepare")
        self.ask("prepare", run)
        self.assertEqual(self.do("end", **self.at("prepare"), run=run, to="over", why=None, next=None)["refused"], "asked_for_more")
        self.assertEqual(self.do("put", grant=self.last, step="agent", name="in", sha256=sha("in"), bytes=9).get("kept"), False)
        self.do("end", **self.at("prepare"), run=run, to="stop", why="too big", next=None)
        self.assertEqual(self.states(), {"prepare": ("result", 1), "agent": ("failed", 1), "finish": ("ready", 1)})
        opened = self.do("open", **self.at("finish"), run=self.go("finish"), grant=sha("ff"), seconds=60)
        self.assertEqual((opened["failed"], opened["steps"]["prepare"]["why"]), (None, "too big"), "why it stopped, not what it gave up with that")

    def test_an_asker_that_fails_gives_its_step_up(self):
        self.begin()
        for number in (1, 2, 3):
            run = self.on("prepare", number)
            self.ask("prepare", run, number=number)
            self.do("ended", **self.at("prepare", number), run=run, why="failure")
        self.assertEqual(self.states(), {"prepare": ("failed", 3), "agent": ("failed", 1), "finish": ("ready", 1)})
        finish = self.go("finish")
        self.assertEqual(self.do("open", **self.at("finish"), run=finish, grant=sha("ff"), seconds=60)["failed"], {"step": "prepare", "why": "3 tries: failure"})

    def test_a_first_step_with_nothing_to_do_closes_the_chain(self):
        self.begin()
        self.assertEqual(self.do("end", **self.at("prepare"), run=self.go("prepare"), to="over", why="not needed", next=None)["result"], "over")
        self.assertEqual(self.show()["chains"], [])

    def test_a_step_that_waits_for_checks_keeps_no_runner(self):
        self.begin()
        commit = "bromigos/app@" + "a" * 40
        run = self.go("prepare")
        self.do("open", **self.at("prepare"), run=run, grant=sha("w"), seconds=60)
        self.assertEqual(self.do("wait", **self.at("prepare"), run=run, seconds=600, **{"for": commit})["result"], "waits")
        self.assertEqual(self.do("file", grant=sha("w"), step="prepare", way="in", name="in")["refused"], "no_grant")
        self.assertEqual(self.do("take", most=20)["steps"], [])
        self.assertEqual(self.do("woke", **{"for": "bromigos/app@" + "b" * 40})["woken"], 0)
        self.assertEqual(self.do("woke", **{"for": commit})["woken"], 1)
        run = self.go("prepare")            # the same try: waiting costs none
        self.shift = timedelta(minutes=5)
        self.assertGreaterEqual(self.do("open", **self.at("prepare"), run=run, grant=sha("w2"), seconds=60)["waited_seconds"], 300)
        first = [run]
        self.do("wait", **self.at("prepare"), run=run, seconds=600, **{"for": commit})
        self.shift = timedelta(minutes=16)
        [step] = self.do("take", most=20)["steps"]
        self.shift = timedelta(minutes=18)
        [lost] = self.do("watch", most=20)["steps"]
        self.assertIsNone(lost["run"])
        self.assertEqual((len(lost["earlier"]), set(first) <= set(lost["earlier"])), (2, True), "the runs before it waited are named")
        self.do("unsent", **self.at("prepare"), turn=step["turn"], why="not_there", seconds=5)
        self.shift = timedelta(minutes=19)
        run = self.go("prepare")            # nobody told it: it is started at its time
        self.shift = timedelta(hours=3, minutes=1)
        self.assertEqual(self.do("wait", **self.at("prepare"), run=run, seconds=600, **{"for": commit})["refused"], "waited_long")

    def test_every_chain_is_shown_once_page_by_page(self):
        made = [new_start() for _ in range(7)]
        for number, start in enumerate(made):
            self.shift = timedelta(minutes=0 if number < 3 else 1)     # some in one moment
            self.begin(start, kind="schedule" if number % 2 else "work")
        everything = [c["start"] for c in self.show()["chains"]]
        self.assertEqual((sorted(everything), set(everything[4:])), (sorted(made), set(made[:3])), "the newest first")
        seen, before = [], None
        while True:
            page = self.show(most=2, before=before, hours=1)
            seen += [c["start"] for c in page["chains"]]
            before = seen[-1]
            if not page["more"]:
                break
        self.assertEqual(seen, everything)
        self.assertEqual({c["start"] for c in self.show(kind="schedule")["chains"]}, set(made[1::2]))
        self.assertIsNone(chainrows.check({"schema": 1, "do": "show", "home": None, "kind": None, "hours": 0, "before": made[0], "most": 5}))
        self.assertEqual(self.show(before=new_start(), hours=1)["refused"], "unknown_start")
        self.assertEqual(self.show(before=made[0], hours=1, home="bromigos/other")["refused"], "unknown_start")

    def report(self, run, body="found"):
        self.last = sha(uuid.uuid4().hex)
        return self.do("ask", **{"start": self.start, "by": "prepare", "by_try": 1, "run": run, "step": "report", "place": "home", "then": None, "else": "finish",
                                 "words": {"purpose": "report"}, "files": {"state": {"sha256": sha(body), "bytes": 5}}, "grant": self.last, "seconds": 3600})

    def test_a_home_step_may_ask_for_a_home_step(self):
        """What needs no model goes straight on, room or no room: once, with its file."""
        self.begin()
        prepare = self.on("prepare")
        self.assertEqual((self.report(prepare)["state"], self.report(prepare)["send"]), ("asked", ["state"]))
        self.assertEqual(self.do("take", most=20)["steps"], [], "not before its file is there")
        self.assertEqual(self.send(self.last, "report", "state", "found")["state"], "ready")
        self.assertEqual((self.report(prepare)["send"], self.report(prepare, "other")["refused"]), ([], "asked_differently"))
        run = self.go("report")
        self.assertEqual(self.do("take", most=20)["steps"], [], "started once")
        self.do("open", **self.at("report"), run=run, grant=sha("g"), seconds=3600)
        self.assertEqual(self.do("file", grant=sha("g"), step="report", way="in", name="state")["sha256"], sha("found"))
        self.assertEqual(self.do("end", **self.at("report"), run=run, to="over", why=None, next=None)["result"], "over")
        self.assertEqual([(c["state"], [s["step"] for s in c["steps"]]) for c in self.show(hours=1)["chains"]], [("over", ["prepare", "report"])])

    def test_a_home_step_s_home_step_that_fails_goes_to_the_last_one_too(self):
        self.begin()
        self.report(self.on("prepare"))
        self.send(self.last, "report", "state", "found")
        for number in (1, 2, 3):
            self.do("ended", **self.at("report", number), run=self.on("report", number), why="failure")
            self.shift += timedelta(minutes=30)
        self.assertEqual(self.do("open", **self.at("finish"), run=self.go("finish"), grant=sha("f"), seconds=3600)["failed"]["step"], "report")
        self.assertEqual(self.do("file", grant=sha("f"), step="report", way="in", name="state")["sha256"], sha("found"), "what was found is still there")

    def test_a_next_round_s_words_are_the_same_kind_too(self):
        self.begin(words={**WORDS, "lab": 1})
        run = self.go("prepare")
        for lab, result in ((True, "another_ticket"), ("1", "another_ticket"), (1, None)):
            again = {"start": new_start(), "name": "work app#7 fix", "words": {**WORDS, "lab": lab}, "step": "prepare", "else": "finish"}
            self.assertEqual(self.do("end", **self.at("prepare"), run=run, to="over", why=None, next=again).get("refused"), result, repr(lab))

    def test_the_next_round_begins_as_this_one_ends_or_neither_does(self):
        self.begin()
        self.do("end", **self.at("prepare"), run=self.go("prepare"), to="stop", why=None, next=None)
        run, second = self.go("finish"), new_start()
        again = {"start": second, "name": "work app#7 fix a3", "words": {**WORDS, "round": "2"}, "step": "prepare", "else": "finish"}
        end = lambda **more: self.do("end", **self.at("finish"), run=run, to="over", why=None, next={**again, **more})  # noqa: E731
        for bad in ({"words": {**WORDS, "issue": "8"}}, {"words": {"repo": "app"}}, {"words": {**WORDS, "subject": "plane:X-1"}}, {"words": {**WORDS, "lab": "yes"}}, {"start": self.start}):
            self.assertEqual(end(**bad)["refused"], "another_ticket", bad)
        other = new_start()
        self.begin(other)
        self.assertEqual(end(start=other)["refused"], "asked_differently")
        self.assertEqual(self.states()["finish"], ("started", 1), "nothing ended")
        self.assertEqual(end()["result"], "over")
        self.assertEqual(end()["result"], "same")
        self.assertEqual(self.states(second), {"prepare": ("ready", 1)})
        self.assertEqual({c["start"]: c["home"] for c in self.show()["chains"]}, {second: HOME, other: HOME})

    def test_whose_a_grant_is_while_its_try_goes_on(self):
        self.begin()
        run = self.go("prepare")
        self.do("open", **self.at("prepare"), run=run, grant=sha("h"), seconds=3600)
        self.assertEqual(self.do("holder", grant=sha("h")), {"schema": 1, "start": self.start, "step": "prepare", "try": 1, "run": run, "on": True})
        self.assertEqual(self.do("holder", grant=sha("other"))["refused"], "no_grant")
        self.ask("prepare", run, files={"in": {"sha256": sha("in"), "bytes": 2}})
        self.assertEqual(self.do("holder", grant=self.last)["refused"], "no_grant", "a grant to send files is nobody's name")
        self.send(self.last, "agent", "in", "in")
        held = self.do("holder", grant=sha("h"))
        self.assertEqual((held["run"], held["on"]), (run, False), "it may ask again, its answer may be lost, and nothing else")
        _run, claimed = self.to_claimed()
        self.assertEqual(self.do("holder", grant=claimed)["refused"], "no_grant", "a room run has none")

    def test_a_waiting_or_replaced_try_has_no_holder(self):
        self.begin()
        run = self.go("prepare")
        self.do("open", **self.at("prepare"), run=run, grant=sha("w1"), seconds=86400)
        self.do("wait", **self.at("prepare"), run=run, seconds=60, **{"for": None})
        self.assertEqual(self.do("holder", grant=sha("w1"))["refused"], "no_grant")
        self.shift = timedelta(minutes=2)
        run = self.go("prepare")
        self.do("open", **self.at("prepare"), run=run, grant=sha("w2"), seconds=86400)
        self.do("ended", **self.at("prepare"), run=run, why="the run ended: failure")
        self.assertEqual(self.do("holder", grant=sha("w2"))["refused"], "no_grant")

    def test_a_step_that_waits_for_checks_waits_for_no_place(self):
        self.begin()
        self.do("ended", **self.at("prepare"), run=self.go("prepare"), why="cancelled")
        self.shift = timedelta(minutes=2)
        run = self.on("prepare")
        self.assertEqual(self.do("wait", **self.at("prepare"), run=run, seconds=600, **{"for": None})["result"], "waits")
        self.assertIsNone(self.show()["chains"][0]["waiting_since"])

    def test_the_last_wait_is_cut_to_what_is_left(self):
        self.begin()
        run = self.go("prepare")
        self.do("wait", **self.at("prepare"), run=run, seconds=60, **{"for": None})
        self.shift = timedelta(hours=2, minutes=59)
        run = self.go("prepare")
        self.assertEqual(self.do("wait", **self.at("prepare"), run=run, seconds=1800, **{"for": None})["result"], "waits")
        self.shift = timedelta(hours=3, seconds=30)
        self.assertEqual([s["step"] for s in self.do("take", most=20)["steps"]], ["prepare"])

    def test_a_stop_tells_the_last_step_what_it_found(self):
        self.begin()
        run, words = self.go("prepare"), {"state": "blocked", "cause": "x" * 11000}
        end = lambda **more: self.do("end", **self.at("prepare"), **{"run": run, "to": "stop", "why": "no go", "next": None, "words": words, **more})  # noqa: E731
        self.assertEqual(end(to="over")["refused"], "no_step_after")
        self.assertIsNone(chainrows.check({"schema": 1, "do": "end", **self.at("prepare"), "run": run, "to": "stop", "why": None, "next": None, "words": {"x": "y" * chainrows.MAX_WORDS}}))
        self.assertEqual((end()["result"], end()["result"]), ("stopped", "same"))
        for other in ({"state": "done"}, {}, None):
            self.assertEqual(end(words=other)["refused"], "over", other)
        opened = self.do("open", **self.at("finish"), run=self.go("finish"), grant=sha("ff"), seconds=60)
        self.assertEqual((opened["steps"]["finish"]["words"], opened["steps"]["prepare"]["why"]), (words, "no go"))

    def test_an_end_said_again_is_the_same_only_word_for_word(self):
        self.begin()
        run = self.go("prepare")
        self.assertEqual(self.ask("prepare", run, files={})["state"], "ready")
        for to in ("over", "stop"):
            self.assertEqual(self.do("end", **self.at("prepare"), run=run, to=to, why=None, next=None)["refused"], "over", "it handed on, and ended nothing")
        other = new_start()
        self.begin(other)
        end = lambda **more: self.do("end", **self.at("prepare", start=other), **{"run": done, "to": "over", "why": None, "next": None, **more})  # noqa: E731
        done, after = self.go("prepare", start=other), {"start": new_start(), "name": "work app#7", "words": WORDS, "step": "prepare", "else": "finish"}
        self.assertEqual(end()["result"], "over")
        self.assertEqual(end()["result"], "same")
        for more in ({"next": after}, {"why": "x"}, {"to": "stop"}):
            self.assertEqual(end(**more)["refused"], "over", more)
        self.assertEqual(self.do("runs", runs=[done])["runs"][done]["start"], other)
        # A round that is over already is none that begins.
        third = new_start()
        self.begin(third)
        last = self.go("prepare", start=third)
        gone = {**after, "start": other, "name": "work app#7 new a3"}
        self.assertEqual(self.do("end", **self.at("prepare", start=third), run=last, to="over", why=None, next=gone)["refused"], "asked_differently")
        self.assertEqual(self.states(third), {"prepare": ("started", 1)}, "neither ended nor lost")
        self.assertIsNone(chainrows.check({"schema": 1, "do": "end", **self.at("prepare"), "run": "1", "to": "over", "why": None, "next": {**after, "else": "prepare"}}))

    def test_what_was_seen_of_an_earlier_start_puts_nothing_off(self):
        self.begin()
        run = self.go("prepare")
        [seen] = self.do("take", most=20)["steps"] or [{"turn": 1}]
        self.do("wait", **self.at("prepare"), run=run, seconds=30, **{"for": None})
        self.shift = timedelta(minutes=1)
        [step] = self.do("take", most=20)["steps"]
        self.assertEqual(self.do("look", **self.at("prepare"), turn=seen["turn"], seconds=3600)["refused"], "old_try")
        self.assertEqual(self.do("look", **self.at("prepare"), turn=step["turn"], seconds=60)["result"], "waits")

    # ---- the files' end

    def sweep(self):
        keys = self.do("sweep", most=200)["keys"]
        if keys:
            self.do("swept", keys=keys)
        return keys

    def test_files_told_of_in_vain_come_again_before_newer_ones(self):
        for number in range(3):
            self.shift = timedelta(minutes=number)
            self.begin(start := new_start())
            run = self.go("prepare", start=start)
            self.ask("prepare", run, start=start, files={"in": {"sha256": sha(str(number)), "bytes": 1}})
            self.send(self.last, "agent", "in", str(number))
            self.do("ended", **self.at("agent", start=start), run=self.go("agent", start=start, repository=ROOM), why="failure")
        self.shift = timedelta(hours=30, seconds=30)
        told = self.do("sweep", most=1)["keys"]                 # and the answer is lost
        self.shift = timedelta(hours=30, minutes=3)
        seen = [key for _ in range(3) for key in self.do("sweep", most=1)["keys"]]
        self.assertEqual((len(told), sorted(seen)[0] is not None, told[0] in seen), (1, True, True))

    def test_files_go_once_nobody_needs_them(self):
        self.to_agent()
        agent, grant = self.to_claimed()
        self.send(grant, "agent", "out", "work")
        self.shift = timedelta(hours=10)
        self.assertEqual(self.sweep(), [], "a chain still going keeps its files")
        self.shift = timedelta(0)
        verify = self.go("verify")
        self.do("end", **self.at("verify"), run=verify, to="stop", why=None, next=None)
        finish = self.go("finish")
        self.do("end", **self.at("finish"), run=finish, to="over", why=None, next=None)
        self.shift = timedelta(minutes=59)
        self.assertEqual(self.sweep(), [])
        self.shift = timedelta(minutes=61)
        gone = self.do("sweep", most=200)["keys"]
        self.assertEqual([k.rsplit("/", 1)[1] for k in gone], [sha("in")])
        self.assertEqual(self.do("sweep", most=200)["keys"], gone, "told again until the storage has dropped it")
        self.do("swept", keys=gone)
        self.assertEqual(self.do("sweep", most=200)["keys"], [])
        # The next round of the same work reads the result, not what went in.
        later = new_start()
        self.begin(later)
        run = self.go("prepare", start=later)
        said = self.do("earlier", **self.at("prepare", start=later), run=run, earlier=self.start, grant=sha("e"), seconds=3600)["files"]
        # By the number of one of its home runs too, for the same ticket: a later round knows no more of it.
        by_run = lambda start, number: self.do("earlier", **self.at("prepare", start=start), run=self.on_run[start], earlier=number, grant=sha(start + number), seconds=60)  # noqa: E731
        self.on_run = {later: run}
        self.assertEqual((by_run(later, finish)["start"], by_run(later, finish)["files"]), (self.start, said))
        for number in (run, agent, "987654"):
            self.assertEqual(by_run(later, number)["refused"], "unknown", "an open chain's, the room's, nobody's")
        another = new_start()
        self.begin(another, words={**WORDS, "issue": "8"})
        self.on_run[another] = self.go("prepare", start=another)
        self.assertEqual(by_run(another, finish)["refused"], "unknown", "another ticket's")
        foreign = new_start()
        self.begin(foreign, home="bromigos/other")
        self.assertEqual(self.do("earlier", **self.at("prepare", start=foreign), run=self.go("prepare", start=foreign), earlier=self.start, grant=sha("n"),
                                 seconds=60)["refused"], "unknown", "another control repository's chain is not to be read")
        self.assertEqual({step: {name: f["kept"] for name, f in files.items()} for step, files in said.items()}, {"agent": {"out": True}})
        self.assertEqual(self.do("file", grant=sha("e"), step="agent", way="in", name="in")["refused"], "not_yours")
        self.assertEqual(self.do("file", grant=sha("e"), step="agent", way="out", name="out")["sha256"], sha("work"))
        self.shift = timedelta(hours=25)
        self.assertEqual([k.rsplit("/", 1)[1] for k in self.sweep()], [sha("work")])
        self.assertEqual(self.show()["kept"], {"files": 0, "bytes": 0})

    def test_what_the_storage_will_not_delete_holds_nothing_up(self):
        for _ in range(3):
            self.to_agent(new_start())
        self.shift = timedelta(hours=31)
        self.assertEqual(len({self.do("sweep", most=1)["keys"][0] for _ in range(6)}), 3, "each in its turn")

    def test_bytes_on_their_way_are_not_deleted(self):
        self.to_agent()
        _run, grant = self.to_claimed()
        self.do("put", grant=grant, step="agent", name="session", sha256=sha("a"), bytes=1)
        self.shift = timedelta(minutes=59)
        key = self.do("put", grant=grant, step="agent", name="session", sha256=sha("a"), bytes=1)["key"]
        self.do("put", grant=grant, step="agent", name="session", sha256=sha("b"), bytes=1)
        self.shift = timedelta(minutes=62)
        self.assertEqual(self.sweep(), [])
        self.shift = timedelta(minutes=70)
        self.assertEqual(self.sweep(), [key])

    def test_a_whole_sweep_fits_the_routes_limit(self):
        key = "bromigos/shared/" + "r" * 100 + "@" + "e" * 40 + "/" + "0" * 16 + "/" + "f" * 64
        body = json.dumps({"schema": 1, "do": "swept", "keys": [key] * chainrows.MOST_SWEPT}).encode()
        self.assertLessEqual(len(body), self.writer.body_limit("POST", "/v1/chain") if hasattr(self.writer, "body_limit") else 128 * 1024)

    def test_the_longest_names_fit(self):
        self.begin()
        self.assertEqual(self.ask("prepare", self.go("prepare"), files={"repo": {"sha256": sha("t"), "bytes": 1, "shared": "r" * 100 + "@" + "e" * 40}})["send"], ["repo"])
        self.assertEqual(self.send(self.last, "agent", "repo", "t")["state"], "ready")

    def test_nothing_stays_past_its_longest_time(self):
        self.to_agent()
        self.shift = timedelta(hours=31)
        self.assertEqual(len(self.sweep()), 1)
        self.assertEqual(self.do("take", most=20)["steps"], [], "a step without its files is not tried")
        self.assertEqual(self.states(), {"prepare": ("result", 1), "agent": ("failed", 1), "finish": ("ready", 1)})

    def test_a_file_that_was_deleted_is_not_sent_again(self):
        self.begin()
        self.ask("prepare", self.go("prepare"))
        self.shift = timedelta(minutes=59)
        ask = self.last
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant_id())
            conn.execute("UPDATE run_chain_object SET deleted_at = now()")
        self.assertEqual(self.do("put", grant=ask, step="agent", name="in", sha256=sha("in"), bytes=9)["refused"], "no_such_file")

    def test_a_chain_is_forgotten_and_its_runs_are_not(self):
        self.begin()
        run = self.go("prepare")
        self.do("end", **self.at("prepare"), run=run, to="stop", why=None, next=None)
        self.do("end", **self.at("finish"), run=self.go("finish"), to="over", why=None, next=None)
        self.shift = timedelta(days=31)
        self.assertEqual(self.do("sweep", most=10)["forgotten"], 1)
        tie = self.do("runs", runs=[run])["runs"][run]
        self.assertEqual((tie["start"], tie["about"]), (self.start, WORDS))
        self.begin(words={"repo": "other", "issue": "8"})
        self.assertEqual(self.do("runs", runs=[run])["runs"][run], tie, "a start key used again changes no run that was")
        self.do("end", **self.at("prepare"), run=self.go("prepare"), to="stop", why=None, next=None)
        self.do("end", **self.at("finish"), run=self.go("finish"), to="over", why=None, next=None)
        later = new_start()
        self.begin(later)
        reader = self.go("prepare", start=later)
        for earlier in (run, self.start):
            self.assertEqual(self.do("earlier", **self.at("prepare", start=later), run=reader, earlier=earlier, grant=sha("e"), seconds=60)["refused"], "unknown", "its chain is another ticket's now")

    def test_a_forgotten_chain_s_run_opens_nothing_of_the_one_that_has_its_key_now(self):
        runs = []
        for days in (0, 31):
            self.shift = timedelta(days=days)
            self.do("sweep", most=10)
            self.begin()
            runs.append(self.go("prepare"))
            self.do("end", **self.at("prepare"), run=runs[-1], to="stop", why=None, next=None)
            self.do("end", **self.at("finish"), run=self.go("finish"), to="over", why=None, next=None)
        later = new_start()
        self.begin(later)
        reader = self.go("prepare", start=later)
        self.assertEqual([self.do("earlier", **self.at("prepare", start=later), run=reader, earlier=run, grant=sha(run), seconds=60).get("refused") for run in runs], ["unknown", None])

    def test_no_start_and_no_runner_are_one_clock(self):
        self.to_agent()
        [step] = self.do("take", most=20)["steps"]
        self.do("unsent", **self.at("agent"), turn=step["turn"], why="away", seconds=5)
        self.shift = timedelta(hours=5)
        since = self.show()["chains"][0]["waiting_since"]
        run = self.go("agent", repository=ROOM)
        self.assertEqual(self.show()["chains"][0]["waiting_since"], since, "taken by the forge, and no job of it has begun")
        self.shift = timedelta(hours=6, minutes=1)
        self.assertEqual(self.do("ended", **self.at("agent"), run=run, why="no runner")["result"], "failed")

    def test_chains_that_name_no_ticket_read_nothing_of_each_other(self):
        for words in ({}, {"lab": "yes"}, {"repo": "app"}, {"issue": 7}, {"repo": "app", "issue": None}, {"repo": "app", "issue": True}, {"repo": True, "issue": 7}, {"repo": "app", "issue": " "}):
            first, second = new_start(), new_start()
            self.begin(first, words=words)
            self.do("end", **self.at("prepare", start=first), run=self.go("prepare", start=first), to="stop", why=None, next=None)
            self.do("end", **self.at("finish", start=first), run=self.go("finish", start=first), to="over", why=None, next=None)
            self.begin(second, words=words)
            self.assertEqual(self.do("earlier", **self.at("prepare", start=second), run=self.go("prepare", start=second), earlier=first, grant=sha(second), seconds=60)["refused"], "unknown", words)

    def test_numbers_the_database_writes_otherwise_are_the_same_words(self):
        words = {**WORDS, "a": -0.0, "b": 1e22, "c": [2.0, 0.5, 1e-7], "d": {"e": 3.0}}
        self.assertNotIn("refused", self.begin(words=words))
        self.assertNotIn("refused", self.begin(words=words), "the same start again")
        self.assertEqual(self.begin(words={**words, "c": [2.0, 0.25, 1e-7]})["refused"], "asked_differently")

    def test_a_start_whose_answer_came_late_counts_from_the_start(self):
        self.to_agent()
        [step] = self.do("take", most=20)["steps"]
        since = self.show()["chains"][0]["waiting_since"]
        self.shift = timedelta(hours=5)
        self.assertEqual(self.do("unsent", **self.at("agent"), turn=step["turn"], why="away", seconds=5)["result"], "waits")
        self.assertEqual(self.show()["chains"][0]["waiting_since"], since)
        self.shift = timedelta(hours=6, minutes=1)
        [step] = self.do("take", most=20)["steps"]
        self.assertEqual(self.do("unsent", **self.at("agent"), turn=step["turn"], why="away", seconds=5)["result"], "failed")

    # ---- work kept for the ticket's next round

    def round_over(self, words=WORDS, size=5, keep=("agent",)):
        """A chain with a result of the agent's, over, that asks for it to be kept: (its start, what was said of it)."""
        start = new_start()
        self.begin(start, words=words)
        self.ask("prepare", self.go("prepare", start=start), start=start, files={"in": {"sha256": sha("in"), "bytes": 2}})
        self.send(self.last, "agent", "in", "in")
        _run, grant = self.to_claimed(start=start)
        self.assertEqual(self.send(grant, "agent", "out", "out" + start, size=size)["state"], "result")
        self.do("end", **self.at("verify", start=start), run=self.go("verify", start=start), to="stop", why=None, next=None)
        last = dict(self.at("finish", start=start), run=self.go("finish", start=start), to="over", why=None, next=None, keep=list(keep) if keep else None)
        said = self.do("end", **last)
        self.assertEqual((said["result"], self.do("end", **last)), ("over", {"schema": 1, "result": "same"}))
        return start, said.get("keep")

    def copied(self):
        """The broker makes every copy: [(from, to)]."""
        made = [(c["from"], c["to"]) for c in self.do("copies", most=20)["copies"]]
        for _was, key in made:
            self.assertEqual(self.do("copied", key=key)["result"], "kept")
        return made

    def reads(self, start, words=WORDS):
        """What a later chain finds of `start`'s result: the object it lies in, or why not."""
        later = new_start()
        self.begin(later, words=words)
        found = self.do("earlier", **self.at("prepare", start=later), run=self.go("prepare", start=later), earlier=start, grant=sha(later), seconds=60)
        if "refused" in found:
            return found["refused"]
        got = self.do("file", grant=sha(later), step="agent", way="out", name="out")
        return got.get("key") or got["refused"]

    def swept(self):
        keys = self.do("sweep", most=100)["keys"]
        self.do("swept", keys=keys) if keys else None
        return keys

    def test_kept_work_is_read_by_its_ticket_alone_for_fourteen_days(self):
        start, said = self.round_over()
        self.assertEqual((said["kept"], said["bytes"]), (True, 5))
        first = self.reads(start)
        self.assertFalse(first.startswith("kept/"), "readable before the copy is made")
        [(was, key)] = self.copied()
        self.assertEqual((was, key.startswith(f"kept/{self.tenant_id()}/{start}/"), self.reads(start)), (first, True, key))
        self.assertEqual(self.copied(), [], "once")
        self.shift = timedelta(days=13, hours=23)
        self.assertIn(was, self.swept(), "the first goes as every result does")
        self.assertEqual(self.reads(start), key)
        self.assertEqual(self.reads(start, words={**WORDS, "issue": "8"}), "unknown", "another ticket's run")
        self.shift = timedelta(days=14, minutes=1)
        self.assertIn(key, self.swept())
        self.assertEqual(self.reads(start), "no_such_file")

    def test_without_keep_a_result_goes_as_before(self):
        start, said = self.round_over(keep=None)
        self.assertEqual((said, self.do("copies", most=20)["copies"]), (None, []))
        key = self.reads(start)
        self.shift = timedelta(hours=25)
        self.assertIn(key, self.swept())

    def test_kept_work_goes_at_once_when_its_ticket_is_done(self):
        for how in ({"home": HOME, "starts": None, "ticket": None}, {"home": None, "starts": None, "ticket": {"repo": "app", "issue": "7"}}):
            start, _said = self.round_over()
            [(_was, key)] = self.copied()
            self.assertEqual([(k["start"], k["about"], k["bytes"]) for k in self.do("keeps", home=HOME)["keeps"]], [(start, WORDS, 5)])
            ended = next(c["over_at"] for c in self.show(home=HOME, hours=1)["chains"] if c["start"] == start)
            self.assertRegex(ended, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            self.assertEqual([k["at"] for k in self.do("keeps", home=HOME)["keeps"]], [ended], "when it was kept: an earlier merge of the ticket lets nothing go")
            self.assertEqual(self.do("letgo", home=None, starts=None, ticket={"repo": "app", "issue": "8"})["gone"], [], "another ticket's stays")
            self.assertEqual(self.do("letgo", home="bromigos-org/other", starts=[start], ticket=None)["gone"], [], "another control repository's too")
            ask = {**how, "starts": [start]} if how["home"] else how
            self.assertEqual((self.do("letgo", **ask)["gone"], self.do("letgo", **ask)["gone"]), ([start], []))
            self.assertEqual((self.reads(start), self.do("keeps", home=HOME)["keeps"]), ("no_such_file", []))
            self.assertIn(key, self.swept())
        for bad in ({"home": None, "starts": None, "ticket": None}, {"home": None, "starts": [start], "ticket": None}, {"home": HOME, "starts": [start], "ticket": {"repo": "app", "issue": "7"}}):
            self.assertEqual(self.do("letgo", **bad)["refused"], "not_one")

    def test_a_ticket_has_one_kept_result_the_newest(self):
        first, _ = self.round_over()
        [(_was, old)] = self.copied()
        other, _ = self.round_over(words={**WORDS, "issue": "8"})
        second, _ = self.round_over()
        self.assertEqual({k["start"] for k in self.do("keeps", home=HOME)["keeps"]}, {other, second})
        self.assertIn(old, self.swept())
        self.assertEqual(self.reads(first), "no_such_file")

    def test_what_is_too_large_is_not_kept_and_it_is_said(self):
        start, said = self.round_over(size=chainrows.KEEP_ONE + 1)
        self.assertEqual(said, {"kept": False, "why": "too_big", "bytes": chainrows.KEEP_ONE + 1, "limit": chainrows.KEEP_ONE})
        self.assertFalse(self.reads(start).startswith("kept/"), "for its hours it is there like any other")
        with mock.patch.object(chainrows, "KEEP_ALL", 12):
            said = [self.round_over(words={**WORDS, "issue": str(n)})[1] for n in (1, 2, 3)]
            self.assertEqual([(s["kept"], s.get("why")) for s in said], [(True, None), (True, None), (False, "no_room")])
            self.assertTrue(self.round_over(words={**WORDS, "issue": "2"})[1]["kept"], "in the place of its own earlier one")
        self.assertEqual(self.round_over(words={"repo": "app"})[1]["why"], "no_ticket")
        self.assertEqual(self.round_over(keep=["tests"])[1]["why"], "no_result")
        told = [c["not_kept"] for c in self.show(hours=1)["chains"]]
        self.assertEqual(sorted(t for t in told if t), ["no_result", "no_room", "no_ticket", "too_big"], "the shift doctor reads it")

    def test_a_copy_that_was_never_made_ends_with_its_source(self):
        start, _said = self.round_over()
        [copy] = self.do("copies", most=20)["copies"]
        self.assertEqual(self.do("copies", most=20)["copies"], [copy], "asked for again until it is said to be there")
        self.shift = timedelta(hours=25)
        self.assertIn(copy["from"], self.swept())
        self.assertEqual(self.do("copies", most=20), {"schema": 1, "copies": [], "lost": [start]})
        self.assertEqual(self.do("copies", most=20)["lost"], [], "said once")
        self.assertEqual([c["not_kept"] for c in self.show(hours=48)["chains"]], ["never_copied"])
        self.shift += timedelta(minutes=11)
        self.assertIn(copy["to"], self.swept(), "it may have been made and never said")
        self.assertEqual(self.do("copied", key=copy["to"])["refused"], "no_such_file")

    def test_a_copy_said_after_its_ticket_closed_is_deleted_too(self):
        start, _said = self.round_over()
        [copy] = self.do("copies", most=20)["copies"]
        self.do("letgo", home=HOME, starts=[start], ticket=None)
        self.assertNotIn(copy["to"], self.swept(), "it may still be coming")
        self.do("copied", key=copy["to"])
        self.assertIn(copy["to"], self.swept())

    def test_only_an_end_that_is_over_keeps(self):
        self.begin()
        self.assertEqual(self.do("end", **self.at("prepare"), run=self.go("prepare"), to="stop", why=None, next=None, keep=["agent"])["refused"], "the_last_step")
        for bad in ([], ["Agent"], "agent", ["a"] * 5, True):
            self.assertIsNone(chainrows.check({"schema": 1, "do": "end", **self.at("finish"), "run": "1", "to": "over", "why": None, "next": None, "keep": bad}), bad)

    def test_the_same_words_are_of_the_same_kind(self):
        self.assertEqual(self.begin(words={**WORDS, "lab": True})["result"], "begun")
        self.assertEqual(self.begin(words={**WORDS, "lab": 1})["refused"], "asked_differently")

    def test_a_checkout_is_brought_once_for_many_chains(self):
        tree = {"repo": {"sha256": sha("tree"), "bytes": 4, "shared": "app@" + "c" * 40}}
        self.begin()
        self.assertEqual(self.ask("prepare", self.go("prepare"), files=tree)["send"], ["repo"])
        self.send(self.last, "agent", "repo", "tree")
        second = new_start()
        self.begin(second)
        self.assertEqual(self.states()["agent"], ("ready", 1))
        # Another pack of the same commit: other bytes, the same checkout. Nothing is sent.
        other = {"repo": {"sha256": sha("tree packed anew"), "bytes": 16, "shared": "app@" + "c" * 40}}
        self.assertEqual(self.ask("prepare", self.go("prepare", start=second), start=second, files=other), {"schema": 1, "step": "agent", "try": 1, "state": "ready", "send": []})
        run = self.go("agent", start=second, repository=ROOM)
        self.assertTrue(self.do("register", **self.at("agent", start=second), place="room", run=run))
        self.assertEqual(self.do("claim", **self.at("agent", start=second), run=run, pod="p", grant=sha("z"), seconds=60)["in"]["repo"]["sha256"], sha("tree"),
                         "the hash it is told is that of the bytes that are there")
        self.assertEqual(self.show()["kept"], {"files": 1, "bytes": 4})

    def test_the_same_ask_again_with_a_checkout_that_was_there(self):
        tree = lambda text: {"sha256": sha(text), "bytes": len(text), "shared": "app@" + "c" * 40}  # noqa: E731
        self.begin()
        self.ask("prepare", self.go("prepare"), files={"repo": tree("tree")})
        self.send(self.last, "agent", "repo", "tree")
        second = new_start()
        self.begin(second)
        self.do("take", most=20)
        run = self.new_run()
        self.do("sent", **self.at("prepare", start=second), turn=1, run=run, repository=HOME, workflow="work.yml", proved="answer")
        files = {"repo": tree("packed anew"), "a": {"sha256": sha("a"), "bytes": 1}, "b": {"sha256": sha("b"), "bytes": 1}}
        self.assertEqual(self.ask("prepare", run, start=second, files=files)["send"], ["a", "b"])
        self.send(self.last, "agent", "a", "a")
        self.assertEqual(self.ask("prepare", run, start=second, files=files)["send"], ["b"])

    def test_two_chains_bring_one_checkout_at_once(self):
        starts, grants = [new_start(), new_start()], []
        for n, start in enumerate(starts):
            self.begin(start)
            text = "tree" if n else "eert"
            self.assertEqual(self.ask("prepare", self.go("prepare", start=start), start=start,
                                      files={"repo": {"sha256": sha(text), "bytes": 4, "shared": "app@" + "d" * 40}})["send"], ["repo"])
            grants.append((self.last, text))
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            done = list(pool.map(lambda g: self.send(g[0], "agent", "repo", g[1]), grants))
        self.assertEqual([d["state"] for d in done], ["ready", "ready"])


if __name__ == "__main__":
    unittest.main()
