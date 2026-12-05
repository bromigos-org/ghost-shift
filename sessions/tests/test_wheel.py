"""The wheel, the store's side (docs/sessions.md, "The wheel";
sessions/wheels.py): an owner takes a running ghost's terminal, the run holds
the ghost and opens it, the holder types and sees the raw terminal, others of
the company watch it scrubbed, and it goes back to the ghost by a hand-back,
by idling, when the holder's screen lets go, when the run goes, or when the
store restarts; refused in plain words when it cannot be had.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
import wheels  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import COFOUNDER, KEYS, MEMBER, VIEWER, fleet_event  # noqa: E402
from test_talk import TalkCase  # noqa: E402

TENANT = ids.tenant_id("bromigos")
WHEEL_ON = {"terminal": {"state": "available", "say": "Take the wheel.", "open": None},
            "control": {"state": "available", "say": "Stop, pause, resume.", "open": None}}
GITHUB = "ghp_" + "Q" * 36
RUN = "6600.1"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


class WheelCase(TalkCase):
    def work(self, n, wheel=True):
        anchor = f"github:42#{n}"
        event = fleet_event(key=f"{n}/1", anchor=anchor)
        if wheel:
            event["session"]["capabilities"] = WHEEL_ON
        status, answer = self.post([event])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        return anchor, answer["receipts"][0]["session_id"]

    def ready(self, anchor, left=3600, run=RUN):
        """The run's orders poll, saying until when it can hand over its terminal."""
        return self.ghost(anchor, "GET", f"/v1/ghost/orders?wait=0&wheel={int(time.time() + left)}", run=run)

    def take(self, session, sub=None, key=None, scopes=None):
        kw = {"sub": sub} if sub else {}
        if scopes:
            kw["scopes"] = scopes
        return self.call("POST", f"/v1/t/bromigos/sessions/{session}/wheel",
                         {"schema": 1, "key": key or os.urandom(16).hex(), "device": {"id": "pixel", "surface": "phone"}, "cols": 100, "rows": 30}, **kw)

    def state(self, session, sub=None):
        return self.call("GET", f"/v1/t/bromigos/sessions/{session}/wheel", **({"sub": sub} if sub else {}))

    def type_(self, session, epoch, seq, text=None, resize=None, sub=None):
        body = {"schema": 1, "epoch": epoch, "seq": seq, **({"data": b64(text)} if text is not None else {"resize": resize})}
        return self.call("POST", f"/v1/t/bromigos/sessions/{session}/wheel/in", body, **({"sub": sub} if sub else {}))

    def handback(self, session, epoch, mode="ghost", note=None, sub=None):
        return self.call("POST", f"/v1/t/bromigos/sessions/{session}/wheel/handback",
                         {"schema": 1, "epoch": epoch, "mode": mode, **({"note": note} if note else {})}, **({"sub": sub} if sub else {}))

    def run_state(self, anchor, epoch, state, run=RUN, **more):
        return self.ghost(anchor, "POST", "/v1/ghost/wheel/state", {"epoch": epoch, "state": state, **more}, run=run)

    def run_in(self, anchor, epoch, after=0, run=RUN):
        return self.ghost(anchor, "GET", f"/v1/ghost/wheel/in?epoch={epoch}&after={after}&wait=0", run=run)

    def run_out(self, anchor, epoch, frames, run=RUN):
        return self.ghost(anchor, "POST", "/v1/ghost/wheel/out", {"epoch": epoch, "frames": [{"seq": s, "data": b64(t)} for s, t in frames]}, run=run)

    def held(self, n):
        """A wheel an owner took and the run holds."""
        anchor, session = self.work(n)
        self.ready(anchor)
        taken = self.take(session)[1]
        self.assertEqual(self.run_state(anchor, taken["epoch"], "held")[0], 200)
        return anchor, session, taken["epoch"]

    def stream(self, session, sub=None, scopes=None, after=0):
        kw = {"sub": sub} if sub else {}
        if scopes:
            kw["scopes"] = scopes
        token = KEYS.token(sub=kw.get("sub", S_OWNER), scp=kw.get("scopes", EVERYTHING))
        answer = self.reader.handle("GET", f"/v1/t/bromigos/sessions/{session}/wheel/out?after={after}", {"authorization": f"Bearer {token}"}, "x", b"")
        self.assertIsInstance(answer, S.Stream, answer)
        return answer

    @staticmethod
    def events_until(stream, kind, limit=20):
        """The stream's events up to and including the first of `kind`."""
        seen = []
        for _ in range(limit):
            chunk = next(stream.chunks).decode()
            for block in chunk.split("\n\n"):
                fields = dict(line.split(": ", 1) for line in block.split("\n") if ": " in line and not line.startswith(":"))
                if "event" in fields:
                    name = fields["event"]
                    seen.append((name, json.loads(fields.get("data", "{}"))))
                    if name == kind:
                        return seen
        return seen

    def lease(self, session, epoch):
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, TENANT)
                return conn.execute("SELECT state, reason, mode, input_frames, input_bytes, watchers, changes, run FROM control_lease "
                                    "WHERE tenant_id = %s AND session_id = %s AND epoch = %s", (TENANT, session, epoch)).fetchone()
        finally:
            conn.close()

    def types_of(self, session):
        page = self.call("GET", f"/v1/t/bromigos/sessions/{session}/events?after=0&limit=500")[1]
        return [e["type"] for e in page["events"] if e["type"].startswith("wheel.")]


