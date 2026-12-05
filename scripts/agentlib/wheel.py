"""The wheel, the sandbox's side (docs/sessions.md, "The wheel"): an owner
takes the ghost's terminal from any screen, works in this same sandbox, and
hands it back.

`work.py run` makes a `Wheel` beside the order supervisor (agentlib/orders.py)
when the business turned the wheel on (business.yml `sessions.wheel`) and the
run has a session grant. The supervisor's orders poll says until when this
run can hand over its terminal (`wheel=<the run's end>`) and brings back the
wheel's state; on a take this module:

  1. holds the ghost at its next safe point: it writes `wheel-hold` beside the
     grant, and the run's PreToolUse hook (scripts/ghosts_hold_hook.py) holds
     before the ghost's next tool call, keeping `holding` while it truly
     waits. Only then does the terminal open;
  2. snapshots the checkout (HEAD and a tree of every file, through a
     throwaway index: nothing of the checkout's own index changes);
  3. opens a terminal: a shell on a new pseudo-terminal, in the checkout,
     with exactly the environment the CLI gives the ghost's tools
     (agentlib/claude_cli.py `tools_env`: the same egress proxy and grant,
     HOME, PATH, the output folder) and never the model account's token;
  4. carries the terminal over plain HTTP, every connection outbound from
     this machine through the account broker's grant listener: output frames
     in by POST, the holder's input frames out by a long poll. Nothing here
     listens. The run's own secret values (the account's token, the run's
     grants) are cut from the output before it leaves, even for the holder;
  5. on hand-back closes the shell, diffs the checkout against the snapshot,
     and leaves the ghost a note (`wheel-note`) that its hook gives it at its
     next step instead of the tool call it was about to make; or, when the
     person finishes the work themselves, stops the run the way an owner's
     stop does.

It never leaves the ghost held: the hold has the run's own end in it; the
terminal ends after 10 minutes without input, a minute without a word from
the store, or the run's end, whatever the store says; and every end removes
the hold. Standard library only.
"""

from __future__ import annotations

import base64
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

__all__ = ["Wheel", "Session", "snapshot", "changes", "SecretCutter"]

WAIT_SECONDS = 25
TIMEOUT_SECONDS = WAIT_SECONDS + 15
SAFE_POINT_SECONDS = 300          # the ghost must reach a safe point within this
IDLE_SECONDS = 600                # no input for this long ends the terminal here too
LOST_SECONDS = 60                 # no word from the store for this long ends it
END_MARGIN_SECONDS = 60           # the terminal closes this long before the run's end
FRAME_BYTES = 32 * 1024           # one output frame (base64 stays under the broker's 64 KiB)
MAX_PENDING_BYTES = 256 * 1024    # output kept while the store cannot be reached
FLUSH_SECONDS = 0.04
HOLD_BACK_SECONDS = 0.3           # how long a possible start of a secret waits for the rest
ENDED = ("returned", "finished", "expired")
GRACE_SECONDS = 2.0
# The shell's own session (Popen starts it, `start_new_session`, so its group
# exists from the first instant and `_close_shell` can always signal it), with
# the terminal as its controlling terminal.
_CTTY = ("import os, fcntl, sys, termios\n"
         "try:\n    os.setsid()\nexcept OSError:\n    pass\n"
         "fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
         "os.execvp(sys.argv[1], sys.argv[1:])\n")
RC = ("PS1='(wheel) \\w \\$ '\n"
      "echo 'You have the wheel: this is the ghost'\"'\"'s sandbox. Type exit, or hand it back from your screen, when you are done.'\n")


def _hhmm(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%H:%M UTC")


def _git(args: list, cwd: str, env: dict | None = None) -> str:
    try:
        done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""


def snapshot(checkout: str) -> dict:
    """The checkout as it is: HEAD and a tree of every file not ignored,
    made through a throwaway index (the checkout's own index stays as it was)."""
    head = _git(["rev-parse", "--verify", "-q", "HEAD"], checkout)
    with tempfile.TemporaryDirectory(prefix="wheel-") as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(scratch, "index")}
        _git(["add", "-A", "--", "."], checkout, env)
        tree = _git(["write-tree"], checkout, env)
    return {"head": head, "tree": tree}


