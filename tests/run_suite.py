"""One unit-test suite, its modules spread over a few worker processes on the
one runner: `python3 -X faulthandler tests/run_suite.py DIR` (CI runs it
through tests/run_suite.sh).

Why (2026-12-10): run as one `python3 -m unittest discover -s DIR -v`, the
engine's 6,100 tests took 8 minutes on the lab's runners and 21 on another business's,
and the copy job (tests/, then lead/tests/) passed its 25-minute limit there
and was cancelled with no test failed. The runners have cores to spare (no CPU
limit) but a business's lane has only six pods, so the suite is split inside
its job, not over more jobs.

The same tests as `unittest discover -s DIR`, run the same way:
  * every worker discovers DIR exactly as `discover` does, so each imports every
    test module before any test runs, as one process did; the workers must
    find the same modules, or the run fails;
  * each test module is run whole, in one worker, its tests in discovery
    order (class and module fixtures as before); a module that does not import
    is an error, as `discover` makes it;
  * the workers take the next module as they finish one: first the modules that
    say `SUITE_RUN_FIRST = True` (a few long ones), then the most tests first,
    so one long module never starts at the end;
  * the log has each module's verbose lines when it ends, then every failure
    and error as unittest prints them (`FAIL: test (module.Class.test)`), the
    slowest modules, `Ran N tests in Xs` and `OK` or `FAILED (...)`;
  * Git's background tidying is off in the workers' environment (GIT_QUIET);
  * each module gets a temp dir of its own (tempfile's and TMPDIR's), removed
    when it ends; a module that leaves anything in it has an error that names
    what (2026-12-16: test runs had filled the workstation's /tmp).

Never waiting forever (2026-12-11: a run on a starved runner printed its last
module and then nothing until the job's limit cancelled it):
  * a module none of whose tests finished for AGENTS_TEST_MODULE_TIMEOUT
    seconds (since 2026-12-24 a window without progress: a slow machine only
    takes longer) has its worker's stacks printed, the worker killed with everything it started,
    the module reported as an error by name, and the rest go on in a fresh
    worker;
  * a worker that dies mid-module is the same: an error that names the module;
  * when no test finished anywhere in the suite for AGENTS_TEST_SUITE_TIMEOUT
    seconds (0 for never) the running modules are stopped the same way, and
    every module still running or never started is listed. Until 2026-12-24
    this was the suite's whole time, and it cut healthy suites on crowded
    runners (three copy jobs in one evening, each with 8,560 to 10,302 tests
    done at 842 s); the job's own timeout-minutes is the hard end.
Both are a business's repository variables (ci.yml passes them; docs/new-
business.md). Unset, they are 600 and 1200 seconds on a runner of four CPUs
or more, and 4/CPUs times that on a smaller one: two CPUs, 1200 and 2400
(2026-12-11: another business's 2-CPU runners on a busy node took 400 s for
a module that takes 99 s here, and the 1200 s suite limit cut the rest).
The suite's is also 4/workers times: a runner with many CPUs but memory for
one worker runs the modules one by one, so it gets 4800 (2026-12-17: the
sandbox's 1.5 GiB runner, 32 CPUs and one worker, was cut at four workers'
limit with 477 modules never run).
SUITE_SHARE (default 1) is the part of the suite limit this suite gets: the
copy job runs two suites in one job.

Exit status: 0 every test passed, 1 a test failed or errored, a module timed
out, the suite timed out, or a worker ended with a module unfinished; 139 a
worker crashed with a segmentation fault (tests/run_suite.sh then runs the
suite once more); 5 no tests ran.

SUITE_ONLY names a file of module names, one a line: only those run (the short copy, tests/copy_select.py).
SUITE_WORKERS sets how many workers, up to what the memory holds. Unset, `workers_wanted` sizes them from
what this runner's cgroup allows: its CPUs (affinity, and cpu.max's quota
where there is one), at most MAX_WORKERS, and its memory (memory.max, or
the machine's): WORKER_MIB each beside RESERVE_MIB, so two under 3 GiB and
four from 4 GiB. cpu.weight (the CPU the pod booked) is printed, not used:
with no CPU limit a runner bursts past it, and a pod that booked 0.3 CPU ran
the suite in 3 minutes on four workers (the lab's ci-general, 2026-12-10).
A starved runner is fixed where it is booked, not by fewer workers.

Standard library only, like everything here.
"""