from test_sessions import OWNER as S_OWNER  # noqa: E402
from test_slice2b import EVERYTHING  # noqa: E402


class TakeAndHandBack(WheelCase):
    def test_take_hold_type_see_and_hand_back(self):
        anchor, session = self.work(6101)
        self.ready(anchor)
        status, taken = self.take(session)
        self.assertEqual((status, taken["status"], taken["state"], taken["epoch"]), (202, "requested", "requested", 1), taken)
        self.assertIn("the ghost holds before its next step, then your terminal opens", taken["say"])
        # Before the first keystroke: whose sandbox, the ghost's reach and nothing more, the same checks.
        self.assertIn("sandbox of the ghost working on GS-", taken["line"])
        self.assertIn("with the ghost's reach and nothing more", taken["line"])
        self.assertIn("same checks and review", taken["line"])
        # The run hears of it in its orders poll, once.
        page = self.ready(anchor)[1]
        self.assertEqual((page["wheel"]["state"], page["wheel"]["epoch"], page["wheel"]["act"]), ("requested", 1, True))
        self.assertEqual(self.run_state(anchor, 1, "held")[1]["state"], "held")
        self.assertEqual(self.state(session)[1]["state"], "held")
        # Keys, a resize, the run takes them.
        self.assertEqual(self.type_(session, 1, 1, "ls -la\r")[1]["status"], "queued")
        self.assertEqual(self.type_(session, 1, 1, "ls -la\r")[1]["status"], "duplicate", "a resent frame is one frame")
        self.assertEqual(self.type_(session, 1, 2, resize={"cols": 132, "rows": 40})[1]["status"], "queued")
        frames = self.run_in(anchor, 1)[1]["frames"]
        self.assertEqual([f["seq"] for f in frames], [1, 2])
        self.assertEqual(base64.b64decode(frames[0]["data"]), b"ls -la\r")
        self.assertEqual(frames[1]["resize"], {"cols": 132, "rows": 40})
        self.assertEqual(self.run_in(anchor, 1, after=2)[1]["frames"], [], "taken frames are gone")
        # Output reaches the holder.
        self.assertEqual(self.run_out(anchor, 1, [(1, "total 8\r\n"), (2, "README.md\r\n")])[1]["kept"], 2)
        self.assertEqual(self.run_out(anchor, 1, [(2, "README.md\r\n")])[1]["kept"], 0, "a resent frame is kept once")
        stream = self.stream(session)
        seen = self.events_until(stream, "state")
        stream.close()
        raw = b"".join(base64.b64decode(data["data"]) for name, data in seen if name == "frame")
        self.assertEqual(raw, b"total 8\r\nREADME.md\r\n")
        # Hand back to the ghost: the run is told, closes, says what changed.
        status, back = self.handback(session, 1, note="I fixed the import; run the tests again.")
        self.assertEqual((status, back["state"]), (202, "handback"))
        self.assertIn("the ghost is told what you changed before its next step", back["say"])
        told = self.run_in(anchor, 1)[1]
        self.assertEqual((told["state"], told["mode"], told["note"]), ("handback", "ghost", "I fixed the import; run the tests again."))
        self.assertEqual(self.run_state(anchor, 1, "returned", changes="1 file (M app.py; +1 -1)")[0], 200)
        row = self.lease(session, 1)
        self.assertEqual(row[:4], ("returned", "handback", "ghost", 1))
        self.assertEqual((row[4], row[6], row[7]), (len("ls -la\r"), "1 file (M app.py; +1 -1)", RUN))
        self.assertEqual(self.types_of(session), ["wheel.requested", "wheel.held", "wheel.returned"])
        words = [line["text"] for line in self.lines(session) if line["kind"] == "wheel"]
        self.assertIn("took the wheel", words[0])
        self.assertIn("handed the wheel of GS-", words[-1])
        self.assertIn("Changed: 1 file (M app.py; +1 -1)", words[-1])
        terminal = [line for line in self.lines(session) if line["kind"] == "output" and line["tool"] == "terminal"]
        self.assertEqual(terminal[0]["text"], "total 8\nREADME.md")
        last = self.state(session)[1]
        self.assertEqual((last["state"], last["last"]["state"]), ("none", "returned"))
        # Nothing of what was typed is kept anywhere.
        self.assertNotIn("ls -la", json.dumps(self.call("GET", f"/v1/t/bromigos/sessions/{session}/events?after=0&limit=500")[1]))

    def test_finish_is_recorded_as_a_person_finished(self):
        anchor, session, epoch = self.held(6103)
        self.assertIn("the run stops", self.handback(session, epoch, mode="finish")[1]["say"])
        self.assertEqual(self.run_state(anchor, epoch, "returned")[0], 409, "the holder asked to finish it: the run must stop, not go on")
        self.assertEqual(self.run_state(anchor, epoch, "finished", changes="2 commits (fix parser; add test)")[0], 200)
        self.assertEqual(self.lease(session, epoch)[:3], ("finished", "handback", "finish"))
        self.assertEqual(self.types_of(session)[-1], "wheel.finished")
        words = [line["text"] for line in self.lines(session) if line["kind"] == "wheel"][-1]
        self.assertIn("at the wheel", words)
        self.assertIn("same checks and review as a ghost's", words)

    def test_the_shell_closed_is_a_hand_back(self):
        anchor, session, epoch = self.held(6104)
        self.assertEqual(self.run_state(anchor, epoch, "returned")[0], 200)
        self.assertEqual(self.lease(session, epoch)[:3], ("returned", "shell_exited", "ghost"))


