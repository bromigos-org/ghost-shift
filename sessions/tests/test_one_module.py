"""The store runs as `python3 /app/sessions.py` (Dockerfile ENTRYPOINT), so its
own module is `__main__`. The modules beside it reach back with
`from sessions import Busy, ...` (coordination.py). On 2026-12-14 that import
loaded a second copy of sessions.py: its Busy was not the running store's, a
full pool's PoolFull went past coordination's `except Busy`, the coordination
thread ended, /healthz answered 503 and the kubelet restarted the store (the
pin bot read it as agent-sessions a7f2b30 not starting, lab-infra#1037).

No database here: the first test starts sessions.py the way the image does
and stops it before it opens anything; the second runs the worker's loop."""

import os
import subprocess
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import sessions  # noqa: E402,F401  (puts agentlib on the path, as in the image)
import coordination as C  # noqa: E402

# Runs sessions.py as __main__ exactly as `python3 sessions.py` does, with
# ports that make main() stop at once, and checks at its sys.exit what a module
# beside it gets from `from sessions import ...`.
PROBE = r"""
import os, runpy, sys
os.environ["SESSIONS_WRITER_PORT"] = "not-a-port"   # main() returns 2 before any database
real_exit = sys.exit

def at_exit(code=0):
    running = sys.modules["__main__"]
    import coordination                     # what the store imports beside it
    from sessions import Busy, PoolFull
    print("same-module" if sys.modules.get("sessions") is running else "second-copy")
    print("caught" if issubclass(running.PoolFull, Busy) else "missed")
    try:
        raise running.PoolFull()
    except Busy:
        print("except-busy-matches")
    except Exception:
        print("except-busy-misses")
    real_exit(code)

sys.exit = at_exit
sys.argv = ["sessions.py"]
runpy.run_path("sessions.py", run_name="__main__")
"""


class OneModule(unittest.TestCase):
    def test_modules_beside_the_store_get_the_running_store(self):
        done = subprocess.run([sys.executable, "-c", PROBE], cwd=HERE, capture_output=True, text=True, timeout=120)
        lines = done.stdout.split()
        self.assertEqual(done.returncode, 2, done.stderr[-2000:])
        self.assertIn("same-module", lines, done.stdout + done.stderr[-2000:])
        self.assertIn("caught", lines)
        self.assertIn("except-busy-matches", lines)


class _ForeignPoolFull(Exception):
    """Neither Busy nor psycopg.Error: what the second copy's PoolFull was."""


class _Port:
    def __init__(self):
        self.logs = []
        self.worker = None

    def log(self, **fields):
        self.logs.append(fields)
        self.worker.stop.set()


class WorkerKeepsGoing(unittest.TestCase):
    def test_an_unexpected_error_is_logged_and_never_ends_the_thread(self):
        port = _Port()
        worker = C.Worker(port)
        port.worker = worker

        def step():
            raise _ForeignPoolFull()

        worker.step = step
        escaped = []
        thread = threading.Thread(target=lambda: self._run(worker, escaped), daemon=True)
        thread.start()
        thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(escaped, [])
        self.assertEqual(port.logs, [{"event": "coordination", "decision": "failed", "reason": "_ForeignPoolFull"}])

    @staticmethod
    def _run(worker, escaped):
        try:
            worker.run()
        except BaseException as error:  # noqa: BLE001
            escaped.append(error)


if __name__ == "__main__":
    unittest.main()