from __future__ import annotations

import faulthandler
import io
import shutil
import tempfile
import json
import math
import os
import queue
import select
import signal
import subprocess
import sys
import threading
import time
import unittest
import warnings

MAX_WORKERS = 4
WORKER_MIB = 768
RESERVE_MIB = 1024
MODULE_TIMEOUT = 600
SUITE_TIMEOUT = 1200
FULL_CPUS = 4   # the runner the two defaults are for, with as many workers; a smaller one gets more time (`limits`)
SLOWEST = 10
LEFT_SHOWN = 5   # temp entries a module left behind, named in its error
# Said of a module whose worker the kernel ended for memory (tests/guards_check.py reads these words).
KILLED_FOR_MEMORY = " (killed: this machine ran out of memory; run fewer things beside it, or fewer workers with SUITE_WORKERS)"
LINE = "-" * 70
DOUBLE = "=" * 70


# ---------------------------------------------------------------- the worker

def _tests(suite):
    """Every test in a discovered suite, in the order unittest would run it."""
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _tests(item)
        else:
            yield item


def module_of(test) -> str:
    """The module a test belongs to. A module that failed to import, or a
    pattern that failed to load, is its own entry (its id names it)."""
    module = type(test).__module__
    if module.startswith("unittest."):
        return test.id()
    return module


def discover(directory: str) -> dict:
    """module -> its tests, in discovery order, as `unittest discover -s DIR`
    finds them (DIR is put first on sys.path, as there)."""
    loader = unittest.TestLoader()
    suite = loader.discover(directory)
    modules: dict = {}
    for test in _tests(suite):
        modules.setdefault(module_of(test), []).append(test)
    return modules


def run_first(name: str) -> bool:
    """Whether a test module asks to start before the others
    (`SUITE_RUN_FIRST = True`: it is long for its number of tests)."""
    return getattr(sys.modules.get(name), "SUITE_RUN_FIRST", False) is True


class _Ticking(unittest.TextTestResult):
    """A TextTestResult that tells the parent, at most once a second, that a test finished: the parent's clock measures a
    module that makes no progress, not a slow machine (2026-12-24)."""
    tick = None      # set by the worker: sends one line to the parent
    last = 0.0

    def stopTest(self, test):
        super().stopTest(test)
        now = time.monotonic()
        if _Ticking.tick is not None and now - _Ticking.last >= 1.0:
            _Ticking.last = now
            _Ticking.tick()


def run_module(tests) -> dict:
    """Run one module's tests as `unittest -v` would and say what happened."""
    out = io.StringIO()
    stream = unittest.runner._WritelnDecorator(out)
    result = _Ticking(stream, True, 2)
    result.failfast = False
    suite = unittest.TestSuite(tests)
    started = time.perf_counter()
    with warnings.catch_warnings():
        if not sys.warnoptions:
            # As unittest's own main: warnings shown once where they happen.
            warnings.simplefilter("default")
        result.startTestRun()
        try:
            suite(result)
        finally:
            result.stopTestRun()
    seconds = time.perf_counter() - started
    errors = io.StringIO()
    if result.failures or result.errors or result.unexpectedSuccesses:
        result.stream = unittest.runner._WritelnDecorator(errors)
        result.printErrors()
    return {"output": out.getvalue(), "errors": errors.getvalue(), "run": result.testsRun,
            "failures": len(result.failures), "error_count": len(result.errors), "skipped": len(result.skipped),
            "expected_failures": len(result.expectedFailures), "unexpected_successes": len(result.unexpectedSuccesses),
            "seconds": seconds}


