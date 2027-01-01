"""The guards over all files, for a ghost's change in agents before the gate (projects.yml agents `test:`, 2026-12-24).

    python3 tests/guards_check.py            (in a checkout of the change; the tests job runs it, and the writer before it stops)

Over Dec 10 to 24, 25 of the 45 ghost runs whose "Unit tests" went red in CI went red on a guard: a test that reads
every file of the repository (tests/copy_select.py `guards`). The writer had run only the test file near its change,
and learned of the guard hours later, after CI's queue; four of those changes were closed with their fix rounds used.
Here the guards run on the change before the gate, and a red one goes back to the writer as findings.

They run as CI runs them (tests/run_suite.py, SUITE_ONLY). Left out, and CI still runs them: LEFT_OUT, and NEEDS where
this Python lacks the package (the tests job has the standard library only; the writer's sandbox has them).
This is never a new stop:
  * a guard that is red on the default branch too (the change's base) is not the change's: said, and the run goes on;
  * guards that don't finish within LIMIT seconds (a crowded machine) are said, and the run goes on: CI decides;
  * a guard whose worker the kernel ended because the machine ran out of memory is said, and the run goes on: CI decides;
  * a base that can't be read (no origin's default branch in the checkout) leaves the guards' red standing as it is.
Exit 1 only when a guard is red on the change and green on its base: the output names it, with its own message.
"""
import importlib.util
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import copy_select  # noqa: E402

LEFT_OUT = {
    "test_rounds": "a behaviour suite the glob in it makes look like a guard; 118 s alone",
    "test_guards_check": "this check's own tests, whose fixture's glob makes them look like a guard",
    "test_copy_select": "the selection's own tests, whose fixture's rglob makes them look like a guard",
}
# Guards that need a package the tests job before the gate doesn't have (it has the standard library only): run where
# the package is there (the writer's own sandbox), left out and said where it isn't. CI runs them either way.
NEEDS = {
    "test_approvals": "yaml", "test_home_files": "yaml", "test_ledger_lists": "yaml",
    # desk_mcp needs `mcp`, and the desk's schema tests `jsonschema` (2026-12-25: 5 errors on the check machine, control#6313).
    "test_desk": ("yaml", "mcp", "jsonschema"), "test_mcpkit": "mcp",
    "test_batched_reads": "cryptography",       # tripped 4 of the 25 (Dec 10 to 24): the writer's run catches it
}
# The 42 (all but test_rounds) took 91 s on four workers with every package (sealed, 2026-12-24; test_batched_reads
# 52 s of it); the 38 the standard library runs, 111 s with no network, including the base's re-run of the red ones.
# A little over twice that on a crowded machine, then the run goes on and CI decides.
LIMIT = 300
FAILED = re.compile(r"^(?:FAIL|ERROR): (?:\S+ \((test_\w+)[.)]|(test_\w+)[: ])", re.M)


def named(out: str) -> set:
    """The modules the runner's FAIL/ERROR lines name (a test's, a module stopped or left temp files behind)."""
    return {a or b for a, b in FAILED.findall(out)}


def out_of_memory(out: str) -> set:
    """The modules whose worker the kernel ended for memory (tests/run_suite.py KILLED_FOR_MEMORY): no word on the change."""
    return set(re.findall(r"^ERROR: (test_\w+): its worker ended with exit 137 \(killed: this machine ran out of memory;", out, re.M))


def missing(package: str) -> bool:
    return importlib.util.find_spec(package) is None


def left_out() -> dict:
    """The guards not run here, each with why: LEFT_OUT, and those of NEEDS whose package this Python lacks."""
    wanted = {m: (p,) if isinstance(p, str) else tuple(p) for m, p in NEEDS.items()}
    return {**LEFT_OUT, **{m: f"needs {', '.join(x for x in ps if missing(x))}, which this Python doesn't have" for m, ps in wanted.items()
                           if any(missing(x) for x in ps)}}


def guards(root: pathlib.Path) -> list:
    return sorted(set(copy_select.guard_modules(root)) - set(left_out()))