class Watching(WheelCase):
    def test_a_pasted_secret_is_raw_for_the_holder_and_scrubbed_for_a_watcher(self):
        anchor, session, epoch = self.held(6111)
        watcher = self.stream(session, sub=MEMBER)
        next(watcher.chunks)                                    # retry line
        self.events_until(watcher, "state")                     # it is watching now
        self.run_out(anchor, epoch, [(1, f"$ export GH_TOKEN={GITHUB}\r\n"), (2, "$ curl -H 'Authorization: Bearer abcdefghijklmnop1234' x\r\n")])
        holder = self.stream(session)
        mine = b"".join(base64.b64decode(d["data"]) for n, d in self.events_until(holder, "state") if n == "frame")
        self.assertIn(GITHUB.encode(), mine, "the holder's own stream is the raw terminal")
        theirs = b"".join(base64.b64decode(d["data"]) for n, d in self.events_until(watcher, "frame") if n == "frame")
        theirs += b"".join(base64.b64decode(d["data"]) for n, d in self.events_until(watcher, "frame") if n == "frame")
        self.assertNotIn(GITHUB.encode(), theirs)
        self.assertIn(b"GH_TOKEN=[REDACTED", theirs)
        self.assertNotIn(b"abcdefghijklmnop1234", theirs)
        # The holder is told who is watching.
        view = self.state(session)[1]
        self.assertEqual(len(view["watchers"]), 1)
        self.assertNotIn("watchers", self.state(session, sub=VIEWER)[1], "a viewer is not told who watches")
        self.assertNotIn("line", self.state(session, sub=MEMBER)[1], "the first-keystroke line is the holder's")
        watcher.close()
        holder.close()
        self.store.flush_wheel(self.store.wheels.get(TENANT, session))
        kept = json.dumps(self.lines(session))
        self.assertNotIn(GITHUB, kept, "the transcript keeps the scrubbed copy")
        self.assertIn("GH_TOKEN=[REDACTED", kept)

    def test_a_viewer_watches_nothing_and_a_secret_typed_one_key_at_a_time_never_reaches_a_watcher(self):
        anchor, session, epoch = self.held(6112)
        status, answer = self.reader.handle("GET", f"/v1/t/bromigos/sessions/{session}/wheel/out",
                                            {"authorization": f"Bearer {KEYS.token(sub=VIEWER, scp=EVERYTHING)}"}, "x", b"")[:2]
        self.assertEqual(status, 403)
        wheel = self.store.wheels.get(TENANT, session)
        for seq, char in enumerate(f"echo {GITHUB}", 1):           # the echo of keys typed one by one
            wheel.out(seq, char.encode())
        frames, _lost = wheel.frames_after(0, raw=False)
        self.assertEqual(frames, [], "no line yet: nothing for a watcher")
        wheel.out(10 ** 6, b"\r\n")
        frames, _lost = wheel.frames_after(0, raw=False)
        self.assertNotIn(GITHUB.encode(), b"".join(d for _s, d in frames))