TEMP_VARS = ("TMPDIR", "TEMP", "TMP")

# Git's own background tidying, off for everything a test starts (ticket 5473, 2026-12-23: a merge-line group went
# red when shutil.copytree in test_approvals_forge met a .git/objects/maintenance.lock that a detached
# `git maintenance run --auto` held). As GIT_CONFIG_COUNT entries, which no config file a test chooses can undo
# (GIT_CONFIG_GLOBAL, GIT_CONFIG_NOSYSTEM, its own HOME). A test that sets GIT_CONFIG_COUNT itself keeps its own
# entries: these are added after any already in the environment, and replaced wholesale by a child's own count.
GIT_QUIET = (("maintenance.auto", "false"), ("gc.auto", "0"))


def git_quiet(env) -> dict:
    """`env` with GIT_QUIET added after the GIT_CONFIG_COUNT entries it already has."""
    try:
        n = max(0, int(env.get("GIT_CONFIG_COUNT", "0") or 0))
    except ValueError:
        n = 0
    out = dict(env)
    for i, (key, value) in enumerate(GIT_QUIET, start=n):
        out[f"GIT_CONFIG_KEY_{i}"], out[f"GIT_CONFIG_VALUE_{i}"] = key, value
    out["GIT_CONFIG_COUNT"] = str(n + len(GIT_QUIET))
    return out


def run_module_in_own_temp(name: str, tests, run=None) -> dict:
    """`run_module`, with the module's own temp dir (2026-12-16): tempfile
    and every child process (TMPDIR, TEMP, TMP) put temp files in a fresh
    folder for this module alone. What the module leaves there when it ends
    is an error of the module's that names a few of the entries, and the
    folder is removed either way. Test runs had left about 17,800 folders in
    the workstation's /tmp (a 16 GB tmpfs) and a run died with "Disk quota
    exceeded". A test cleans up after itself: tempfile.TemporaryDirectory
    (self.enterContext) or addCleanup(shutil.rmtree, path, True)."""
    run = run or run_module
    before = tempfile.tempdir, {key: os.environ.get(key) for key in TEMP_VARS}
    own = tempfile.mkdtemp(prefix="m-")
    # As /tmp is: anyone may make a folder in it, and only its owner may remove that (a test runs a step as another
    # user, test_desk_model_user).
    os.chmod(own, 0o1777)
    tempfile.tempdir = own
    os.environ.update({key: own for key in TEMP_VARS})
    try:
        answer = run(tests)
    finally:
        tempfile.tempdir = before[0]
        for key, value in before[1].items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            left = sorted(os.listdir(own))
        except OSError:
            left = []
        shutil.rmtree(own, ignore_errors=True)
    if left:
        shown = ", ".join(left[:LEFT_SHOWN]) + (f" and {len(left) - LEFT_SHOWN} more" if len(left) > LEFT_SHOWN else "")
        answer = dict(answer, error_count=answer["error_count"] + 1,
                      errors=answer["errors"] + f"{DOUBLE}\nERROR: {name} (temp files left behind)\n{LINE}\n"
                      f"The module left {len(left)} entries in its temp dir when it ended: {shown}. Clean them up in the test "
                      "(tempfile.TemporaryDirectory with self.enterContext, or addCleanup(shutil.rmtree, path, True)).\n\n")
    return answer