def changes(checkout: str, before: dict, limit: int = 900) -> str:
    """What changed since the snapshot, in one plain line: the commits made,
    and the files changed with their counts. "" when nothing did."""
    after = snapshot(checkout)
    parts = []
    if before.get("head") and after.get("head") and after["head"] != before["head"]:
        subjects = _git(["log", "--format=%s", "-n", "10", f"{before['head']}..{after['head']}"], checkout).splitlines()
        if subjects:
            parts.append(f"{len(subjects)} commit{'s' if len(subjects) != 1 else ''} (" + "; ".join(s[:80] for s in subjects) + ")")
        else:
            parts.append(f"HEAD moved from {before['head'][:10]} to {after['head'][:10]}")
    if before.get("tree") and after.get("tree") and after["tree"] != before["tree"]:
        names = _git(["diff", "--name-status", "--no-renames", before["tree"], after["tree"]], checkout).splitlines()
        stat = _git(["diff", "--shortstat", before["tree"], after["tree"]], checkout)
        listed = ", ".join(" ".join(line.split("\t", 1)) for line in names[:15]) + (f" and {len(names) - 15} more" if len(names) > 15 else "")
        counts = re.findall(r"([0-9]+) insertion|([0-9]+) deletion", stat)
        plus = sum(int(a) for a, _ in counts if a)
        minus = sum(int(b) for _, b in counts if b)
        parts.append(f"{len(names)} file{'s' if len(names) != 1 else ''} ({listed}; +{plus} -{minus})")
    return "; ".join(parts)[:limit]


class SecretCutter:
    """Cuts the run's own secret values out of a byte stream, across frame
    boundaries: a tail that could be the start of one waits a moment for the
    rest."""

    MARK = b"[REDACTED_RUN_SECRET]"

    def __init__(self, exact=(), clock=time.monotonic):
        self.secrets = sorted({v.encode() for v in exact if isinstance(v, str) and len(v) >= 8}, key=len, reverse=True)
        self.held = b""
        self.since = 0.0
        self.clock = clock

    def feed(self, raw: bytes) -> bytes:
        data = self.held + raw
        for value in self.secrets:
            data = data.replace(value, self.MARK)
        keep = 0
        for value in self.secrets:
            for size in range(min(len(value) - 1, len(data)), 0, -1):
                if data.endswith(value[:size]):
                    keep = max(keep, size)
                    break
        if keep and not self.held:
            self.since = self.clock()
        self.held = data[len(data) - keep:] if keep else b""
        return data[:len(data) - keep] if keep else data

    def flush(self, force: bool = False) -> bytes:
        """What was held back, once it has waited long enough (or now)."""
        if self.held and (force or self.clock() - self.since >= HOLD_BACK_SECONDS):
            out, self.held = self.held, b""
            return out
        return b""


