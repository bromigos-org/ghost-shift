"""The wheel, the sandbox's side (docs/sessions.md, "The wheel";
agentlib/wheel.py): the run's own secrets cut from the terminal even across
frames, the checkout's snapshot and what changed, the hold hook's marker and
the note it gives the ghost instead of its next tool call, the terminal's
environment (the tools' own, never the account's token), and above all that
the ghost is never left held: a store that goes silent, a store that forgets
the wheel, the run's end and a ghost that finishes first all let it go.

The store and the broker over real sockets are in
sessions/tests/test_wheel_live.py."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import fake_github as fx

import ghosts_hold_hook as hold
from agentlib import claude_cli, config, orders, sessions
from agentlib import wheel as wheel_mod

TOKEN = "sk-ant-oat01-" + "t" * 40
GRANT = "G" * 43


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@example.invalid"})


class Cutter(unittest.TestCase):
    def test_a_secret_split_across_frames_never_leaves(self):
        now = [0.0]
        cutter = wheel_mod.SecretCutter([TOKEN, GRANT], clock=lambda: now[0])
        out = cutter.feed(b"export X=" + TOKEN[:20].encode())
        self.assertNotIn(TOKEN[:20].encode(), out, "a possible start of a secret waits")
        out += cutter.feed(TOKEN[20:].encode() + b"\r\n")
        out += cutter.flush(force=True)
        self.assertEqual(out, b"export X=[REDACTED_RUN_SECRET]\r\n")

    def test_what_only_looked_like_a_start_goes_out_after_a_moment(self):
        now = [0.0]
        cutter = wheel_mod.SecretCutter([TOKEN], clock=lambda: now[0])
        self.assertEqual(cutter.feed(b"$ sk-"), b"$ ")
        self.assertEqual(cutter.flush(), b"")
        now[0] = 1.0
        self.assertEqual(cutter.flush(), b"sk-")


class Changes(unittest.TestCase):
    def test_commits_and_files_in_one_line_and_the_index_untouched(self):
        with tempfile.TemporaryDirectory() as repo:
            git("init", "-q", "-b", "main", cwd=repo)
            with open(os.path.join(repo, "app.py"), "w") as handle:
                handle.write("a = 1\n")
            git("add", "app.py", cwd=repo)
            git("commit", "-q", "-m", "start", cwd=repo)
            before = wheel_mod.snapshot(repo)
            self.assertEqual(wheel_mod.changes(repo, before), "", "nothing changed")
            with open(os.path.join(repo, "app.py"), "a") as handle:
                handle.write("b = 2\n")
            with open(os.path.join(repo, "new.txt"), "w") as handle:
                handle.write("x\n")
            git("commit", "-q", "-am", "fix the import", cwd=repo)
            with open(os.path.join(repo, "notes.md"), "w") as handle:
                handle.write("y\n")
            status = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
            said = wheel_mod.changes(repo, before)
            self.assertIn("1 commit (fix the import)", said)
            self.assertIn("M app.py", said)
            self.assertIn("A new.txt", said)
            self.assertIn("A notes.md", said, "an untracked file counts")
            self.assertIn("+3 -0", said)
            after = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
            self.assertEqual(status, after, "the checkout's own index is as it was")


class Hook(unittest.TestCase):
    def test_it_marks_that_it_holds_and_gives_the_ghost_the_note_instead_of_the_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            grant = os.path.join(tmp, "grant.json")
            with open(os.path.join(tmp, "wheel-hold"), "w") as handle:
                json.dump({"epoch": 1, "until": time.time() + 600}, handle)
            hook = subprocess.Popen([sys.executable, hold.__file__, grant], stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            hook.stdin.write("{}")
            hook.stdin.close()
            wheel = wheel_mod.Wheel({"grant": GRANT, "url": "http://127.0.0.1:9"}, tmp, tmp, {}, time.time() + 600)
            deadline = time.time() + 10
            while not wheel.holding() and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(wheel.holding(), "the hook says when it truly holds")
            with open(os.path.join(tmp, "wheel-note"), "w") as handle:
                handle.write("A person had the wheel ... and changed nothing in the checkout.")
            os.remove(os.path.join(tmp, "wheel-hold"))
            self.assertEqual(hook.wait(10), 2, "the tool call is not run")
            self.assertIn("A person had the wheel", hook.stderr.read())
            hook.stderr.close()
            self.assertFalse(os.path.exists(os.path.join(tmp, "wheel-note")), "given once")
            self.assertFalse(wheel.holding(), "the marker goes with the hold")

    def test_a_pause_and_a_wheel_hold_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("hold", "wheel-hold"):
                with open(os.path.join(tmp, name), "w") as handle:
                    json.dump({"until": time.time() + 600}, handle)
            self.assertTrue(hold.held_any(tmp))
            os.remove(os.path.join(tmp, "wheel-hold"))
            self.assertTrue(hold.held_any(tmp), "handing the wheel back does not lift an owner's pause")
            self.assertFalse(hold.held_any(tmp, now=lambda: time.time() + 601), "nothing holds past the run's time")


class Environment(unittest.TestCase):
    def test_the_tools_environment_never_has_the_token(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN}):
            env = claude_cli.tools_env("/tmp/home", {"AGENT_OUT": "/tmp/out", "CLAUDE_CODE_OAUTH_TOKEN": TOKEN})
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", env)
        self.assertEqual((env["HOME"], env["AGENT_OUT"]), ("/tmp/home", "/tmp/out"))
        self.assertNotIn(TOKEN, json.dumps(env))


class Store:
    """A stand-in for the broker and store's run routes, refusing what they
    refuse: another epoch is `409 wheel_gone`, a state the wheel is not in is
    a `409`, and `silent` answers nothing at all."""

    def __init__(self, view):
        self.view = dict(view)
        self.inputs = []
        self.out = b""
        self.states = []
        self.silent = False
        self.forgot = False
        self.lock = threading.Lock()
        # Set when the wheel says it holds: the tests wait on it, never on the clock.
        self.held = threading.Event()

    def call(self, method, path, body=None):
        if self.silent:
            time.sleep(0.05)
            return 0, {}
        if self.forgot:
            return 409, {"error": {"code": "wheel_gone"}, "state": "expired"}
        if path.startswith("/v1/session/wheel/in"):
            epoch = int(path.split("epoch=")[1].split("&")[0])
            if epoch != self.view["epoch"]:
                return 409, {"error": {"code": "wheel_gone"}, "state": "expired"}
            time.sleep(0.05)
            with self.lock:
                frames, self.inputs = self.inputs, []
            return 200, {**self.view, "frames": frames}
        if path == "/v1/session/wheel/out":
            import base64
            for frame in body["frames"]:
                self.out += base64.b64decode(frame["data"])
            return 200, dict(self.view)
        if path == "/v1/session/wheel/state":
            self.states.append(body)
            if body["state"] == "held" and self.view["state"] not in ("requested", "held"):
                return 409, {"error": {"code": "conflict"}}
            if body["state"] == "held":
                self.view["state"] = "held"
                self.held.set()
            return 200, dict(self.view)
        return 404, {}


class Clock:
    """A clock the test moves: the wheel's monotonic and wall clocks."""

    def __init__(self, at: float = 1000.0):
        self.at = at

    def __call__(self) -> float:
        return self.at