def worker(directory: str, inbox: int, outbox: int) -> int:
    """Discover DIR, say which modules it holds, then run each module the
    parent names on `inbox` and answer on `outbox`, one JSON line each."""
    # As `python3 -m unittest`: the working directory first on sys.path, not
    # this script's (tests/, which lead/tests must not see).
    sys.path[0] = os.getcwd()
    # The parent asks for every thread's stack before it stops a worker.
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    reader = os.fdopen(inbox, "r", encoding="utf-8")
    writer = os.fdopen(outbox, "w", encoding="utf-8")

    def send(message: dict) -> None:
        writer.write(json.dumps(message) + "\n")
        writer.flush()

    modules = discover(directory)
    _Ticking.tick = lambda: send({"tick": 1})
    send({"modules": [[name, len(tests), run_first(name)] for name, tests in modules.items()]})
    for line in reader:
        name = line.strip()
        if not name:
            break
        send({"module": name, **run_module_in_own_temp(name, modules.pop(name))})
    # Out at once, as a process that ran everything: never wait on a thread or
    # server a test left running (2026-12-11, a 2-CPU repro: a worker sat after
    # its last module until the parent killed it; on a runner with no limit on
    # that wait the job ran into its own).
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


# ---------------------------------------------------------------- sizing

def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return None