class Session:
    """One take of the wheel (one epoch), from the hold to the hand-back."""

    def __init__(self, wheel: "Wheel", view: dict):
        self.wheel, self.epoch = wheel, view["epoch"]
        self.view = dict(view)
        self.holder = view.get("holder") or "a person"
        self.ending = threading.Event()
        self.reason = None          # why it ends: handback, finish, expired (the store's), or one of ours
        self.store_reason = None
        self.lock = threading.Lock()
        self.pending: list = []     # [(seq, bytes)] not yet taken by the store
        self.pending_bytes = 0
        self.buffer = b""
        self.seq = 0
        self.after = 0
        self.last_contact = wheel.clock()
        self.last_input = wheel.clock()
        self.held_at = None
        self.process = None
        self.master = None
        self.cutter = SecretCutter(wheel.exact, wheel.clock)
        self.result = None
        self.thread = threading.Thread(target=self._run, name=f"wheel-{self.epoch}", daemon=True)

    # -- what the store says ---------------------------------------------------
    def update(self, view: dict) -> None:
        self.view.update(view)
        state = view.get("state")
        if state == "handback":
            self.end("finish" if view.get("mode") == "finish" else "handback")
        elif state in ENDED:
            self.store_reason = view.get("reason")
            self.end("store_ended")

    def end(self, reason: str) -> None:
        with self.lock:
            if self.reason is None:
                self.reason = reason
        self.ending.set()

    # -- the steps -------------------------------------------------------------
    def _run(self) -> None:
        wheel = self.wheel
        try:
            self._write(wheel.hold_path, {"epoch": self.epoch, "until": wheel.until})
            if not self._wait_for_hold():
                return
            before = snapshot(wheel.checkout)
            try:
                self._open()
            except OSError:
                self.end("open_failed")
                return
            self.held_at = wheel.wall()
            if not self._say("held"):
                self.end(self.reason or "store_ended")
            threads = [threading.Thread(target=self._read, daemon=True), threading.Thread(target=self._input, daemon=True)]
            for thread in threads:
                thread.start()
            self._pump()
            self._close_shell()
            self._send_pending(final=True)
            summary = changes(wheel.checkout, before)
            self._hand_back(summary)
        finally:
            self._release()

    def _wait_for_hold(self) -> bool:
        """Until the hook truly holds (its marker), the take ends, or the
        ghost will not come back to a tool call."""
        wheel = self.wheel
        deadline = wheel.clock() + SAFE_POINT_SECONDS
        while not self.ending.is_set():
            if wheel.holding():
                return True
            if not wheel.alive():
                self.end("ghost_finished")
                break
            if wheel.clock() >= deadline:
                self.end("no_safe_point")
                break
            if wheel.wall() >= wheel.until - END_MARGIN_SECONDS:
                self.end("run_ending")
                break
            self.ending.wait(0.25)
        self._report_unopened()
        return False

    def _report_unopened(self) -> None:
        reason = self.reason
        if reason in ("handback", "finish"):
            state, why = ("finished", None) if reason == "finish" else ("returned", None)
            if reason == "finish":
                self.wheel.finish(self)
        elif reason == "store_ended":
            state, why = "closed", None
        else:
            state, why = "expired", reason
        self._say(state, why)

    def _open(self) -> None:
        wheel = self.wheel
        master, slave = os.openpty()
        self._resize(master, self.view.get("cols") or 120, self.view.get("rows") or 40)
        env = {**wheel.env, "TERM": "xterm-256color"}
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        rc = os.path.join(wheel.grant_dir, "wheel-rc")
        with open(rc, "w", encoding="utf-8") as handle:
            handle.write(RC)
        shell = wheel.shell or ["bash", "--noprofile", "--rcfile", rc, "-i"]
        try:
            # Its own session from the fork: until 2026-12-02 the wrapper made it, and a take that
            # ended within moments of the open signalled a group not made yet, left the shell
            # running and waited for its output for ever (test_wheel's flakes).
            self.process = subprocess.Popen([sys.executable, "-I", "-c", _CTTY, *shell], stdin=slave, stdout=slave, stderr=slave, cwd=wheel.checkout,
                                            env=env, close_fds=True, start_new_session=True)
        finally:
            os.close(slave)
        self.master = master

    @staticmethod
    def _resize(fd: int, cols: int, rows: int) -> None:
        import fcntl
        import struct
        import termios
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", int(rows), int(cols), 0, 0))
        except OSError:
            pass

    def _read(self) -> None:
        """The terminal's output, as it comes, into the buffer."""
        while True:
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                chunk = b""
            if not chunk:
                self.end("shell_exited")
                return
            out = self.cutter.feed(chunk)
            with self.lock:
                self.buffer += out

    def _input(self) -> None:
        """The holder's input frames, by a long poll; and the wheel's state."""
        failures = 0
        while not self.ending.is_set():
            status, page = self.wheel.call("GET", f"/v1/session/wheel/in?epoch={self.epoch}&after={self.after}&wait={WAIT_SECONDS}")
            if status == 200:
                failures = 0
                self.last_contact = self.wheel.clock()
                for frame in page.get("frames") or []:
                    if not isinstance(frame, dict) or not isinstance(frame.get("seq"), int) or frame["seq"] <= self.after:
                        continue
                    self.after = frame["seq"]
                    if isinstance(frame.get("data"), str):
                        try:
                            raw = base64.b64decode(frame["data"], validate=True)
                        except ValueError:
                            continue
                        self.last_input = self.wheel.clock()
                        try:
                            os.write(self.master, raw)
                        except OSError:
                            pass
                    elif isinstance(frame.get("resize"), dict):
                        self._resize(self.master, frame["resize"].get("cols") or 120, frame["resize"].get("rows") or 40)
                self.update(page)
                continue
            if status == 409:
                # The store no longer has this wheel (it restarted, or ended it).
                self.store_reason = (page or {}).get("reason") or "store_restart"
                self.end("store_ended")
                return
            failures += 1
            self.ending.wait(min(5.0, 0.5 * failures))

    def _pump(self) -> None:
        """Send the output as it comes, and end the terminal on our own
        clocks whatever the store says."""
        wheel = self.wheel
        while not self.ending.wait(FLUSH_SECONDS):
            self._send_pending()
            now = wheel.clock()
            if now - self.last_contact > LOST_SECONDS:
                self.end("connection_lost")
            elif now - self.last_input > IDLE_SECONDS:
                self.end("idle")
            elif wheel.wall() >= wheel.until - END_MARGIN_SECONDS:
                self.end("run_ending")

    def _take_frames(self, final: bool) -> None:
        with self.lock:
            data, self.buffer = self.buffer, b""
            data += self.cutter.flush(force=final)
            while data:
                piece, data = data[:FRAME_BYTES], data[FRAME_BYTES:]
                self.seq += 1
                self.pending.append((self.seq, piece))
                self.pending_bytes += len(piece)
            while self.pending_bytes > MAX_PENDING_BYTES and len(self.pending) > 1:
                self.pending_bytes -= len(self.pending.pop(0)[1])

    def _send_pending(self, final: bool = False) -> None:
        self._take_frames(final)
        tries = 3 if final else 1
        while self.pending and tries:
            with self.lock:
                batch, size = [], 0
                for seq, piece in self.pending:
                    if batch and size + len(piece) > FRAME_BYTES:
                        break
                    batch.append((seq, piece))
                    size += len(piece)
            status, page = self.wheel.call("POST", "/v1/session/wheel/out",
                                           {"epoch": self.epoch, "frames": [{"seq": s, "data": base64.b64encode(p).decode("ascii")} for s, p in batch]})
            if status == 200:
                self.last_contact = self.wheel.clock()
                with self.lock:
                    done = {s for s, _ in batch}
                    self.pending_bytes -= sum(len(p) for s, p in self.pending if s in done)
                    self.pending = [(s, p) for s, p in self.pending if s not in done]
                self.update(page)
                continue
            if status == 409:
                self.store_reason = (page or {}).get("reason") or "store_restart"
                self.end("store_ended")
                return
            tries -= 1
            if final and tries:
                time.sleep(0.5)

    @staticmethod
    def _signal(process, sig) -> None:
        """The shell's whole group; the shell itself when there is no group."""
        try:
            os.killpg(process.pid, sig)
        except OSError:
            try:
                process.send_signal(sig)
            except OSError:
                pass

    def _close_shell(self) -> None:
        process = self.process
        if process is None:
            return
        for sig in (signal.SIGHUP, signal.SIGTERM):
            if process.poll() is not None:
                break
            self._signal(process, sig)
            try:
                process.wait(GRACE_SECONDS)
                break
            except subprocess.TimeoutExpired:
                continue
        if process.poll() is None:
            self._signal(process, signal.SIGKILL)
            try:
                process.wait(GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                pass
        # What the shell printed last, without waiting: anything still holding the
        # terminal open must never keep the ghost held.
        try:
            os.set_blocking(self.master, False)
        except OSError:
            pass
        while True:
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                break
            if not chunk:
                break
            with self.lock:
                self.buffer += self.cutter.feed(chunk)
        try:
            os.close(self.master)
        except OSError:
            pass

    def _hand_back(self, summary: str) -> None:
        """The ghost is told what changed (before it goes on), or the run
        stops when the person finished it; then the store is told."""
        wheel, reason = self.wheel, self.reason
        ended = wheel.wall()
        note = self.view.get("note")
        if reason == "finish":
            self.result = ("finished", None, summary)
            wheel.finish(self)
            self._say("finished", None, summary)
            return
        what = f"changed: {summary}" if summary else "changed nothing in the checkout"
        words = (f"A person ({self.holder}) had the wheel of this work from {_hhmm(self.held_at or ended)} to {_hhmm(ended)}: they worked in this "
                 f"sandbox's terminal while you held, and {what}." + (f" They left a note: {note}" if note else "") +
                 " Keep their changes unless they break the ticket's acceptance. Look at the files again before you go on: the tool call you were "
                 "about to make was not run, so make it again only if it is still right.")
        self._write(wheel.note_path, None, text=words)
        if reason == "handback":
            self.result = ("returned", None, summary)
            self._say("returned", None, summary)
        elif reason == "shell_exited":
            self.result = ("returned", "shell_exited", summary)
            self._say("returned", None, summary)
        elif reason == "store_ended":
            self.result = ("closed", self.store_reason, summary)
            self._say("closed", None, summary)
        else:
            self.result = ("expired", reason, summary)
            self._say("expired", reason, summary)

    def _say(self, state: str, reason: str | None = None, summary: str = "") -> bool:
        body = {"epoch": self.epoch, "state": state, **({"reason": reason} if reason else {}), **({"changes": summary} if summary else {})}
        for attempt in range(4):
            status, page = self.wheel.call("POST", "/v1/session/wheel/state", body)
            if status == 200:
                self.last_contact = self.wheel.clock()
                if state == "held":
                    self.update(page)
                return True
            if status in (400, 404, 409):
                if status == 409 and state == "held":
                    self.store_reason = (page or {}).get("reason")
                    self.end("store_ended")
                return False
            if self.ending.is_set() and state == "held":
                return False
            time.sleep(min(2.0, 0.5 * (attempt + 1)))
        return False

    def _release(self) -> None:
        """Whatever happened, the ghost is let go."""
        for path in (self.wheel.hold_path,):
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        self.wheel.finished_session(self)

    @staticmethod
    def _write(path: str, data, text: str | None = None) -> None:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text if text is not None else json.dumps(data))


