"""An owner's orders, carried out in the ghost's run (docs/sessions.md,
"Orders"): stop, pause, resume.

`work.py run` starts a `Supervisor` beside the Claude Code CLI when the
business turned orders on (business.yml `sessions.orders`) and the run has a
session grant. It asks the account broker for this session's orders
(`GET /v1/session/orders?wait=25`, with the grant: a long poll, which also
tells the store the run is working) and carries out the newest:

  * stop: writes `stopped.json` in the run's output (who and when, for the
    finish job) and ends the CLI's whole process group now (SIGTERM, then
    SIGKILL after 10 seconds). What the ghost committed so far is collected
    as at any other end of the run, and goes through the checks and review.
  * pause: writes the `hold` file beside the grant; the run's PreToolUse
    hook (scripts/ghosts_hold_hook.py) then holds the ghost before its next
    tool call until the file goes. Its `until` is the run's own time.
  * resume: removes the `hold` file.

Then it says what it did (`POST /v1/session/orders/{id}/done` with a plain
line), which the session's transcript shows. It never types into anything.

With the wheel on (business.yml `sessions.wheel`), the same poll says until
when this run can hand its terminal to an owner and brings back the wheel's
state, which it hands to `agentlib/wheel.py`; a person who finishes the work
at the wheel stops the run here as a stop order would.
Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import signal
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

__all__ = ["Supervisor", "STOPPED_FILE"]

STOPPED_FILE = "stopped.json"
WAIT_SECONDS = 25
TIMEOUT_SECONDS = WAIT_SECONDS + 15
GRACE_SECONDS = 10
_ORDER_ID = re.compile(r"cho_[0-9a-hjkmnp-tv-z]{26}")


def _hhmm(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%H:%M UTC")


class Supervisor:
    def __init__(self, grant: dict, grant_dir: str, out_dir: str, until: float, call=None, clock=time.time, sleep=time.sleep,
                 kill=None, wheel=None):
        self.grant, self.grant_dir, self.out_dir, self.until = grant, grant_dir, out_dir, until
        self.call = call or self._call
        self.clock, self.sleep = clock, sleep
        self.kill = kill or self._kill
        self.process = None
        self.stopped = None
        self.done: list = []
        # The wheel (agentlib/wheel.py), when the business turned it on.
        self.wheel = wheel
        self._quit = threading.Event()
        self._thread = threading.Thread(target=self._run, name="orders", daemon=True)

    @property
    def hold_path(self) -> str:
        return os.path.join(self.grant_dir, "hold")

    def start(self) -> "Supervisor":
        self._thread.start()
        return self

    def attach(self, process) -> None:
        """The CLI's process, once it runs."""
        self.process = process
        if self.stopped is not None:
            self.kill(process)

    def alive(self) -> bool:
        """Whether the CLI is still running (the wheel waits for its hold)."""
        return self.stopped is None and (self.process is None or self.process.poll() is None)

    def finish_by_person(self, holder: str = "") -> None:
        """A person at the wheel finishes the work themselves: the run stops
        as for a stop order, and the finish job is told a person finished it."""
        now = self.clock()
        self.stopped = {"by": "wheel", "holder": holder[:80], "at": int(now)}
        try:
            with open(os.path.join(self.out_dir, STOPPED_FILE), "w", encoding="utf-8") as handle:
                json.dump(self.stopped, handle)
        except OSError:
            pass
        if self.process is not None:
            self.kill(self.process)

    def close(self, timeout: float = 5.0) -> None:
        self._quit.set()
        if self.wheel is not None:
            self.wheel.close("run_ending")
        self._thread.join(timeout)
        try:
            os.remove(self.hold_path)
        except FileNotFoundError:
            pass

    def _call(self, method: str, path: str, body: dict | None = None, timeout: float = TIMEOUT_SECONDS) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
        request = urllib.request.Request(self.grant["url"] + path, data=data, method=method,
                                         headers={"Authorization": f"Bearer {self.grant['grant']}", "Accept": "application/json",
                                                  "Content-Type": "application/json", "User-Agent": "ghost-orders"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=timeout) as response:
                status, raw = response.status, response.read(65536)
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

    @staticmethod
    def _kill(process) -> None:
        """The CLI's whole process group: SIGTERM, then SIGKILL."""
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except OSError:
            return
        deadline = time.time() + GRACE_SECONDS
        while time.time() < deadline:
            if process.poll() is not None:
                return
            time.sleep(0.2)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass

    def carry_out(self, order: dict) -> str:
        """One order; the line that says what was done."""
        kind, now = order.get("order"), self.clock()
        if kind == "stop":
            self.stopped = {"order_id": order.get("order_id"), "at": int(now)}
            try:
                with open(os.path.join(self.out_dir, STOPPED_FILE), "w", encoding="utf-8") as handle:
                    json.dump(self.stopped, handle)
            except OSError:
                pass
            try:
                os.remove(self.hold_path)
            except FileNotFoundError:
                pass
            if self.wheel is not None:
                threading.Thread(target=self.wheel.close, args=("stopped",), daemon=True).start()
            if self.process is not None:
                self.kill(self.process)
            return f"Stopped at {_hhmm(now)} by an owner's order: the ghost ended its work here. What it did goes to the checks and review."
        if kind == "pause":
            with open(self.hold_path, "w", encoding="utf-8") as handle:
                json.dump({"order_id": order.get("order_id"), "until": self.until}, handle)
            return f"Paused at {_hhmm(now)} by an owner's order: the ghost holds before its next step until it is resumed."
        if kind == "resume":
            try:
                os.remove(self.hold_path)
            except FileNotFoundError:
                pass
            return f"Resumed at {_hhmm(now)} by an owner's order: the ghost goes on."
        return ""

    def _run(self) -> None:
        failures = 0
        while not self._quit.is_set() and self.stopped is None:
            status, page = self.call("GET", f"/v1/session/orders?wait={WAIT_SECONDS}" + (self.wheel.poll_query() if self.wheel is not None else ""))
            if status != 200:
                failures += 1
                if status in (403, 404) or failures > 60:
                    return      # the grant is gone, or orders are off: nothing more to carry out
                self._quit.wait(min(30, 2 * failures))
                continue
            failures = 0
            if self.wheel is not None and isinstance(page.get("wheel"), dict):
                self.wheel.on_view(page["wheel"])
            for order in (page.get("orders") if isinstance(page.get("orders"), list) else [])[-1:]:
                if not isinstance(order, dict) or not isinstance(order.get("order_id"), str) or not _ORDER_ID.fullmatch(order["order_id"]):
                    continue
                line = self.carry_out(order)
                if line:
                    for _ in range(3):
                        said, _answer = self.call("POST", f"/v1/session/orders/{order['order_id']}/done", {"line": line})
                        if said in (200, 404, 409):
                            break
                        self.sleep(2)
                    self.done.append((order["order"], line))