def memory_mib(read=_read) -> int | None:
    """The memory this runner may use, in MiB: the smaller of its cgroup's
    limit and the machine's (a Kata VM's is its pod's). None when unknown."""
    found = []
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        value = read(path)
        if value and value.isdigit() and int(value) < 1 << 60:
            found.append(int(value) // (1 << 20))
    meminfo = read("/proc/meminfo") or ""
    for line in meminfo.splitlines():
        if line.startswith("MemTotal:"):
            try:
                found.append(int(line.split()[1]) // 1024)
            except (IndexError, ValueError):
                pass
    return min(found) if found else None


def memory_kills(read=_read) -> int | None:
    """How many of this machine's processes the kernel ended for memory: its cgroup's `oom_kill` (memory.events counts a
    kill by the whole machine's shortage too), or the machine's own count (/proc/vmstat). None when neither is there."""
    for path in ("/sys/fs/cgroup/memory.events", "/proc/vmstat"):
        for line in (read(path) or "").splitlines():
            name, _, value = line.partition(" ")
            if name == "oom_kill" and value.strip().isdigit():
                return int(value)
    return None


def cpu_quota(read=_read) -> int | None:
    """The CPUs cpu.max (cgroup v2) or cfs_quota (v1) allows, rounded up;
    None when there is no quota."""
    value = read("/sys/fs/cgroup/cpu.max")
    if value:
        quota, _, period = value.partition(" ")
        if quota.isdigit() and period.isdigit() and int(period):
            return max(1, math.ceil(int(quota) / int(period)))
        return None
    quota, period = read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"), read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if quota and period and quota.isdigit() and period.isdigit() and int(period):
        return max(1, math.ceil(int(quota) / int(period)))
    return None


def cpu_booked(read=_read) -> float | None:
    """The CPUs the pod booked, from cpu.weight as Kubernetes sets it from
    the request (shares = 2 + (weight - 1) * 262142 / 9999; 1024 shares a
    CPU). None when the weight is unset (100, systemd's default) or unread."""
    value = read("/sys/fs/cgroup/cpu.weight")
    if not value or not value.isdigit() or int(value) == 100:
        return None
    shares = 2 + (int(value) - 1) * 262142 / 9999
    return round(shares / 1024, 2)


def cpus_here() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def workers_wanted(environ=os.environ, memory=memory_mib, quota=cpu_quota, cpus=cpus_here) -> int:
    """SUITE_WORKERS if set, but never more than the memory holds (below); else the
    CPUs this runner may use (affinity and cpu.max), at most MAX_WORKERS, and no more than its memory holds:
    WORKER_MIB each beside RESERVE_MIB for the runner and the tests' own
    subprocesses (four workers and the parent peaked at 1.4 GiB together,
    2026-12-10; a 2.5 GiB runner gets two)."""
    mib = memory()
    holds = max(1, (mib - RESERVE_MIB) // WORKER_MIB) if mib is not None else None
    asked = environ.get("SUITE_WORKERS", "").strip()
    if asked:
        try:
            count = max(1, int(asked))
        except ValueError:
            pass
        else:
            # A ghost's machine shows the host's CPUs (20 or more) and has 6 GiB: `SUITE_WORKERS=$(nproc)` filled it,
            # and the kernel ended workers in the middle of their modules (three runs on 2026-12-24).
            if holds is not None and count > holds:
                print(f"SUITE_WORKERS={count} is more than this machine's {mib / 1024:.1f} GiB of memory holds: {holds} worker(s).", flush=True)
                return holds
            return count
    count = min(cpus(), MAX_WORKERS)
    limit = quota()
    if limit is not None:
        count = min(count, limit)
    if holds is not None:
        count = min(count, holds)
    return max(1, count)


def seconds_from(environ, name: str, default: float) -> float:
    value = environ.get(name, "").strip()
    try:
        return float(value) if value else float(default)
    except ValueError:
        return float(default)


def runner_cpus(quota=cpu_quota, cpus=cpus_here) -> int:
    """The CPUs this runner may use: its affinity, and cpu.max's quota where there is one."""
    count, limit = cpus(), quota()
    return max(1, min(count, limit) if limit is not None else count)


def limits(environ=os.environ, cpus=runner_cpus, workers: int = MAX_WORKERS) -> tuple:
    """(module, suite) windows in seconds: how long a module may go with none
    of its tests finishing, and the suite with no test finishing anywhere
    (since 2026-12-24; totals before). AGENTS_TEST_MODULE_TIMEOUT and
    AGENTS_TEST_SUITE_TIMEOUT as set; unset, MODULE_TIMEOUT and SUITE_TIMEOUT,
    scaled up on a runner of fewer than FULL_CPUS CPUs. The suite's also
    where fewer `workers` share its modules (memory holds fewer than the CPUs
    do); a module is one worker's whatever their number. The suite's is then
    times SUITE_SHARE."""
    count = min(cpus(), FULL_CPUS)
    module = seconds_from(environ, "AGENTS_TEST_MODULE_TIMEOUT", MODULE_TIMEOUT * FULL_CPUS / count)
    suite = seconds_from(environ, "AGENTS_TEST_SUITE_TIMEOUT", SUITE_TIMEOUT * FULL_CPUS / max(1, min(count, workers)))
    share = seconds_from(environ, "SUITE_SHARE", 1)
    return module, suite * share if share > 0 else suite


# ---------------------------------------------------------------- the parent

class Worker:
    """One worker process, in its own process group, and the two pipes to it."""

    def __init__(self, directory: str):
        to_child_r, to_child_w = os.pipe()
        from_child_r, from_child_w = os.pipe()
        command = [sys.executable, "-X", "faulthandler", os.path.abspath(__file__), "--worker", directory,
                   str(to_child_r), str(from_child_w)]
        # The worker's temp dir, its modules' inside it: gone when the worker is, killed or not, with what a module
        # makes as it is imported. Short names: a test's Unix socket has 107 bytes for its whole path.
        self.temp = tempfile.mkdtemp(prefix="suite-")
        os.chmod(self.temp, 0o711)   # another user's step may pass through to its module's dir (run_module_in_own_temp)
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, pass_fds=(to_child_r, from_child_w),
                                        start_new_session=True, env=git_quiet({**os.environ, **dict.fromkeys(TEMP_VARS, self.temp)}))
        os.close(to_child_r)
        os.close(from_child_w)
        self.writer = os.fdopen(to_child_w, "w", encoding="utf-8")
        self.fd = from_child_r
        self.buffer = b""

    def receive(self, deadline: float | None = None) -> dict | str | None:
        """The worker's next message; None when it ended without one;
        "timeout" when `deadline` (a perf_counter time) passed first."""
        while b"\n" not in self.buffer:
            wait = None if deadline is None else deadline - time.perf_counter()
            if wait is not None and wait <= 0:
                return "timeout"
            ready, _, _ = select.select([self.fd], [], [], None if wait is None else min(wait, 5.0))
            if not ready:
                continue
            chunk = os.read(self.fd, 1 << 16)
            if not chunk:
                return None
            self.buffer += chunk
        line, _, self.buffer = self.buffer.partition(b"\n")
        return json.loads(line)

    def ask(self, module: str, stall: float, anywhere=None) -> dict | str | None:
        """The module's answer; "timeout" when none of its tests finished for `stall` seconds (0: never), or when
        `anywhere()` (the time of the last progress in the whole suite, and its window) says nothing finished anywhere
        for that window. A tick (a test finished) is progress."""
        try:
            self.writer.write(module + "\n")
            self.writer.flush()
        except (BrokenPipeError, OSError):
            return None
        last = time.perf_counter()
        while True:
            deadlines = [last + stall] if stall > 0 else []
            if anywhere is not None:
                since, window = anywhere()
                if window > 0:
                    deadlines.append(since + window)
            message = self.receive(min(deadlines) if deadlines else None)
            if isinstance(message, dict) and "tick" in message:
                last = time.perf_counter()
                if anywhere is not None:
                    anywhere(moved=True)
                continue
            if message == "timeout" and anywhere is not None and not (stall > 0 and time.perf_counter() >= last + stall):
                since, window = anywhere()
                if time.perf_counter() < since + window:
                    continue        # another worker's test finished meanwhile: the suite is moving
            return message

    def stacks(self) -> None:
        """Every thread's stack, to the log (faulthandler in the worker)."""
        try:
            self.process.send_signal(signal.SIGUSR1)
        except OSError:
            pass

    def kill(self) -> None:
        """The worker and everything it started."""
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except OSError:
            pass

    def close(self, wait: float = 30) -> int:
        try:
            self.writer.close()
        except OSError:
            pass
        try:
            code = self.process.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            self.kill()
            code = self.process.wait()
        try:
            os.close(self.fd)
        except OSError:
            pass
        shutil.rmtree(self.temp, ignore_errors=True)
        return code


def crash_code(returncode: int) -> int:
    """A worker's end as a shell reports it: 139 for a segmentation fault."""
    return 128 - returncode if returncode < 0 else returncode


def order(modules: list) -> list:
    """The modules that ask to run first, then the most tests first (ties by
    name), so the long ones start early and the short ones fill in at the end."""
    return [m[0] for m in sorted(modules, key=lambda m: (not (len(m) > 2 and m[2]), -m[1], m[0]))]


def summary_line(ran: int, failures: int, errors: int, skipped: int, expected: int, unexpected: int) -> str:
    """unittest's last line: OK or FAILED, with its counts."""
    infos = [f"{label}={n}" for label, n in (("failures", failures), ("errors", errors), ("skipped", skipped),
                                             ("expected failures", expected), ("unexpected successes", unexpected)) if n]
    if ran == 0 and not (failures or errors):
        return "NO TESTS RAN"
    word = "FAILED" if (failures or errors or unexpected) else "OK"
    return word + (f" ({', '.join(infos)})" if infos else "")


def describe_runner() -> str:
    parts = [f"{cpus_here()} CPU(s) here"]
    quota = cpu_quota()
    if quota is not None:
        parts.append(f"cpu.max {quota}")
    booked = cpu_booked()
    if booked is not None:
        parts.append(f"{booked} CPU booked")
    mib = memory_mib()
    if mib is not None:
        parts.append(f"{mib} MiB")
    return ", ".join(parts)


def chosen(environ=os.environ) -> set | None:
    """The modules SUITE_ONLY's file names, one a line (`test_x` or `test_x.py`), or None: every module."""
    path = environ.get("SUITE_ONLY", "").strip()
    if not path:
        return None
    with open(path, encoding="utf-8") as handle:
        return {line.strip().removesuffix(".py") for line in handle if line.strip() and not line.startswith("#")}


def run(directory: str, count: int, out=sys.stdout, environ=os.environ) -> int:
    started = time.perf_counter()
    module_limit, suite_limit = limits(environ, workers=count)
    # Since 2026-12-24 both are windows without progress, not totals: a module is stopped when none of its tests
    # finished for module_limit seconds, the suite when no test finished anywhere for suite_limit. On a slow, crowded
    # runner a healthy suite only takes longer (3 of 22 red unit-test jobs in an evening were the old total, each with
    # 8,560 to 10,302 tests done); the job's own timeout-minutes stays its hard end.
    progress = {"at": started}

    def anywhere(moved: bool = False) -> tuple:
        """(when a test last finished anywhere in the suite, the suite's window); `moved`: one just did."""
        if moved:
            with lock:
                progress["at"] = time.perf_counter()
        return progress["at"], suite_limit
    lock = threading.Lock()
    results: list = []
    problems: list = []
    crashes: list = []
    unfinished: list = []
    running: dict = {}      # worker -> (module, when it started)
    alive: set = set()

    def say(text: str) -> None:
        with lock:
            out.write(text)
            out.flush()

    def cancelled(signum, _frame):
        """The job was cancelled: say what was running, with each worker's
        stacks, before going."""
        with lock:
            now = time.perf_counter()
            for w, (name, since) in list(running.items()):
                out.write(f"::error::Cancelled while {name} ran ({now - since:.0f}s); its worker's stacks follow.\n")
                w.stacks()
            out.flush()
        time.sleep(1)
        for w in list(alive):
            w.kill()
        os._exit(128 + signum)

    def start() -> Worker:
        w = Worker(directory)
        with lock:
            alive.add(w)
        return w

    def stop(w: Worker) -> int:
        code = crash_code(w.close())
        with lock:
            alive.discard(w)
        return code

    def kill(w: Worker) -> None:
        w.stacks()
        time.sleep(2)
        w.kill()
        stop(w)

    kills_before = memory_kills()
    first = [start() for _ in range(count)]
    discovery_deadline = started + module_limit if module_limit > 0 else None
    lists = [w.receive(discovery_deadline) for w in first]
    if any(not isinstance(found, dict) for found in lists):
        for w in first:
            w.kill()
            code = stop(w)
            if code:
                crashes.append(code)
        say(f"::error::A worker could not discover the tests in {directory} "
            f"({'it took longer than ' + str(int(module_limit)) + 's' if 'timeout' in lists else 'its output is above'}).\n")
        return 139 if 139 in crashes else 1
    modules = lists[0]["modules"]
    if any(sorted(found["modules"]) != sorted(modules) for found in lists[1:]):
        for w in first:
            stop(w)
        say(f"::error::The workers found different test modules in {directory}; discovery is not the same in each.\n")
        return 1
    only = chosen(environ)
    if only is not None:
        # The short copy (tests/copy_select.py): only the modules it named. A module that did not load stays: it is an error.
        every = len(modules)
        modules = [m for m in modules if m[0] in only or m[0].startswith("unittest.")]
        say(f"only {len(modules)} of {every} modules, as SUITE_ONLY names them.\n")
    signal.signal(signal.SIGTERM, cancelled)
    signal.signal(signal.SIGINT, cancelled)
    total = sum(m[1] for m in modules)
    say(f"{total} tests in {len(modules)} modules in {directory}, over {count} worker(s) "
        f"({describe_runner()}; a module is stopped when none of its tests finished for {int(module_limit)}s, the suite "
        f"{'when no test finished anywhere for ' + str(int(suite_limit)) + 's' if suite_limit > 0 else 'never'}).\n")
    pending: queue.Queue = queue.Queue()
    for name in order(modules):
        pending.put(name)

    def serve(w: Worker) -> None:
        while True:
            if suite_limit > 0 and time.perf_counter() >= progress["at"] + suite_limit:
                stop(w)
                return
            try:
                name = pending.get_nowait()
            except queue.Empty:
                code = stop(w)
                if code:
                    with lock:
                        crashes.append(code)
                        problems.append(f"A worker ended with exit {code} after its last module"
                                        f"{' (it did not end within 30s and was stopped)' if code == 137 else ''}.")
                return
            began = time.perf_counter()
            with lock:
                running[w] = (name, began)
            answer = w.ask(name, module_limit, anywhere)
            with lock:
                running.pop(w, None)
            if isinstance(answer, dict):
                anywhere(moved=True)
                with lock:
                    results.append(answer)
                    out.write(answer["output"])
                    out.flush()
                continue
            took = time.perf_counter() - began
            if answer == "timeout":
                suite_over = suite_limit > 0 and time.perf_counter() >= progress["at"] + suite_limit
                why = (f"no test finished anywhere in the suite for {int(suite_limit)}s while it ran ({took:.0f}s)" if suite_over
                       else f"none of its tests finished for {int(module_limit)}s ({took:.0f}s in all)")
                say(f"::error::{name}: {why}; its worker's stacks follow, then it is stopped.\n")
                kill(w)
                with lock:
                    unfinished.append(name)
                    problems.append(f"{name}: {why}, and was stopped.")
                if suite_over:
                    return
            else:
                code = stop(w)
                kills = memory_kills() if code == 137 else None
                for_memory = kills is not None and kills > (kills_before or 0)
                with lock:
                    crashes.append(code)
                    unfinished.append(name)
                    problems.append(f"{name}: its worker ended with exit {code}"
                                    f"{' (a segmentation fault; the stacks are above)' if code == 139 else ''}"
                                    f"{KILLED_FOR_MEMORY if for_memory else ''}"
                                    f" after {took:.0f}s, before the module finished.")
                say(f"::error::The worker running {name} ended with exit {code} before the module finished.\n")
            # The rest still run, in a fresh worker.
            w = start()
            found = w.receive(time.perf_counter() + module_limit if module_limit > 0 else None)
            if not isinstance(found, dict):
                w.kill()
                code = stop(w)
                with lock:
                    crashes.append(code)
                    problems.append(f"A fresh worker could not discover the tests (exit {code}).")
                return

    threads = [threading.Thread(target=serve, args=(w,), daemon=True) for w in first]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed = time.perf_counter() - started

    finished = {a["module"] for a in results}
    never = [m[0] for m in modules if m[0] not in finished and m[0] not in unfinished]
    if never:
        why = (f"no test finished anywhere in the suite for {int(suite_limit)}s first" if suite_limit > 0 and time.perf_counter() >= progress["at"] + suite_limit
               else "no worker was left to run them")
        problems.append(f"{len(never)} module(s) never ran ({why}): {', '.join(sorted(never))}.")
    for answer in sorted(results, key=lambda a: a["module"]):
        out.write(answer["errors"])
    for problem in problems:
        out.write(f"\n{DOUBLE}\nERROR: {problem}\n")
    slow = sorted(results, key=lambda a: -a["seconds"])[:SLOWEST]
    if slow:
        out.write(f"\nSlowest modules in {directory} (seconds, tests):\n")
        for answer in slow:
            out.write(f"  {answer['seconds']:7.1f}  {answer['run']:5d}  {answer['module']}\n")
    ran = sum(a["run"] for a in results)
    failures = sum(a["failures"] for a in results)
    errors = sum(a["error_count"] for a in results) + len(problems)
    unexpected = sum(a["unexpected_successes"] for a in results)
    out.write(f"{LINE}\nRan {ran} test{'s' if ran != 1 else ''} in {elapsed:.3f}s\n\n")
    out.write(summary_line(ran, failures, errors, sum(a["skipped"] for a in results),
                           sum(a["expected_failures"] for a in results), unexpected) + "\n")
    out.flush()
    if 139 in crashes:
        return 139
    if failures or errors or unexpected:
        return 1
    return 5 if ran == 0 else 0


def main(argv) -> int:
    if len(argv) == 5 and argv[1] == "--worker":
        return worker(argv[2], int(argv[3]), int(argv[4]))
    if len(argv) != 2:
        print("usage: run_suite.py DIR", file=sys.stderr)
        return 2
    return run(argv[1], workers_wanted())


if __name__ == "__main__":
    sys.exit(main(sys.argv))