class Wheel:
    """The run's wheel: at most one take at a time, each a `Session`."""

    def __init__(self, grant: dict, grant_dir: str, checkout: str, env: dict, until: float, exact=(), call=None, shell=None,
                 alive=None, on_finish=None, clock=time.monotonic, wall=time.time):
        self.grant, self.grant_dir, self.checkout, self.env, self.until = grant, grant_dir, checkout, dict(env), until
        self.env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        self.exact = tuple(exact)
        self.call = call or self._call
        self.shell = shell
        self.alive = alive or (lambda: True)
        self.on_finish = on_finish
        self.clock, self.wall = clock, wall
        self.lock = threading.Lock()
        self.current: Session | None = None
        self.seen: set = set()
        self.sessions: list = []

    @property
    def hold_path(self) -> str:
        return os.path.join(self.grant_dir, "wheel-hold")

    @property
    def note_path(self) -> str:
        return os.path.join(self.grant_dir, "wheel-note")

    def holding(self) -> bool:
        """Whether the run's hook truly holds the ghost now (its marker, and
        its process alive)."""
        try:
            with open(os.path.join(self.grant_dir, "holding"), encoding="utf-8") as handle:
                pid = json.load(handle).get("pid")
        except (OSError, ValueError, AttributeError):
            return False
        if not isinstance(pid, int):
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def poll_query(self) -> str:
        """What the orders poll adds: until when this run can hand over its terminal."""
        return f"&wheel={int(self.until)}"

    def on_view(self, view) -> None:
        """The wheel's state from the orders poll."""
        if not isinstance(view, dict) or not isinstance(view.get("epoch"), int) or isinstance(view.get("epoch"), bool):
            return
        with self.lock:
            current = self.current
            if current is not None and current.epoch == view["epoch"]:
                current.update(view)
                return
            if current is not None or view["epoch"] in self.seen:
                return
            self.seen.add(view["epoch"])
            if view.get("state") == "requested":
                session = Session(self, view)
                self.current = session
                self.sessions.append(session)
                session.thread.start()
                return
        # A wheel this run never opened, already over or handed back: tell the
        # store this run closed it, so it does not wait.
        if view.get("state") in ("handback", *ENDED):
            self.call("POST", "/v1/session/wheel/state", {"epoch": view["epoch"], "state": "closed"})

    def finish(self, session: Session) -> None:
        """The person finishes the work themselves: the run stops."""
        if self.on_finish is not None:
            try:
                self.on_finish(session)
            except Exception:  # noqa: BLE001 - the hold is released whatever happens
                pass

    def finished_session(self, session: Session) -> None:
        with self.lock:
            if self.current is session:
                self.current = None

    def close(self, reason: str = "run_ending", timeout: float = 30.0) -> None:
        """The run is ending: any terminal closes, and the ghost is let go."""
        with self.lock:
            current = self.current
        if current is not None:
            current.end(reason)
            current.thread.join(timeout)
        for path in (self.hold_path, os.path.join(self.grant_dir, "wheel-rc")):
            try:
                os.remove(path)
            except FileNotFoundError:
                pass

    def _call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.grant["url"] + path, data=data, method=method,
                                         headers={"Authorization": f"Bearer {self.grant['grant']}", "Accept": "application/json",
                                                  "Content-Type": "application/json", "User-Agent": "ghost-wheel"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                status, raw = response.status, response.read(1024 * 1024)
        except urllib.error.HTTPError as error:
            with error:
                status, raw = error.code, error.read(65536)
        except (urllib.error.URLError, OSError, ValueError):
            return 0, {}
        try:
            answer = json.loads(raw.decode("utf-8"))
        except ValueError:
            answer = {}
        return status, answer if isinstance(answer, dict) else {}