def run(root: pathlib.Path, modules: list, limit: float) -> tuple:
    """(exit code or None when the limit passed first, the output) of the suite runner over `modules` in `root`. Its
    own temp folder, removed after; past the limit it is asked to stop as a cancelled job is (SIGTERM: it stops its
    workers and says what ran), then killed."""
    scratch = tempfile.mkdtemp(prefix="guards-")
    only = os.path.join(scratch, "only.txt")
    with open(only, "w") as handle:
        handle.write("".join(f"{m}\n" for m in modules))
    env = {**os.environ, "SUITE_ONLY": only, "SUITE_WORKERS": os.environ.get("SUITE_WORKERS", "4"), "TMPDIR": scratch, "TEMP": scratch, "TMP": scratch}
    # Its own process group, stopped whole: until 2026-12-25 only the runner was killed, its workers kept the output's pipe
    # open, and the last read waited for them past the tests job's 15 minutes (control#6254, #6313, #6357).
    proc = subprocess.Popen([sys.executable, str(root / "tests" / "run_suite.py"), "tests"], cwd=root, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, env=env, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=limit)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        out = ""
        for sign in (signal.SIGTERM, signal.SIGKILL):
            stop_group(proc.pid, sign)
            try:
                out, _ = proc.communicate(timeout=30)
                break
            except subprocess.TimeoutExpired:
                continue
        return None, out or ""
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def stop_group(pid: int, sign) -> None:
    """Signal the suite runner's whole process group (it leads its own); never a pid of 1 or less."""
    if pid <= 1:
        return
    try:
        os.killpg(pid, sign)
    except (ProcessLookupError, PermissionError):
        pass


def base_of(root: pathlib.Path) -> str | None:
    """The change's base: where it left origin's default branch, or None when the checkout doesn't have that branch."""
    for ref in ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master"):
        found = subprocess.run(["git", "-C", str(root), "merge-base", "HEAD", ref], capture_output=True, text=True)
        if found.returncode == 0 and found.stdout.strip():
            return found.stdout.strip()
    return None


def main(argv=None, root: pathlib.Path | None = None, limit: float = LIMIT) -> int:
    root = root or HERE.parent
    modules = guards(root)
    print(f"guards over all files: {len(modules)} module(s); left out here (CI runs them): "
          + ", ".join(f"{m} ({why})" for m, why in sorted(left_out().items())), flush=True)
    code, out = run(root, modules, limit)
    if code is None:
        print(f"the guards did not finish within {int(limit)}s on this machine: not held against the change, CI decides.")
        return 0
    if code == 0:
        print(f"the guards are green ({len(modules)} module(s)).")
        return 0
    starved = sorted(out_of_memory(out) & set(modules))
    if starved:
        print(f"this machine ran out of memory while these ran: {', '.join(starved)}. Not held against the change, CI decides.")
    red = sorted((named(out) & set(modules)) - set(starved))
    if starved and not red:
        return 0
    if not red:
        print(out[-3000:])
        print("the guards' run ended red without a guard named (the runner itself): not held against the change, CI decides.")
        return 0
    base = base_of(root)
    if base is None:
        print(out[-3000:])
        print(f"red: {', '.join(red)}. The change's base can't be read here, so these stand as the change's.")
        return 1
    place = tempfile.mkdtemp(prefix="guards-base-")
    try:
        added = subprocess.run(["git", "-C", str(root), "worktree", "add", "-q", "--detach", place, base], capture_output=True, text=True)
        if added.returncode:
            print(out[-3000:])
            print(f"red: {', '.join(red)}. The base {base[:12]} couldn't be checked out, so these stand as the change's.")
            return 1
        base_code, base_out = run(pathlib.Path(place), red, limit)
    finally:
        subprocess.run(["git", "-C", str(root), "worktree", "remove", "--force", place], capture_output=True)
        shutil.rmtree(place, ignore_errors=True)
    if base_code is None:
        print(out[-3000:])
        print(f"red: {', '.join(red)}; on the base they did not finish within {int(limit)}s, so these stand as the change's.")
        return 1
    also = sorted(named(base_out) & set(red))
    mine = [m for m in red if m not in also]
    if also:
        print(f"red on the default branch too, so not the change's (CI decides): {', '.join(also)}.")
    if not mine:
        return 0
    print(out[-6000:])
    print(f"red on this change and green on its base {base[:12]}: {', '.join(mine)}. Each one's message above says what it wants.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