class NeverHeldForever(unittest.TestCase):
    """Deterministic: every wait is on an event of the wheel's or
    the store's (the store saw `held`, the take's thread ended), with a long
    upper bound that only a hang reaches; the clocks the wheel decides by are
    injected and moved by the test, never slept through."""

    BOUND = 60          # seconds: only a hang ever reaches it

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.view = {"epoch": 1, "state": "requested", "holder": "Nick", "cols": 80, "rows": 24, "mode": None, "note": None}
        self.store = Store(self.view)
        self.finished = []
        self.clock, self.wall = Clock(), Clock(1_800_000_000.0)

    def wheel(self, until=None, alive=lambda: True):
        return wheel_mod.Wheel({"grant": GRANT, "url": "http://127.0.0.1:9"}, self.dir.name, self.dir.name, {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN},
                               until or self.wall() + 3600, exact=[TOKEN], call=self.store.call, alive=alive,
                               shell=[sys.executable, "-I", "-c", "import sys\nfor line in sys.stdin: print('got', line.strip(), flush=True)"],
                               on_finish=self.finished.append, clock=self.clock, wall=self.wall)

    def hold_like_the_hook(self):
        """The ghost at its next tool call: the marker while the hold is there."""
        with open(os.path.join(self.dir.name, "holding"), "w") as handle:
            json.dump({"pid": os.getpid()}, handle)

    def held(self):
        self.assertTrue(self.store.held.wait(self.BOUND), "the wheel said it holds")

    def released(self, wheel) -> bool:
        """The take's thread ended, the hold is gone and the wheel is free."""
        session = wheel.sessions[-1]
        session.thread.join(self.BOUND)
        return not session.thread.is_alive() and not os.path.exists(wheel.hold_path) and wheel.current is None

    def test_a_store_that_goes_silent_lets_the_ghost_go(self):
        wheel = self.wheel()
        self.hold_like_the_hook()
        wheel.on_view(self.view)
        self.held()
        self.store.silent = True
        self.clock.at += wheel_mod.LOST_SECONDS + 1          # no word from the store for longer than it may be silent
        self.assertTrue(self.released(wheel), "no word from the store: the hold goes")
        session = wheel.sessions[0]
        self.assertEqual(session.reason, "connection_lost")
        with open(wheel.note_path) as handle:
            self.assertIn("A person (Nick) had the wheel", handle.read())
        self.assertIsNotNone(session.process.poll(), "the shell is gone")

    def test_a_store_that_forgot_the_wheel_lets_the_ghost_go(self):
        wheel = self.wheel()
        self.hold_like_the_hook()
        wheel.on_view(self.view)
        self.held()
        self.store.forgot = True                    # the store restarted
        self.assertTrue(self.released(wheel))
        self.assertEqual(wheel.sessions[0].reason, "store_ended")

    def test_the_ghost_finished_before_a_safe_point(self):
        wheel = self.wheel(alive=lambda: False)
        wheel.on_view(self.view)
        self.assertTrue(self.released(wheel))
        self.assertEqual(self.store.states[-1], {"epoch": 1, "state": "expired", "reason": "ghost_finished"})

    def test_the_runs_end_closes_the_terminal(self):
        wheel = self.wheel(until=self.wall() + wheel_mod.END_MARGIN_SECONDS + 3600)
        self.hold_like_the_hook()
        wheel.on_view(self.view)
        self.held()
        self.wall.at = wheel.until - wheel_mod.END_MARGIN_SECONDS      # the run's end is near
        self.assertTrue(self.released(wheel))
        self.assertEqual(self.store.states[-1]["reason"], "run_ending")

    def test_type_see_hand_back_and_the_token_never_leaves(self):
        wheel = self.wheel()
        self.hold_like_the_hook()
        wheel.on_view(self.view)
        self.held()
        import base64
        seen = threading.Event()
        plain_call = self.store.call

        def call(method, path, body=None):
            answer = plain_call(method, path, body)
            if b"got hello" in self.store.out:
                seen.set()
            return answer
        wheel.call = call                           # the take reads its wheel's `call` on every request
        with self.store.lock:
            self.store.inputs.append({"seq": 1, "data": base64.b64encode(f"hello {TOKEN}\n".encode()).decode()})
        self.assertTrue(seen.wait(self.BOUND), "the shell's answer came back")
        self.assertIn(b"got hello [REDACTED_RUN_SECRET]", self.store.out)
        self.assertNotIn(TOKEN.encode(), self.store.out, "even the holder never sees the account's token")
        self.store.view.update(state="handback", mode="ghost", note="all yours")
        self.assertTrue(self.released(wheel))
        self.assertEqual(self.store.states[-1]["state"], "returned")
        with open(wheel.note_path) as handle:
            note = handle.read()
        self.assertIn("They left a note: all yours", note)
        self.assertIn("Keep their changes unless they break the ticket's acceptance", note)

    def test_finish_stops_the_run(self):
        wheel = self.wheel()
        self.hold_like_the_hook()
        wheel.on_view(self.view)
        self.held()
        self.store.view.update(state="handback", mode="finish")
        self.assertTrue(self.released(wheel))
        self.assertEqual([s.epoch for s in self.finished], [1])
        self.assertEqual(self.store.states[-1]["state"], "finished")
        self.assertFalse(os.path.exists(wheel.note_path), "the run stops: no note for a ghost that will not go on")

    def test_an_end_at_the_instant_of_the_open_never_hangs(self):
        """The flake's cause: a take that ended within moments of the open
        signalled a process group the shell had not made yet, left the shell
        running and read its terminal for ever. Now the group exists from the
        fork, and the last read never waits."""
        wheel = self.wheel()
        self.hold_like_the_hook()
        self.store.forgot = True                    # the store has forgotten it before the shell even starts
        wheel.on_view(self.view)
        self.assertTrue(self.released(wheel), "never held for ever")
        session = wheel.sessions[0]
        self.assertEqual(session.reason, "store_ended")
        if session.process is not None:
            self.assertIsNotNone(session.process.poll(), "the shell is gone")

    def test_a_shell_that_outlives_its_group_is_still_closed(self):
        """`_close_shell` with a shell that has no group of its own (the old
        race): it is signalled itself, and the last read returns at once."""
        master, slave = os.openpty()
        process = subprocess.Popen([sys.executable, "-I", "-c", "import time\ntime.sleep(600)"], stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        session = wheel_mod.Session(self.wheel(), dict(self.view))
        session.process, session.master = process, master
        done = threading.Thread(target=session._close_shell, daemon=True)
        done.start()
        done.join(self.BOUND)
        self.assertFalse(done.is_alive(), "closing the shell never waits for ever")
        self.assertIsNotNone(process.poll())

    def test_the_terminal_has_the_tools_environment_and_no_token(self):
        wheel = self.wheel()
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", wheel.env)


class Supervisor(unittest.TestCase):
    def test_the_orders_poll_carries_the_wheel_and_a_finish_stops_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls, killed = [], []
            pages = [{"orders": [], "wheel": {"epoch": 3, "state": "returned"}}]

            def call(method, path, body=None):
                calls.append((method, path, body))
                return (200, pages.pop(0)) if method == "GET" and pages else (403, {}) if method == "GET" else (200, {})

            s = orders.Supervisor({"grant": GRANT, "url": "http://127.0.0.1:9"}, tmp, tmp, until=time.time() + 3600, call=call, kill=killed.append)
            s.wheel = wheel_mod.Wheel({"grant": GRANT}, tmp, tmp, {}, s.until, call=call)
            s.start()
            s._thread.join(5)
            self.assertIn("&wheel=", calls[0][1])
            self.assertEqual(calls[1], ("POST", "/v1/session/wheel/state", {"epoch": 3, "state": "closed"}),
                             "a wheel this run never opened, already over: it says it closed, so the store does not wait")
            process = type("P", (), {"pid": 0, "poll": lambda self: None})()
            s.attach(process)
            s.finish_by_person("Nick")
            self.assertEqual(killed, [process])
            with open(os.path.join(tmp, orders.STOPPED_FILE)) as handle:
                self.assertEqual(json.load(handle)["by"], "wheel")


class Switch(unittest.TestCase):
    def test_off_unless_on_and_only_with_orders(self):
        self.assertFalse(config.parse(fx.BUSINESS).sessions_wheel, "the other company: off")
        self.assertTrue(config.parse(fx.BUSINESS + "sessions:\n  orders: true\n  wheel: true\n").sessions_wheel)
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "sessions:\n  wheel: true\n")

    def test_the_terminal_capability(self):
        ctx = sessions.Context("bromigos", "acme", "control", "https://github.com", {"app": 101})
        self.assertEqual(ctx.capabilities("app", 1, False)["terminal"]["state"], "not_enabled")
        ctx.wheel = True
        on = ctx.capabilities("app", 1, False)["terminal"]
        self.assertEqual(on["state"], "available")
        self.assertIn("Take the wheel", on["say"])
        self.assertEqual(ctx.capabilities("app", 1, True)["terminal"]["state"], "unavailable", "no wheel for runs before it existed")


if __name__ == "__main__":
    unittest.main()