class Refusals(WheelCase):
    def test_who_may_take_it(self):
        anchor, session = self.work(6121)
        self.ready(anchor)
        status, answer = self.take(session, sub=MEMBER)
        self.assertEqual((status, answer["say"]), (403, "Only an owner of this company can take the wheel."))
        status, answer = self.take(session, scopes=("openid", "lab:read", "ghosts:send"))
        self.assertEqual((status, answer["error"]["code"]), (403, "scope_missing"), "a script's token never carries ghosts:answer")
        self.assertEqual(self.take(session, sub=VIEWER)[0], 403)
        self.pats["bmg_pat_" + "w" * 30] = {"active": True, "sub": S_OWNER, "scopes": list(EVERYTHING), "exp": int(time.time()) + 600,
                                             "token_type": "personal_access_token"}
        status, answer = self.call("POST", f"/v1/t/bromigos/sessions/{session}/wheel",
                                   {"schema": 1, "key": os.urandom(16).hex(), "device": {"surface": "cli"}}, token="bmg_pat_" + "w" * 30)
        self.assertEqual(status, 403, "a personal access token never takes the wheel, whatever its introspection says")

    def test_plain_reasons(self):
        _a, off = self.work(6122, wheel=False)
        status, answer = self.take(off)
        self.assertEqual((status, answer["error"]["code"]), (409, "not_enabled"))
        self.assertEqual(answer["say"], "Taking the wheel isn't turned on for this ghost's work.")
        anchor, session = self.work(6123)
        status, answer = self.take(session)
        self.assertEqual((status, answer["error"]["code"]), (409, "not_running"))
        self.assertIn("No ghost is working on GS-", answer["say"])
        self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0", run=RUN)       # a run without the lab's switch
        status, answer = self.take(session)
        self.assertEqual((status, answer["error"]["code"]), (409, "not_enabled"))
        self.assertIn("isn't turned on in this lab", answer["say"])
        self.ready(anchor, left=9 * 60)
        status, answer = self.take(session)
        self.assertEqual((status, answer["error"]["code"]), (409, "too_little_time"))
        self.assertIn("less than 10 minutes left", answer["say"])

    def test_one_holder_only(self):
        anchor, session, epoch = self.held(6124)
        status, answer = self.take(session, sub=COFOUNDER)
        self.assertEqual((status, answer["error"]["code"]), (409, "wheel_held"))
        self.assertIn("You can watch.", answer["say"])
        self.assertEqual(self.type_(session, epoch, 1, "rm -rf /\r", sub=COFOUNDER)[0], 403, "only the holder types")
        self.assertEqual(self.handback(session, epoch, sub=COFOUNDER)[0], 403, "only the holder hands back")
        self.assertEqual(self.type_(session, epoch + 1, 1, "x")[1]["error"]["code"], "stale_epoch")
        conn = self.connect()
        try:
            with self.assertRaises(Exception), conn.transaction():
                S.as_tenant(conn, TENANT)
                conn.execute("INSERT INTO control_lease (tenant_id, session_id, epoch, holder, state) VALUES (%s, %s, 99, %s, 'requested')",
                             (TENANT, session, S._jsonb({"sub": COFOUNDER, "device": "x"})))
        finally:
            conn.close()

    def test_another_run_and_another_session_reach_nothing(self):
        anchor, session, epoch = self.held(6125)
        self.assertEqual(self.run_in(anchor, epoch, run="6600.2")[1]["error"]["code"], "wheel_gone", "only the run that held it")
        other, _ = self.work(6126)
        self.assertEqual(self.run_in(other, epoch)[1]["error"]["code"], "wheel_gone", "only the grant's own session")


class BackToTheGhost(WheelCase):
    def reap(self):
        return wheels.Reaper(self.store).tick()

    def test_idle_ten_minutes(self):
        anchor, session, epoch = self.held(6131)
        wheel = self.store.wheels.get(TENANT, session)
        wheel.last_holder = self.store.wheels.clock()
        wheel.last_typed -= wheels.IDLE_SECONDS + 1
        self.assertIn((session, "idle"), self.reap())
        told = self.run_in(anchor, epoch)[1]
        self.assertEqual((told["state"], told["reason"]), ("expired", "idle"))
        self.assertEqual(self.type_(session, epoch, 5, "x")[1]["error"]["code"], "not_held")
        self.assertEqual(self.run_state(anchor, epoch, "closed", changes="nothing")[0], 200)
        self.assertIsNone(self.store.wheels.get(TENANT, session))
        self.assertEqual(self.lease(session, epoch)[:2], ("expired", "idle"))
        self.assertEqual(self.types_of(session)[-1], "wheel.expired")
        self.assertIn("no input for 10 minutes", [line["text"] for line in self.lines(session) if line["kind"] == "wheel"][-2])
        self.ready(anchor)
        self.assertEqual(self.take(session)[0], 202, "the wheel can be taken again")

    def test_the_holders_screen_gone_a_minute(self):
        _anchor, session, epoch = self.held(6132)
        self.store.wheels.get(TENANT, session).last_holder -= wheels.HEARTBEAT_SECONDS + 1
        self.assertIn((session, "no_heartbeat"), self.reap())
        self.assertEqual(self.lease(session, epoch)[:2], ("expired", "no_heartbeat"))

    def test_the_run_gone(self):
        _anchor, session, epoch = self.held(6133)
        self.store.wheels.get(TENANT, session).last_run -= wheels.RUN_GONE_SECONDS + 1
        self.assertIn((session, "run_gone"), self.reap())
        self.assertIsNone(self.store.wheels.get(TENANT, session), "a run that is gone is not waited for")
        self.assertEqual(self.lease(session, epoch)[:2], ("expired", "run_gone"))

    def test_no_safe_point_and_the_runs_own_reasons(self):
        anchor, session = self.work(6134)
        self.ready(anchor)
        self.take(session)
        self.store.wheels.get(TENANT, session).requested_mono -= wheels.REQUEST_SECONDS + 1
        self.assertIn((session, "no_safe_point"), self.reap())
        self.run_state(anchor, 1, "closed")
        self.ready(anchor)
        self.take(session)
        self.assertEqual(self.run_state(anchor, 2, "expired", reason="ghost_finished")[0], 200)
        self.assertEqual(self.lease(session, 2)[:2], ("expired", "ghost_finished"))
        self.assertEqual(self.run_state(anchor, 2, "expired", reason="because")[0], 400, "only the run's fixed reasons")

    def test_a_store_restart_gives_every_wheel_back(self):
        """A store that restarts forgets every terminal: every lease it left
        live ends, and the run's next poll is told the wheel is gone, so the
        ghost goes on. Nothing is left held."""
        anchor, session, epoch = self.held(6135)
        anchor2, session2 = self.work(6136)
        self.ready(anchor2)
        self.take(session2)
        before = self.store.wheels
        try:
            self.store.wheels = wheels.Wheels()                   # the new process's memory
            self.assertGreaterEqual(self.store.expire_all_wheels(), 2)
            for a, s, e in ((anchor, session, epoch), (anchor2, session2, 1)):
                status, answer = self.run_in(a, e)
                self.assertEqual((status, answer["error"]["code"], answer["state"]), (409, "wheel_gone", "expired"))
                self.assertEqual(self.lease(s, e)[:2], ("expired", "store_restart"))
                self.assertEqual(self.run_state(a, e, "closed")[0], 409, "nothing left to close: the run lets the ghost go on its own")
            self.assertIn("the session store restarted", [line["text"] for line in self.lines(session) if line["kind"] == "wheel"][-1])
            self.assertEqual(self.state(session)[1]["last"]["reason"], "store_restart")
            self.ready(anchor)
            self.assertEqual(self.take(session)[1]["epoch"], epoch + 1, "and it can be taken again")
        finally:
            self.store.wheels = before


class Shapes(WheelCase):
    def test_routes_and_scopes(self):
        anchor, session, epoch = self.held(6141)
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/sessions/{session}/wheel/nope")[0], 404)
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/sessions/{session}/wheel/out")[0], 405)
        self.assertEqual(self.type_(session, epoch, 1, "")[0], 400, "an empty frame is not one")
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/sessions/{session}/wheel/in", {"schema": 1, "epoch": epoch, "seq": 1, "data": "!!"})[0], 400)
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/sessions/{session}/wheel", sub=MEMBER)[1]["state"], "held")
        self.assertEqual(self.call("GET", f"/v1/t/example-co/sessions/{session}/wheel")[0], 404, "another company's: 404")
        self.assertEqual(self.ghost(anchor, "GET", f"/v1/ghost/orders?wait=0&wheel=1", run=None)[0], 400, "a ready run names itself")
        writer = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        self.assertEqual(self.writer.handle("GET", f"/v1/ghost/wheel/in?epoch={epoch}&after=0&wait=0", writer, "x", b"")[0], 403, "the ghost writer's only")


if __name__ == "__main__":
    unittest.main()
